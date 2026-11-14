import math
import base64
import binascii
import json
from collections import deque
import logging
import os
import queue
import re
import secrets
import sqlite3
import threading
import time
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP, localcontext
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests
from requests.adapters import HTTPAdapter
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, abort, request, session, send_from_directory, Response, has_request_context
from werkzeug.security import check_password_hash, generate_password_hash
from market_utils import (
    decimal_value, human_amount, normalize_candles, parse_sse_block,
    raw_amount, simulated_fill_price, validate_jupiter_quote,
)

load_dotenv()


class StructuredLogFormatter(logging.Formatter):
    def format(self, record):
        item = {"time": datetime.now(timezone.utc).isoformat(), "level": record.levelname,
                "logger": record.name, "message": record.getMessage()}
        if record.exc_info:
            item["exception"] = self.formatException(record.exc_info)
        return json.dumps(item, ensure_ascii=False)

try:
    from flask_socketio import SocketIO, join_room
except ImportError:  # Keep local startup usable until requirements are installed.
    SocketIO = None
    join_room = None

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:  # SQLite remains available for local development
    psycopg2 = None
    RealDictCursor = None

_pg_pool = None
_pg_pool_lock = threading.Lock()

app = Flask(__name__)
# Template auto-reload is useful locally but adds filesystem checks to every
# production request. Static assets are versioned in templates, so they can be
# cached longer without trapping users on old code after a deployment.
app.config["TEMPLATES_AUTO_RELOAD"] = os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true", "yes")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 86400
_socket_origins = [origin.strip() for origin in os.environ.get("SOCKETIO_ALLOWED_ORIGINS", "").split(",")
                   if origin.strip()]
socketio = SocketIO(app, async_mode="threading",
                    cors_allowed_origins=_socket_origins or None) if SocketIO else None

DEX = "https://api.dexscreener.com"  # Discovery + embedded chart only; not the quote authority
PAPRIKA_API = os.environ.get("DEXPAPRIKA_API_BASE_URL", "https://api.dexpaprika.com").rstrip("/")
try:
    PAPRIKA_MAX_PRICE_AGE = int(os.environ.get("PAPRIKA_MAX_PRICE_AGE", "120"))
except (TypeError, ValueError):
    PAPRIKA_MAX_PRICE_AGE = 120
PAPRIKA_MAX_PRICE_AGE = min(120, max(30, PAPRIKA_MAX_PRICE_AGE))
# SOL/USD is a shared reference for the whole app. Refresh it at most once
# per minute, but keep the last successful quote usable while the next refresh
# runs in the background. DexPaprika observations must still be fresh when
# fetched; the longer display window only covers the minute between refreshes.
SOL_REFERENCE_REFRESH_SECONDS = 60
SOL_REFERENCE_MAX_AGE_SECONDS = SOL_REFERENCE_REFRESH_SECONDS + 15
SOL_REFERENCE_MAX_PROVIDER_AGE_SECONDS = 30
# DexPaprika's current free-key ceiling is 30 REST calls/minute. Keep this
# process below that ceiling and reserve six calls/minute for direct user actions.
# The wider non-interactive allowance helps token pages refresh under a small
# concurrent beta without removing the background-request guard.
PAPRIKA_HAS_API_KEY = bool(os.environ.get("DEXPAPRIKA_API_KEY", "").strip())
PAPRIKA_REQUESTS_PER_MINUTE = 24 if PAPRIKA_HAS_API_KEY else 12
PAPRIKA_BACKGROUND_REQUESTS_PER_MINUTE = 6 if PAPRIKA_HAS_API_KEY else 3
PAPRIKA_NONINTERACTIVE_REQUESTS_PER_MINUTE = 18 if PAPRIKA_HAS_API_KEY else 8
PAPRIKA_INTERACTIVE_WAIT_SECONDS = 2.0
# Streaming reserve updates consume monthly free credits per delivered event.
# Keep REST polling as the free-beta default; explicitly opt in only after
# reviewing the credit impact.
PAPRIKA_STREAMS_ENABLED = os.environ.get("PAPRIKA_STREAMS_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
POSITION_TRACKER_INTERVAL_SECONDS = 30
POSITION_FALLBACK_REFRESH_SECONDS = 60
PAPRIKA_TRACKER_FALLBACKS_PER_CYCLE = 1
DEXPAPRIKA_STREAM = "https://streaming.dexpaprika.com/sse/reserves"
DEXSCREENER_MARKET_TTL = 60
DEXSCREENER_FALLBACK_MAX_AGE_SECONDS = DEXSCREENER_MARKET_TTL + 15
MARKET_CAP_DISPLAY_MAX_AGE = 120  # discovery cards mark last-known caps stale after two minutes
WSOL = "So11111111111111111111111111111111111111112"
CA_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
PROFILE_THEME_IDS = ("theme_slate", "theme_ocean", "theme_ember", "theme_gold", "theme_legend", "theme_sunset", "theme_cyber", "theme_mint", "theme_violet", "theme_kryptoing", "theme_atlas")

_cache = {}  # key -> (timestamp, data)
_cache_lock = threading.RLock()
_portfolio_mark_locks = {}
_portfolio_mark_locks_guard = threading.Lock()
_CACHE_MAX_ENTRIES = 600
_CACHE_TRIM_TO = 520


def _cache_set(key, value, timestamp=None):
    """Store a cache entry and evict oldest entries to keep memory bounded."""
    stamp = time.time() if timestamp is None else timestamp
    with _cache_lock:
        _cache[key] = (stamp, value)
        if len(_cache) > _CACHE_MAX_ENTRIES:
            protected = {"sol", "trending", "leaderboard:api", "board:all", "stats:api"}
            oldest = sorted((entry[0], cache_key) for cache_key, entry in _cache.items()
                            if cache_key not in protected)
            remove_count = max(0, len(_cache) - _CACHE_TRIM_TO)
            for _, cache_key in oldest[:remove_count]:
                _cache.pop(cache_key, None)


def _cache_delete(key):
    with _cache_lock:
        _cache.pop(key, None)

# Reuse upstream HTTP connections and keep background refresh work on a small,
# persistent worker pool. This reduces repeated TLS handshakes/thread creation
# without increasing provider request frequency or relaxing quote validation.
_http_local = threading.local()
_cache_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cache-refresh")
# Slow discovery and low-priority history requests must not occupy the workers
# that resolve a token page or the SOL reference price. These are shared per
# process, just like the response cache; they do not create one feed per user.
_market_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="token-market")
_token_provider_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="token-providers")
_discovery_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="discovery-refresh")
_pool_index_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pool-index-write")


def http_session():
    session_obj = getattr(_http_local, "session", None)
    if session_obj is None:
        session_obj = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0)
        session_obj.mount("https://", adapter)
        session_obj.mount("http://", adapter)
        _http_local.session = session_obj
    return session_obj


_backoff = {}
_backoff_rate_limited = set()
_background_refreshes = set()
_background_refresh_errors = {}  # key -> (timestamp, safe message)
_background_refresh_lock = threading.Lock()
_leaderboard_refresh_lock = threading.Lock()
_leaderboard_refreshing = False
_position_tracker_started = False
_position_tracker_start_lock = threading.Lock()
_position_marks_lock = threading.Lock()
_position_stream_generation = 0
_position_stream_responses = {}
_position_stream_responses_lock = threading.Lock()
_position_pool_backfill_at = 0
_legacy_pool_retry_at = {}
_legacy_pool_attempts = {}
_paprika_cooldown_until = 0.0
_paprika_cooldown_lock = threading.Lock()
_paprika_request_budget_lock = threading.Lock()
_paprika_request_budget = deque()  # (monotonic timestamp, priority) for a rolling 60-second window
_paprika_budget_notice_at = 0.0
_dexscreener_cooldown_until = 0.0
_dexscreener_cooldown_lock = threading.Lock()
_dexscreener_cooldown_notice_at = 0.0
_paprika_monthly_exhausted = False
_paprika_fallback_notice_at = {}
_pool_index_state = {}
_pool_index_pending = set()
_pool_index_pending_lock = threading.Lock()
_position_risk_last = {}
_position_stream_signature = None
_position_metrics_last = {}
_demo_quotes = {}
_demo_quotes_lock = threading.Lock()
_demo_order_response_cache = {}
_jupiter_request_lock = threading.Lock()
_jupiter_last_request = 0.0
_jupiter_cooldown_until = 0.0
_sol_reference_lock = threading.Lock()
_sol_reference_failure_log_at = 0.0

# Outgoing market-provider telemetry. Counts are aggregated in memory and
# emitted once per minute, so diagnosing provider pressure does not create
# another high-volume log stream or persist API-related data.
_provider_metrics_lock = threading.Lock()
_provider_metrics_window = int(time.time() // 60) * 60
_provider_metrics = {}


if socketio:
    @socketio.on("connect")
    def socket_connect(auth=None):
        uid = session.get("uid")
        if not uid:
            return False
        join_room("user:%s" % uid)


def invalidate_public_cache():
    # A completed trade can change holdings and portfolio values immediately.
    # Clear derived portfolio-price snapshots as well as leaderboard aggregates.
    with _cache_lock:
        for key in tuple(_cache):
            if (key in ("leaderboard:api", "board:all", "stats:api")
                    or key.startswith("profile-prices:") or key.startswith("px:")
                    or key.startswith("paprika:mark:")):
                _cache.pop(key, None)
                _backoff.pop(key, None)
                _backoff_rate_limited.discard(key)
_traction_scan_lock = threading.Lock()
_last_traction_scan = 0


def cached(key, ttl, fn):
    """Return cached data if fresh, otherwise call fn(). Falls back to stale data on error."""
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    if now < _backoff.get(key, 0):
        if hit:
            return hit[1]
        reason = "rate-limit" if key in _backoff_rate_limited else "temporary"
        raise RuntimeError("Provider %s retry backoff is active" % reason)
    try:
        data = fn()
    except Exception as exc:
        message = str(exc or "").lower()
        rate_limited = ("rate limit" in message or "rate-limit" in message or "429" in message
                        or ("monthly" in message and "allowance" in message))
        _backoff[key] = now + (60 if rate_limited else 3)
        if rate_limited:
            _backoff_rate_limited.add(key)
        else:
            _backoff_rate_limited.discard(key)
        if hit:
            return hit[1]
        raise
    _cache_set(key, data, now)
    _backoff_rate_limited.discard(key)
    _backoff.pop(key, None)
    return data


def cached_background(key, ttl, fn, default=None, empty_ttl=None):
    """Return fresh/stale cached data immediately and refresh expired data off-request."""
    now = time.time()
    hit = _cache.get(key)
    if hit:
        value = hit[1]
        age = now - hit[0]
        effective_ttl = empty_ttl if empty_ttl is not None and not value else ttl
        if age < effective_ttl:
            return value, False, True, hit[0]

    if now >= _backoff.get(key, 0):
        with _background_refresh_lock:
            if key not in _background_refreshes:
                _background_refreshes.add(key)
                _background_refresh_errors.pop(key, None)

                def refresh():
                    try:
                        value = fn()
                    except Exception as exc:
                        failed_at = time.time()
                        message = str(exc or "").lower()
                        rate_limited = ("rate limit" in message or "rate-limit" in message or "429" in message
                                        or ("monthly" in message and "allowance" in message))
                        _backoff[key] = failed_at + (60 if rate_limited else 3)
                        if rate_limited:
                            _backoff_rate_limited.add(key)
                        else:
                            _backoff_rate_limited.discard(key)
                        safe_message = (str(exc) or type(exc).__name__)[:240]
                        _background_refresh_errors[key] = (failed_at, safe_message)
                        # Keep provider failures visible in Render and expose a
                        # bounded diagnostic to the token page instead of spinning
                        # on HTTP 202 forever when the first fetch never succeeds.
                        if key.startswith(("tok:", "paprika:token-meta:")) or key == "sol":
                            app.logger.exception("Background market-data refresh failed for %s (%s)",
                                                 key, type(exc).__name__)
                    else:
                        _cache_set(key, value)
                        _backoff.pop(key, None)
                        _backoff_rate_limited.discard(key)
                        _background_refresh_errors.pop(key, None)
                    finally:
                        with _background_refresh_lock:
                            _background_refreshes.discard(key)

                if key == "trending":
                    executor = _discovery_executor
                elif key == "sol" or key.startswith("tok:"):
                    executor = _market_executor
                else:
                    executor = _cache_executor
                executor.submit(refresh)

    if hit:
        return hit[1], True, True, hit[0]
    return default, True, False, None


def scan_traction_background(tokens):
    """Record a feed snapshot occasionally without making discovery wait on SQLite."""
    global _last_traction_scan
    if not tokens:
        return
    now = time.time()
    with _traction_scan_lock:
        if now - _last_traction_scan < 30:
            return
        _last_traction_scan = now
        threading.Thread(target=scan_traction, args=(tokens,),
                         name="traction-scan", daemon=True).start()


def _provider_endpoint_label(path):
    """Normalize token/pool identifiers so metrics stay low-cardinality."""
    clean = str(path or "").split("?", 1)[0]
    return re.sub(r"/(?:solana_)?[1-9A-HJ-NP-Za-km-z]{32,44}(?=/|$)", "/{id}", clean) or "/"


def _provider_request_origin():
    """Identify the broad caller without logging user, token, or request data."""
    name = threading.current_thread().name.lower()
    if name == "position-tracker":
        return "position_tracker"
    if name.startswith("position-sse"):
        return "position_stream"
    if name.startswith(("token-providers", "token-market")):
        return "polling_worker"
    if any(name.startswith(prefix) for prefix in ("cache-refresh", "discovery-refresh",
                                                   "render-cache-warmer", "leaderboard-cache",
                                                   "traction-scan")):
        return "background_worker"
    return "request_or_other"


def _record_provider_request(provider, path, status):
    """Aggregate outgoing provider requests and log a compact per-minute report."""
    global _provider_metrics_window, _provider_metrics
    now_bucket = int(time.time() // 60) * 60
    key = (str(provider), _provider_endpoint_label(path), _provider_request_origin())
    report = None
    report_window = None
    with _provider_metrics_lock:
        if now_bucket > _provider_metrics_window:
            report = _provider_metrics
            report_window = _provider_metrics_window
            _provider_metrics = {}
            _provider_metrics_window = now_bucket
        item = _provider_metrics.setdefault(key, {"count": 0, "statuses": {}})
        item["count"] += 1
        status_key = str(status)
        item["statuses"][status_key] = item["statuses"].get(status_key, 0) + 1
    if report:
        rows = [{"provider": k[0], "endpoint": k[1], "origin": k[2],
                 "requests": v["count"], "statuses": v["statuses"]}
                for k, v in sorted(report.items())]
        app.logger.info("Outgoing provider requests for minute %s: %s", report_window,
                        json.dumps(rows, separators=(",", ":")))


def dex_get(path):
    """DexScreener is retained for token discovery/chart links, never for fills."""
    global _dexscreener_cooldown_until, _dexscreener_cooldown_notice_at
    now = time.monotonic()
    with _dexscreener_cooldown_lock:
        if now < _dexscreener_cooldown_until:
            remaining = max(1, int(_dexscreener_cooldown_until - now))
            raise RuntimeError("DEX Screener rate-limit cooldown active; retry in about %s seconds" % remaining)
    try:
        r = http_session().get(DEX + path, timeout=(2.5, 8), headers={"User-Agent": "sol-demo/1.0"})
    except requests.RequestException:
        _record_provider_request("DEX Screener", path, "network_error")
        raise
    _record_provider_request("DEX Screener", path, r.status_code)
    if r.status_code == 429:
        try:
            retry_after = float(r.headers.get("Retry-After", "60"))
        except (TypeError, ValueError):
            retry_after = 60
        cooldown = min(300, max(30, retry_after))
        with _dexscreener_cooldown_lock:
            _dexscreener_cooldown_until = max(_dexscreener_cooldown_until,
                                              time.monotonic() + cooldown)
            if time.monotonic() - _dexscreener_cooldown_notice_at >= 300:
                _dexscreener_cooldown_notice_at = time.monotonic()
                app.logger.warning("DEX Screener returned HTTP 429; pausing requests for %s seconds", int(cooldown))
        raise RuntimeError("DEX Screener rate limit reached; provider cooldown set for %s seconds" % int(cooldown))
    r.raise_for_status()
    return r.json()


def _paprika_request_priority():
    """Classify a provider call without including user or token data in logs."""
    name = threading.current_thread().name.lower()
    if name == "position-tracker" or name.startswith(("position-tracker", "position-sse",
                                                        "render-cache-warmer", "leaderboard-cache",
                                                        "traction-scan", "discovery-refresh")):
        return "background"
    if name.startswith(("token-providers", "token-market", "cache-refresh")):
        return "polling"
    if has_request_context():
        path = request.path or ""
        if path.startswith("/api/token/") or path in ("/api/sol", "/api/trending", "/api/activity"):
            return "polling"
    return "interactive"


def _acquire_paprika_request_slot(priority=None):
    """Enforce a shared rolling-minute budget with reserved user-action capacity."""
    global _paprika_budget_notice_at
    priority = priority or _paprika_request_priority()
    if priority not in ("background", "polling", "interactive"):
        priority = "interactive"
    deadline = time.monotonic() + PAPRIKA_INTERACTIVE_WAIT_SECONDS

    while True:
        with _paprika_request_budget_lock:
            # Take the timestamp while holding the lock so concurrent threads
            # cannot append entries out of chronological order.
            now = time.monotonic()
            cutoff = now - 60.0
            while _paprika_request_budget and _paprika_request_budget[0][0] <= cutoff:
                _paprika_request_budget.popleft()

            used = len(_paprika_request_budget)
            background_used = sum(1 for _, level in _paprika_request_budget if level == "background")
            limit_reason = None
            if priority == "background" and background_used >= PAPRIKA_BACKGROUND_REQUESTS_PER_MINUTE:
                limit_reason = "background budget"
            elif priority != "interactive" and used >= PAPRIKA_NONINTERACTIVE_REQUESTS_PER_MINUTE:
                limit_reason = "reserved interactive capacity"
            elif used >= PAPRIKA_REQUESTS_PER_MINUTE:
                limit_reason = "total request budget"

            if limit_reason is None:
                _paprika_request_budget.append((now, priority))
                return

            if priority != "interactive":
                if now - _paprika_budget_notice_at >= 60:
                    _paprika_budget_notice_at = now
                    app.logger.warning("DexPaprika %s reached; skipping %s-priority request",
                                       limit_reason, priority)
                raise RuntimeError("DexPaprika local request budget is busy; using cached or fallback market data")

            oldest = _paprika_request_budget[0][0] if _paprika_request_budget else now
            wait_for_slot = max(0.0, oldest + 60.0 - now)
            remaining_wait = deadline - now
            if remaining_wait <= 0 or wait_for_slot > remaining_wait:
                raise RuntimeError("DexPaprika request budget is busy; retry shortly")

        time.sleep(min(max(wait_for_slot, 0.01), 0.1, remaining_wait))


def paprika_get(path, params=None):
    """Request market data from DexPaprika under a shared rolling-minute budget."""
    global _paprika_cooldown_until, _paprika_monthly_exhausted
    if _paprika_monthly_exhausted:
        raise RuntimeError("DexPaprika monthly allowance is exhausted; using fallback market data until the service restarts or quota is restored")
    now = time.monotonic()
    with _paprika_cooldown_lock:
        if now < _paprika_cooldown_until:
            remaining = max(1, int(_paprika_cooldown_until - now))
            raise RuntimeError("DexPaprika is in rate-limit cooldown; retry in about %s seconds" % remaining)
    _acquire_paprika_request_slot()
    headers = {"Accept": "application/json", "User-Agent": "sol-demo-terminal/2.0"}
    api_key = os.environ.get("DEXPAPRIKA_API_KEY", "").strip()
    if api_key:
        # DexPaprika expects the complete key value, without a Bearer prefix.
        headers["Authorization"] = api_key
    try:
        response = http_session().get(PAPRIKA_API + path, params=params or {}, headers=headers, timeout=(2.5, 7))
    except requests.RequestException:
        _record_provider_request("DexPaprika", path, "network_error")
        raise
    _record_provider_request("DexPaprika", path, response.status_code)
    if response.status_code == 402:
        _paprika_monthly_exhausted = True
        app.logger.error("DexPaprika monthly credits are exhausted; switching market snapshots to DEX Screener")
        raise RuntimeError("DexPaprika monthly request allowance is exhausted")
    if response.status_code == 429:
        try:
            retry_after = float(response.headers.get("Retry-After", "60"))
        except (TypeError, ValueError):
            retry_after = 60
        cooldown = min(300, max(30, retry_after))
        with _paprika_cooldown_lock:
            _paprika_cooldown_until = max(_paprika_cooldown_until, time.monotonic() + cooldown)
        raise RuntimeError("DexPaprika request rate limit reached; provider cooldown set for %s seconds" % int(cooldown))
    response.raise_for_status()
    return response.json()


def _parse_source_timestamp(value):
    """Parse an upstream ISO timestamp to Unix seconds; never substitute fetch time."""
    if not value:
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _number(value):
    """Convert an upstream numeric field safely; missing/invalid values stay None."""
    try:
        n = float(value)
        return n if math.isfinite(n) and n >= 0 else None
    except (TypeError, ValueError):
        return None


def liq(p):
    value = _number(p.get("liquidity_usd"))
    if value is None:
        value = _number((p.get("liquidity") or {}).get("usd"))
    return value if value and value > 0 else None


def pair_volume(p, window="h24"):
    direct = {"h24": "volume_usd_24h", "h6": "volume_usd_6h", "h1": "volume_usd_1h"}.get(window)
    value = _number(p.get(direct)) if direct else None
    if value is None:
        period = {"h24": "24h", "h6": "6h", "h1": "1h"}.get(window)
        if period:
            value = _number(((p.get(period) or {}).get("volume_usd")))
    if value is None:
        value = _number((p.get("volume") or {}).get(window))
    return value or 0.0


def _sp_cached():
    """SOL price from the cache only (never triggers a request)."""
    hit = _cache.get("sol")
    try:
        return hit[1]["price"] if hit and _sol_reference_is_usable(hit[1]) else None
    except Exception:
        return None


def _pair_score(p):
    """Prefer the deepest indexed pool, then recent activity."""
    liquidity = liq(p)
    created = _number(p.get("pairCreatedAt"))
    if created is None:
        created = _parse_source_timestamp(p.get("created_at")) or 0.0
    return (1 if liquidity is not None else 0, liquidity or 0.0,
            pair_volume(p), created)


def _paprika_pools_for_token(ca, force=False):
    """Return DexPaprika-indexed pools containing this exact Solana mint."""
    key = "paprika:pools:" + ca
    def fetch():
        payload = paprika_get("/networks/solana/pools/search", params={
            "token_address": ca, "order_by": "liquidity_usd", "sort": "desc",
            "limit": 50, "detailed": "true",
        })
        rows = payload.get("results") or [] if isinstance(payload, dict) else []
        return [row for row in rows if row.get("id") and
                str(row.get("chain") or "solana").lower() == "solana"]
    if force:
        rows = fetch()
        _cache_set(key, rows)
        return rows
    # Pool topology changes far less often than prices. A shared minute cache
    # avoids one pool-search request per viewer refresh while still allowing
    # newly indexed pools to appear shortly afterwards.
    return cached(key, 60, fetch)


def paprika_token_info(ca, force=False):
    """Token metadata/FDV and aggregate metrics; never used as a pool execution price."""
    key = "paprika:token:" + ca
    def fetch():
        return paprika_get("/networks/solana/tokens/" + ca)
    if force:
        data = fetch()
        _cache_set(key, data)
        return data
    return cached(key, 30, fetch)


def _paprika_quote_from_pool(ca, pair_hint, pool_rows=None, require_fresh=False):
    """Build a USD quote from one exact DexPaprika pool and the correct token side."""
    if not pair_hint or not CA_RE.match(pair_hint):
        raise ValueError("A valid selected Solana pool address is required")
    rows = pool_rows if pool_rows is not None else _paprika_pools_for_token(ca)
    pool_summary = next((row for row in (rows or []) if row.get("id") == pair_hint), None)
    if not pool_summary:
        raise RuntimeError("DexPaprika does not currently index the selected chart pool for this token")

    detail_path = "/networks/solana/pools/" + pair_hint
    if require_fresh:
        # User-triggered simulated orders always request a fresh exact-pool quote.
        detail = paprika_get(detail_path)
    else:
        # Portfolio/display marks are shared across users and can use a brief
        # cache; the original provider timestamp is still checked below.
        detail = cached("paprika:pool-detail:" + pair_hint, 20,
                        lambda: paprika_get(detail_path))
    if str(detail.get("id") or "") != pair_hint or str(detail.get("chain") or "").lower() != "solana":
        raise RuntimeError("DexPaprika returned a different pool than the selected chart pool")

    base_id = str(detail.get("base_token_id") or "")
    quote_id = str(detail.get("quote_token_id") or "")
    if ca not in (base_id, quote_id):
        raise RuntimeError("The selected pool does not contain the requested Solana mint")
    token_meta = next((tok for tok in (detail.get("tokens") or [])
                       if str(tok.get("id") or "") == ca), None)
    if not token_meta:
        raise RuntimeError("The selected pool response does not contain the requested token metadata")

    # DexPaprika's last_price is the pool's base-to-quote ratio and last_price_usd
    # is the USD value of the base token. For a quote-side mint, derive its USD
    # price from those two values, still using this same pool (never a token-wide
    # average or another pool's price).
    base_usd = _number(detail.get("last_price_usd"))
    base_to_quote = _number(detail.get("last_price"))
    if base_id == ca:
        price = base_usd
    else:
        price = (base_usd / base_to_quote) if base_usd and base_to_quote and base_to_quote > 0 else None
    liquidity = liq(pool_summary)
    if not price or price <= 0:
        raise RuntimeError("DexPaprika has no usable USD price for this token on the selected pool")
    if not liquidity or liquidity <= 0:
        raise RuntimeError("DexPaprika has no positive liquidity reading for the selected pool")

    price_ts = _parse_source_timestamp(detail.get("price_time"))
    if price_ts is None:
        raise RuntimeError("DexPaprika did not provide the selected pool's last price timestamp")
    now = time.time()
    source_age = max(0.0, now - price_ts)
    if require_fresh and source_age > PAPRIKA_MAX_PRICE_AGE:
        raise RuntimeError("The selected pool's last indexed price is older than %s seconds; paper orders are paused" % PAPRIKA_MAX_PRICE_AGE)

    def period(key):
        return detail.get(key) if isinstance(detail.get(key), dict) else {}

    h24, h6, h1, m30, m15, m5 = (period("24h"), period("6h"), period("1h"),
                                 period("30m"), period("15m"), period("5m"))
    windows = {"h24": h24, "h6": h6, "h1": h1, "m30": m30, "m15": m15, "m5": m5}
    vol = {"h24": _number(h24.get("volume_usd")), "h6": _number(h6.get("volume_usd")),
           "h1": _number(h1.get("volume_usd")), "m30": _number(m30.get("volume_usd")),
           "m15": _number(m15.get("volume_usd")), "m5": _number(m5.get("volume_usd"))}
    chg = {key: _number(value.get("last_price_usd_change")) for key, value in windows.items()}
    txns = {key: {"buys": int(_number(value.get("buys")) or 0),
                  "sells": int(_number(value.get("sells")) or 0)}
            for key, value in windows.items()}
    created = _parse_source_timestamp(detail.get("created_at"))
    fdv = _number(token_meta.get("fdv"))
    quote = {
        "ca": ca, "pair": pair_hint,
        "pair_url": "https://dexscreener.com/solana/" + pair_hint,
        "symbol": token_meta.get("symbol") or "?",
        "name": token_meta.get("name") or token_meta.get("symbol") or "",
        "image": None,
        "price": price,
        "mcap": None,  # DexPaprika documents FDV, not circulating market cap.
        "mcap_source": "Not provided by DexPaprika",
        "fdv": fdv, "fdv_source": "DexPaprika" if fdv else None,
        "liq": liquidity, "liq_source": "DexPaprika",
        "liq_est": False,
        "vol6": vol.get("h6") or 0.0,
        "chg6": chg.get("h6"),
        "buys6": txns.get("h6", {}).get("buys", 0),
        "sells6": txns.get("h6", {}).get("sells", 0),
        "chg": chg, "vol": vol, "txns": txns,
        "created": created, "dex": detail.get("dex_name") or detail.get("dex_id"),
        "websites": [], "socials": [],
        "quote_source": "DexPaprika", "data_source": "DexPaprika",
        "chart_source": "DexScreener",
        "quote_ts": now, "price_ts": price_ts,
        "provider_price_age_ms": int(source_age * 1000),
        "source_updated_at": detail.get("price_time"),
        "quote_executable": source_age <= PAPRIKA_MAX_PRICE_AGE,
        "pool_base_token": base_id, "pool_quote_token": quote_id,
        "decimals": int(token_meta.get("decimals")) if str(token_meta.get("decimals", "")).isdigit() else None,
    }
    return quote


def fresh_dexpaprika_quote(ca, pair_hint, require_fresh=True, force_pools=False):
    """Uncached exact-pool price quote from DexPaprika, with provider timestamp checks."""
    rows = _paprika_pools_for_token(ca, force=force_pools)
    return _paprika_quote_from_pool(ca, pair_hint, pool_rows=rows, require_fresh=require_fresh)


def fresh_verified_dexpaprika_quote(ca, pair_hint):
    """Verify sharp price moves with a second uncached read of the same pool."""
    prior = _cache.get("tok:" + ca)
    quote = fresh_dexpaprika_quote(ca, pair_hint, require_fresh=True, force_pools=False)
    previous = prior[1] if prior and prior[1] and time.time() - float(prior[0]) <= 120 else None
    if previous and previous.get("pair") == pair_hint:
        old_price = _number(previous.get("price"))
        if old_price and old_price > 0:
            move = abs(quote["price"] / old_price - 1.0)
            if move >= 0.25:
                confirm = fresh_dexpaprika_quote(ca, pair_hint, require_fresh=True, force_pools=False)
                gap = abs(confirm["price"] / quote["price"] - 1.0)
                if gap > 0.015:
                    raise RuntimeError("The selected pool returned inconsistent DexPaprika quotes during a sharp move; retry after the quote stabilizes")
                quote = confirm
                quote["sharp_move_confirmed"] = True
    quote["quote_checked_at"] = quote["quote_ts"]
    return quote


def _pairs_for_token(ca):
    """DexPaprika-indexed Solana pools containing a mint, sorted by liquidity."""
    return _paprika_pools_for_token(ca)


def dexscreener_pairs_for_token(ca, force=False):
    """Fetch and cache every DEX Screener Solana pool returned for a mint."""
    key = "dexscreener:pools:" + ca

    def fetch():
        payload = dex_get("/token-pairs/v1/solana/" + ca)
        if not isinstance(payload, list):
            raise RuntimeError("DEX Screener returned an invalid pool list")
        rows = []
        for row in payload:
            if not isinstance(row, dict) or str(row.get("chainId") or "").lower() != "solana":
                continue
            pair = str(row.get("pairAddress") or "")
            base = (row.get("baseToken") or {}).get("address")
            quote = (row.get("quoteToken") or {}).get("address")
            if CA_RE.match(pair) and ca in (base, quote):
                rows.append(row)
        return rows

    if force:
        rows = fetch()
        _cache_set(key, rows)
        return rows
    return cached(key, DEXSCREENER_MARKET_TTL, fetch)


def dexscreener_pairs_for_tokens(cas):
    """Fetch pool rows for up to 30 mints with one shared DEX Screener request."""
    addresses = sorted(set(ca for ca in cas if CA_RE.match(str(ca or ""))))[:30]
    if not addresses:
        return []
    key = "dexscreener:batch-pools:" + ",".join(addresses)

    def fetch():
        payload = dex_get("/tokens/v1/solana/" + ",".join(addresses))
        rows = payload.get("pairs") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise RuntimeError("DEX Screener returned an invalid batched pool list")
        accepted = []
        address_set = set(addresses)
        for row in rows:
            if not isinstance(row, dict) or str(row.get("chainId") or "").lower() != "solana":
                continue
            pair = str(row.get("pairAddress") or "")
            base = str((row.get("baseToken") or {}).get("address") or "")
            quote = str((row.get("quoteToken") or {}).get("address") or "")
            if CA_RE.match(pair) and (base in address_set or quote in address_set):
                accepted.append(row)
        return accepted

    return cached(key, DEXSCREENER_MARKET_TTL, fetch)


def exact_dexscreener_pool(ca, pair_address, rows=None, force=False):
    """Return DEX Screener data only when mint and selected pool both match."""
    if not CA_RE.match(str(pair_address or "")):
        return None
    pairs = rows if rows is not None else dexscreener_pairs_for_token(ca, force=force)
    return next((p for p in pairs or []
                 if str(p.get("pairAddress") or "") == pair_address
                 and str(p.get("chainId") or "").lower() == "solana"
                 and ca in ((p.get("baseToken") or {}).get("address"),
                            (p.get("quoteToken") or {}).get("address"))), None)


def persist_token_pool_index(ca, paprika_pools, dex_pairs, selected_pair):
    """Persist pool identities from both indexes without conflating their metrics."""
    pool_rows = {}
    for row in paprika_pools or []:
        address = str(row.get("id") or "")
        if CA_RE.match(address):
            pool_rows[("dexpaprika", address)] = {
                "address": address, "source": "dexpaprika",
                "liquidityUSD": liq(row), "selected": address == selected_pair,
            }
    for row in dex_pairs or []:
        address = str(row.get("pairAddress") or "")
        if CA_RE.match(address):
            pool_rows[("dexscreener", address)] = {
                "address": address, "source": "dexscreener",
                "liquidityUSD": liq(row), "volume24h": pair_volume(row),
                "selected": address == selected_pair,
            }
    signature = tuple(sorted((source, address, bool(value.get("selected")))
                             for (source, address), value in pool_rows.items()))
    now = time.time()
    previous = _pool_index_state.get(ca)
    if previous and previous[0] == signature and now - previous[1] < 300:
        return
    try:
        con = db()
        try:
            con.execute("""INSERT INTO token_pool_index(ca,pools_json,selected_pool,updated_at)
                          VALUES(?,?,?,?) ON CONFLICT(ca) DO UPDATE SET
                          pools_json=excluded.pools_json, selected_pool=excluded.selected_pool,
                          updated_at=excluded.updated_at""",
                        (ca, json.dumps(list(pool_rows.values()), separators=(",", ":")),
                         selected_pair, time.time()))
        finally:
            con.close()
        _pool_index_state[ca] = (signature, now)
    except Exception:
        app.logger.debug("Pool index could not be persisted for %s", ca, exc_info=True)


def schedule_token_pool_index_persist(ca, paprika_pools, dex_pairs, selected_pair):
    """Persist pool identity off the quote path so slow PostgreSQL cannot delay a token page."""
    with _pool_index_pending_lock:
        if ca in _pool_index_pending:
            return
        _pool_index_pending.add(ca)

    def write():
        try:
            persist_token_pool_index(ca, paprika_pools, dex_pairs, selected_pair)
        finally:
            with _pool_index_pending_lock:
                _pool_index_pending.discard(ca)

    try:
        _pool_index_executor.submit(write)
    except RuntimeError:
        with _pool_index_pending_lock:
            _pool_index_pending.discard(ca)
        app.logger.debug("Pool index persistence could not be queued for %s", ca)


def _select_paprika_pool(paprika_pools, dex_pairs):
    """Choose the deepest common indexed pool; fall back to Paprika's best pool."""
    by_address = {str(p.get("pairAddress") or ""): p for p in dex_pairs or []}
    common = [row for row in paprika_pools or [] if str(row.get("id") or "") in by_address]
    if common:
        def common_score(row):
            pair = by_address[str(row.get("id") or "")]
            return (liq(pair) or liq(row) or 0.0, pair_volume(pair), _pair_score(row))
        return max(common, key=common_score)
    return max(paprika_pools, key=_pair_score)


def _sol_usd_pool_quote(force_pools=False):
    pools = _paprika_pools_for_token(WSOL, force=force_pools)
    if not pools:
        raise RuntimeError("DexPaprika has no indexed SOL pool available for the USD reference")
    pool = max(pools, key=_pair_score)
    quote = _paprika_quote_from_pool(WSOL, str(pool.get("id") or ""),
                                     pool_rows=pools, require_fresh=True)
    source_age = max(0.0, time.time() - float(quote.get("price_ts") or 0))
    if source_age > SOL_REFERENCE_MAX_PROVIDER_AGE_SECONDS:
        raise RuntimeError("DexPaprika SOL/USD pool update is older than %s seconds; using Jupiter reference" %
                           SOL_REFERENCE_MAX_PROVIDER_AGE_SECONDS)
    return {"price": quote["price"], "quote_source": "DexPaprika",
            "price_ts": quote["price_ts"], "quote_ts": quote["quote_ts"],
            "pair": quote["pair"], "status": "live", "block_id": None}


def _jupiter_headers():
    headers = {"Accept": "application/json"}
    api_key = os.environ.get("JUPITER_API_KEY", "").strip()
    if api_key:
        headers["x-api-key"] = api_key
    return headers


def _jupiter_get(url, params):
    """Use one conservative shared request gate for Jupiter's public APIs."""
    global _jupiter_last_request, _jupiter_cooldown_until
    with _jupiter_request_lock:
        now = time.monotonic()
        if now < _jupiter_cooldown_until:
            raise RuntimeError("Jupiter rate-limit cooldown active; wait briefly and retry")
        wait = 2.05 - (now - _jupiter_last_request)
        if wait > 0:
            time.sleep(wait)
        _jupiter_last_request = time.monotonic()
        response = http_session().get(url, params=params, headers=_jupiter_headers(), timeout=(2.5, 8))
        if response.status_code == 429:
            try:
                retry_after = float(response.headers.get("Retry-After", "15"))
            except (TypeError, ValueError):
                retry_after = 15
            _jupiter_cooldown_until = time.monotonic() + min(60, max(2.05, retry_after))
        return response


def jupiter_price_v3(mints):
    """Return validated, short-cached Price V3 reference rows for up to 50 mints."""
    addresses = list(dict.fromkeys(str(mint) for mint in mints if CA_RE.match(str(mint or ""))))[:50]
    if not addresses:
        return {}
    key = "jupiter:price:v3:" + ",".join(sorted(addresses))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] <= 5 and isinstance(hit[1], dict):
        return hit[1]
    response = _jupiter_get("https://api.jup.ag/price/v3", {"ids": ",".join(addresses)})
    if response.status_code == 429:
        raise RuntimeError("Jupiter Price V3 rate limit reached; retry after its rate window")
    if response.status_code in (401, 403):
        raise RuntimeError("Jupiter Price V3 rejected the API key")
    if response.status_code >= 400:
        raise RuntimeError("Jupiter Price V3 returned HTTP %s" % response.status_code)
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError("Jupiter Price V3 returned a malformed response")
    result = {}
    for mint in addresses:
        row = payload.get(mint)
        if not isinstance(row, dict):
            continue  # Jupiter deliberately omits tokens it cannot price reliably.
        price = _number(row.get("usdPrice"))
        block_id = row.get("blockId")
        decimals = row.get("decimals")
        if (price is None or price <= 0 or isinstance(block_id, bool)
                or not str(block_id or "").isdigit() or int(block_id) <= 0
                or isinstance(decimals, bool) or not str(decimals or "").isdigit()
                or int(decimals) < 0 or int(decimals) > 18):
            continue
        result[mint] = {"price": price, "decimals": int(decimals), "block_id": int(block_id)}
    _cache_set(key, result)
    return result


def _sol_reference_is_usable(snapshot, now=None):
    """Keep the shared quote usable between 60-second refreshes, with a small grace window."""
    if not isinstance(snapshot, dict) or not _number(snapshot.get("price")) or snapshot["price"] <= 0:
        return False
    now = time.time() if now is None else now
    received_at = _number(snapshot.get("quote_ts"))
    if received_at is None or now - received_at > SOL_REFERENCE_MAX_AGE_SECONDS or now < received_at:
        return False
    if snapshot.get("quote_source") == "DexPaprika":
        source_at = _number(snapshot.get("price_ts"))
        # DexPaprika's quote is checked strictly when fetched. After that, allow
        # the quote to remain visible for one refresh interval plus that age.
        max_source_age = SOL_REFERENCE_MAX_PROVIDER_AGE_SECONDS + SOL_REFERENCE_REFRESH_SECONDS
        return bool(source_at is not None and -2 <= now - source_at <= max_source_age)
    return bool(snapshot.get("quote_source") == "Jupiter Price V3"
                and _number(snapshot.get("block_id")) and snapshot.get("status") == "fallback")


def sol_usd_reference(force_refresh=False):
    """Return the shared SOL/USD reference; background refreshes can force a new provider read."""
    global _sol_reference_failure_log_at
    with _sol_reference_lock:
        now = time.time()
        hit = _cache.get("sol")
        # Request paths reuse the shared quote instead of triggering their own
        # provider call. The one-minute cache warmer passes force_refresh=True.
        if hit and not force_refresh and _sol_reference_is_usable(hit[1], now):
            return hit[1]
        try:
            if time.monotonic() < _paprika_cooldown_until:
                raise RuntimeError("DexPaprika is in rate-limit cooldown; using Jupiter reference")
            snapshot = _sol_usd_pool_quote(force_pools=False)
            _cache_set("sol", snapshot)
            return snapshot
        except Exception as paprika_error:
            try:
                prices = jupiter_price_v3([WSOL])
                row = prices.get(WSOL)
                if not row:
                    raise RuntimeError("Jupiter Price V3 did not return a reliable SOL reference")
                snapshot = {"price": row["price"], "quote_source": "Jupiter Price V3",
                            "price_ts": None, "source_updated_at": None,
                            "quote_ts": time.time(), "block_id": row["block_id"],
                            "pair": None, "status": "fallback"}
                _cache_set("sol", snapshot)
                if time.time() - _sol_reference_failure_log_at >= 60:
                    _sol_reference_failure_log_at = time.time()
                    app.logger.info("Using Jupiter Price V3 SOL/USD reference after DexPaprika was unavailable (%s: %s)",
                                    type(paprika_error).__name__, str(paprika_error)[:200])
                return snapshot
            except Exception as jupiter_error:
                if time.time() - _sol_reference_failure_log_at >= 60:
                    _sol_reference_failure_log_at = time.time()
                    app.logger.warning("SOL/USD references unavailable from DexPaprika and Jupiter Price V3 (%s, %s)",
                                       type(paprika_error).__name__, type(jupiter_error).__name__)
                raise RuntimeError("SOL/USD reference is unavailable from DexPaprika and Jupiter Price V3") from jupiter_error


def fresh_sol_usd_price():
    """Return a fresh USD conversion reference, falling back to Jupiter Price V3."""
    snapshot = sol_usd_reference()
    if not _sol_reference_is_usable(snapshot):
        raise RuntimeError("SOL/USD reference is stale; wait for a fresh provider update")
    return float(snapshot["price"])


def slim(p):
    """Format DexScreener discovery-card data only; never used for order quotes."""
    tx = p.get("txns") or {}
    h6 = tx.get("h6") or {}
    info = p.get("info") or {}
    base = p.get("baseToken") or {}
    price = _number(p.get("priceUsd"))
    market_cap = _number(p.get("marketCap"))
    fdv = _number(p.get("fdv"))
    liquidity = liq(p)
    return {
        "ca": base.get("address"),
        "pair": p.get("pairAddress"),
        "pair_url": p.get("url"),
        "symbol": base.get("symbol", "?"),
        "name": base.get("name", ""),
        "image": info.get("imageUrl"),
        "price": price if price and price > 0 else None,
        "mcap": market_cap if market_cap and market_cap > 0 else None,
        "fdv": fdv if fdv and fdv > 0 else None,
        "liq": liquidity,
        "liq_source": "DexScreener" if liquidity is not None else None,
        "liq_est": False,
        "vol6": pair_volume(p, "h6"),
        "chg6": _number((p.get("priceChange") or {}).get("h6")),
        "buys6": int(_number(h6.get("buys")) or 0),
        "sells6": int(_number(h6.get("sells")) or 0),
        "chg": p.get("priceChange") or {},
        "vol": p.get("volume") or {},
        "txns": {k: {"buys": int(_number((v or {}).get("buys")) or 0),
                      "sells": int(_number((v or {}).get("sells")) or 0)}
                 for k, v in tx.items()},
        "created": _number(p.get("pairCreatedAt")),
        "dex": p.get("dexId"),
        "websites": [w.get("url") for w in (info.get("websites") or []) if w.get("url")],
        "socials": [{"type": s.get("type") or s.get("platform"), "url": s.get("url")}
                    for s in (info.get("socials") or []) if s.get("url")],
    }



def _get_token_from_paprika(ca, pool_rows=None, dex_pairs=None, dex_pairs_error=None):
    """Use one selected pool for price, chart and market information."""
    pools = pool_rows if pool_rows is not None else _paprika_pools_for_token(ca)
    if not pools:
        # Free-tier pool discovery may lag new pools; record this as a useful
        # diagnostic instead of silently leaving the token endpoint in loading state.
        app.logger.info("DexPaprika has no indexed Solana pools for mint %s", ca)
        return None
    if dex_pairs_error:
        exc = dex_pairs_error
        app.logger.info("DEX Screener pool metadata unavailable for %s: %s", ca, exc)
        dex_pairs = []
    elif dex_pairs is None:
        try:
            dex_pairs = dexscreener_pairs_for_token(ca)
        except Exception as exc:
            app.logger.info("DEX Screener pool metadata unavailable for %s: %s", ca, exc)
            dex_pairs = []
    selected = _select_paprika_pool(pools, dex_pairs)
    pair = str(selected.get("id") or "")
    if not pair:
        return None
    quote_key = "paprika:display-pool:" + ca + ":" + pair
    # Work on a local copy: the cached raw DexPaprika quote must not be mutated
    # into a DEX Screener fallback, or later refreshes cannot re-evaluate it.
    quote = dict(cached(quote_key, 20, lambda: _paprika_quote_from_pool(
        ca, pair, pool_rows=pools, require_fresh=False)))
    dex_pair = exact_dexscreener_pool(ca, pair, rows=dex_pairs)
    if dex_pair:
        ds_mcap = _number(dex_pair.get("marketCap"))
        ds_fdv = _number(dex_pair.get("fdv"))
        ds_liq = liq(dex_pair)
        quote["mcap"] = ds_mcap if ds_mcap and ds_mcap > 0 else None
        quote["mcap_source"] = "DexScreener" if quote["mcap"] is not None else None
        quote["mcap_type"] = "MC" if quote["mcap"] is not None else "Unavailable"
        quote["fdv"] = ds_fdv if ds_fdv and ds_fdv > 0 else quote.get("fdv")
        quote["fdv_source"] = "DexScreener" if ds_fdv else quote.get("fdv_source")
        if ds_liq and ds_liq > 0:
            quote["liq"] = ds_liq
            quote["liq_source"] = "DexScreener"
        quote["vol"] = dex_pair.get("volume") or quote.get("vol") or {}
        quote["chg"] = dex_pair.get("priceChange") or quote.get("chg") or {}
        tx = dex_pair.get("txns") or {}
        if tx:
            quote["txns"] = {k: {"buys": int(_number((v or {}).get("buys")) or 0),
                                 "sells": int(_number((v or {}).get("sells")) or 0)}
                             for k, v in tx.items()}
        info = dex_pair.get("info") or {}
        quote["image"] = info.get("imageUrl") or quote.get("image")
        quote["websites"] = [w.get("url") for w in (info.get("websites") or [])
                             if isinstance(w, dict) and str(w.get("url") or "").startswith("https://")]
        quote["socials"] = [{"type": s.get("type") or s.get("platform"), "url": s.get("url")}
                             for s in (info.get("socials") or [])
                             if isinstance(s, dict) and str(s.get("url") or "").startswith("https://")]
        quote["market_source"] = "DexScreener"
        market_cache = _cache.get("dexscreener:pools:" + ca)
        quote["market_checked_at"] = market_cache[0] if market_cache else time.time()

    # DexPaprika's free tier can deliver data up to 60 seconds behind, and a
    # quiet pool may not receive a new price_time for longer. If its exact-pool
    # timestamp is beyond our freshness limit, use the same exact DEX Screener
    # pair for a display-only reference. Never mark that fallback executable:
    # simulated orders still require a separately validated Jupiter quote.
    paprika_age_ms = _number(quote.get("provider_price_age_ms"))
    if (dex_pair and paprika_age_ms is not None
            and paprika_age_ms > PAPRIKA_MAX_PRICE_AGE * 1000):
        market_cache = _cache.get("dexscreener:pools:" + ca)
        if market_cache:
            market_checked_at = float(market_cache[0])
            fallback_age = max(0.0, time.time() - market_checked_at)
            fallback_snapshot = _dexscreener_token_snapshot(ca, dex_pair, market_checked_at)
            fallback_price = _number((fallback_snapshot or {}).get("price"))
            if (fallback_price and fallback_price > 0
                    and fallback_age <= DEXSCREENER_FALLBACK_MAX_AGE_SECONDS):
                quote.update({
                    "price": fallback_price,
                    "quote_source": "DEX Screener",
                    "data_source": "DEX Screener",
                    "quote_ts": market_checked_at,
                    "price_ts": None,
                    "source_updated_at": None,
                    "provider_price_age_ms": None,
                    "quote_executable": False,
                    "quote_stale": fallback_age > DEXSCREENER_FALLBACK_MAX_AGE_SECONDS,
                    "status": "fallback",
                    "display_fallback_reason": "DexPaprika selected-pool timestamp is delayed",
                })

    quote["mcap_type"] = quote.get("mcap_type") or ("MC" if quote.get("mcap") is not None else "Unavailable")
    quote["all_pools"] = [{"address": str(row.get("id") or ""), "source": "dexpaprika",
                           "liquidityUSD": liq(row)} for row in pools if row.get("id")]
    quote["all_pools"].extend({"address": str(row.get("pairAddress") or ""), "source": "dexscreener",
                               "liquidityUSD": liq(row), "volume24h": pair_volume(row)}
                              for row in dex_pairs if row.get("pairAddress"))
    schedule_token_pool_index_persist(ca, pools, dex_pairs, pair)
    # Metadata/socials are not required to render a valid market quote. Fetch
    # them in the shared background cache so a slow metadata endpoint cannot
    # hold the first price response hostage.
    info, _, _, _ = cached_background(
        "paprika:token-meta:" + ca, 180,
        lambda: paprika_token_info(ca), default={}, empty_ttl=15)
    summary = (info or {}).get("summary") or {}
    if info:
        quote["symbol"] = info.get("symbol") or quote.get("symbol")
        quote["name"] = info.get("name") or quote.get("name")
        try:
            decimals = int(info.get("decimals"))
            if 0 <= decimals <= 18:
                quote["decimals"] = decimals
        except (TypeError, ValueError):
            pass
        if quote.get("fdv") is None:
            quote["fdv"] = _number(info.get("fdv") or summary.get("fdv"))
            quote["fdv_source"] = "DexPaprika" if quote.get("fdv") else None
        quote["websites"] = [info.get("website")] if str(info.get("website") or "").startswith("https://") else []
        socials = []
        if str(info.get("telegram") or "").startswith("https://"):
            socials.append({"type": "Telegram", "url": info["telegram"]})
        if str(info.get("twitter") or "").startswith("https://"):
            socials.append({"type": "X", "url": info["twitter"]})
        quote["socials"] = socials
    return quote


def _dexscreener_token_snapshot(ca, pair, provider_ts=None):
    """Build a display-only exact-pool snapshot; never treats it as an order quote."""
    if not isinstance(pair, dict):
        return None
    base = pair.get("baseToken") or {}
    quote_token = pair.get("quoteToken") or {}
    is_base = str(base.get("address") or "") == ca
    is_quote = str(quote_token.get("address") or "") == ca
    if not is_base and not is_quote:
        return None
    token = slim(pair)
    if not token.get("pair") or not CA_RE.match(str(token["pair"])):
        return None
    if is_quote:
        # priceUsd describes the base token. DEX Screener's native pair ratio
        # can derive the quote-side price, but its MC/FDV fields remain base-side
        # and must not be presented as the requested token's cap.
        base_price = _number(pair.get("priceUsd"))
        base_to_quote = _number(pair.get("priceNative"))
        token["price"] = (base_price / base_to_quote
                          if base_price and base_to_quote and base_to_quote > 0 else None)
        token["ca"] = ca
        token["symbol"] = quote_token.get("symbol") or "?"
        token["name"] = quote_token.get("name") or token["symbol"]
        token["mcap"] = None
        token["fdv"] = None
        token["image"] = None
        token["websites"] = []
        token["socials"] = []
    token.update({
        "ca": ca,
        "quote_source": "DEX Screener",
        "data_source": "DEX Screener",
        "market_source": "DEX Screener",
        "chart_source": "DexScreener",
        "quote_ts": provider_ts or time.time(),
        "price_ts": None,
        "source_updated_at": None,
        "provider_price_age_ms": None,
        "quote_executable": False,
        "quote_stale": False,
        "status": "fallback",
        "mcap_type": "MC" if token.get("mcap") is not None else "Unavailable",
        "mcap_source": "DexScreener" if token.get("mcap") is not None else None,
        "fdv_source": "DexScreener" if token.get("fdv") is not None else None,
        "market_checked_at": provider_ts or time.time(),
        "decimals": None,
        "price_sol": None,
        "all_pools": [],
    })
    return token


def _get_token_from_dexscreener(ca, rows=None):
    """Select the deepest DEX Screener pool for a read-only fallback."""
    rows = rows if rows is not None else dexscreener_pairs_for_token(ca)
    eligible = [row for row in rows
                if ca in (str((row.get("baseToken") or {}).get("address") or ""),
                          str((row.get("quoteToken") or {}).get("address") or ""))
                and CA_RE.match(str(row.get("pairAddress") or ""))]
    if not eligible:
        return None
    selected = max(eligible, key=_pair_score)
    cache_entry = _cache.get("dexscreener:pools:" + ca)
    provider_ts = cache_entry[0] if cache_entry else time.time()
    token = _dexscreener_token_snapshot(ca, selected, provider_ts)
    if token:
        token["all_pools"] = [{"address": str(row.get("pairAddress") or ""),
                               "source": "dexscreener",
                               "liquidityUSD": liq(row),
                               "volume24h": pair_volume(row),
                               "selected": row is selected}
                              for row in rows if row.get("pairAddress")]
        schedule_token_pool_index_persist(ca, [], rows, token["pair"])
    return token


def get_token(ca):
    """Resolve a token using parallel pool discovery, then one exact-pool source."""
    # DexPaprika pool discovery and DEX Screener metadata are independent. Fetch
    # them together so a slow metadata response cannot add another full provider
    # timeout to the first token-page load.
    paprika_future = _token_provider_executor.submit(_paprika_pools_for_token, ca)
    dex_future = _token_provider_executor.submit(dexscreener_pairs_for_token, ca)
    primary_error = dex_error = None
    try:
        paprika_pools = paprika_future.result()
    except Exception as exc:
        paprika_pools, primary_error = [], exc
    try:
        dex_pairs = dex_future.result()
    except Exception as exc:
        dex_pairs, dex_error = [], exc

    token = None
    if paprika_pools:
        try:
            token = _get_token_from_paprika(
                ca, pool_rows=paprika_pools, dex_pairs=dex_pairs,
                dex_pairs_error=dex_error)
        except Exception as exc:
            primary_error = primary_error or exc
    if not token and dex_pairs:
        token = _get_token_from_dexscreener(ca, rows=dex_pairs)
    gecko_error = None
    if not token:
        try:
            token = _get_token_from_gecko(ca)
        except Exception as exc:
            gecko_error = exc
            app.logger.info("GeckoTerminal token fallback unavailable for %s: %s", ca, gecko_error)
    if token:
        if primary_error:
            now = time.time()
            if now - _paprika_fallback_notice_at.get(ca, 0) >= 300:
                _paprika_fallback_notice_at[ca] = now
                app.logger.warning("Using %s display fallback for %s after DexPaprika %s",
                                   token.get("data_source") or "DEX Screener", ca, type(primary_error).__name__)
        return token
    if dex_error and not primary_error:
        primary_error = dex_error
    if gecko_error and not primary_error:
        primary_error = gecko_error
    if primary_error:
        errors = [str(error).lower() for error in (primary_error, dex_error, gecko_error) if error]
        if any("rate limit" in error or "rate-limit" in error or "429" in error for error in errors):
            raise RuntimeError("Market-data provider rate limit is active; fallback data is unavailable") from primary_error
        if any("monthly" in error and "allowance" in error for error in errors):
            raise RuntimeError("DexPaprika monthly allowance is exhausted and market-data fallbacks are unavailable") from primary_error
        raise RuntimeError("No usable exact-pool market snapshot is available") from primary_error
    return None


def collect_candidates():
    addrs = []
    paths = ("/token-boosts/top/v1", "/token-boosts/latest/v1", "/token-profiles/latest/v1")
    def fetch(path):
        try:
            payload = dex_get(path)
            if not isinstance(payload, list):
                raise RuntimeError("DEX Screener returned an invalid discovery feed")
            return True, payload, None
        except Exception as exc:
            return False, [], exc
    # These independent discovery feeds used to run one after another, multiplying
    # their network timeout on a cold start. Fetch them together instead.
    with ThreadPoolExecutor(max_workers=3) as pool:
        feeds = list(pool.map(fetch, paths))
    successful = [feed for ok, feed, _ in feeds if ok]
    failures = [error for ok, _, error in feeds if not ok]
    if not successful and failures:
        if any("rate limit" in str(error).lower() or "429" in str(error).lower()
               for error in failures):
            raise RuntimeError("DEX Screener discovery rate limit reached; using GeckoTerminal fallback") from failures[0]
        raise RuntimeError("DEX Screener discovery feeds are temporarily unavailable") from failures[0]
    for feed in successful:
        if not isinstance(feed, list):
            continue
        for item in feed:
            if not isinstance(item, dict):
                continue
            address = item.get("tokenAddress")
            if item.get("chainId") == "solana" and address and address not in addrs:
                addrs.append(address)
    return addrs[:30]  # DexScreener allows up to 30 addresses per request


def gecko_get(path, params=None):
    """Read a cached GeckoTerminal public API response with bounded timeouts."""
    query = "&".join("%s=%s" % (key, value) for key, value in sorted((params or {}).items()))
    key = "gecko:" + path + ("?" + query if query else "")

    def fetch():
        url = "https://api.geckoterminal.com/api/v2" + path
        response = http_session().get(url, params=params or {},
                                      headers={"Accept": "application/json", "User-Agent": "sol-demo-terminal/2.0"},
                                      timeout=(2.5, 8))
        if response.status_code == 429:
            raise RuntimeError("GeckoTerminal rate limit reached")
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError("GeckoTerminal returned an invalid response")
        return payload

    return cached(key, 60, fetch)


def _signed_number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def build_gecko_new_pools():
    """Normalize GeckoTerminal's new-pool feed for discovery-only display."""
    path = "/networks/solana/new_pools"
    params = {"page": 1, "include": "base_token"}
    payload = gecko_get(path, params)
    cache_key = "gecko:" + path + "?include=base_token&page=1"
    provider_ts = (_cache.get(cache_key) or (time.time(),))[0]
    provider_age = max(0, int(time.time() - provider_ts))
    rows = payload.get("data") if isinstance(payload.get("data"), list) else []
    included = {item.get("id"): item.get("attributes") or {}
                for item in payload.get("included", [])
                if isinstance(item, dict) and item.get("id")}
    tokens_by_mint = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        attrs = row.get("attributes") or {}
        relations = row.get("relationships") or {}
        base_ref = ((relations.get("base_token") or {}).get("data") or {})
        token_attrs = included.get(base_ref.get("id"), {})
        mint = str(token_attrs.get("address") or attrs.get("base_token_address") or "")
        if not mint and str(base_ref.get("id") or "").startswith("solana_"):
            mint = str(base_ref["id"]).split("_", 1)[1]
        pair = str(attrs.get("address") or row.get("id") or "")
        if not CA_RE.match(mint) or not CA_RE.match(pair):
            continue
        volumes = attrs.get("volume_usd") or {}
        txns = attrs.get("transactions") or {}
        changes = attrs.get("price_change_percentage") or {}
        volume_window = "6h" if _number(volumes.get("h6")) is not None else "24h"
        volume = _number(volumes.get("h6")) if volume_window == "6h" else _number(volumes.get("h24"))
        tx_window = "h6" if txns.get("h6") else "h24"
        tx = txns.get(tx_window) or {}
        change_window = "h6" if _signed_number(changes.get("h6")) is not None else "h24"
        change = _signed_number(changes.get(change_window))
        created = _parse_source_timestamp(attrs.get("pool_created_at"))
        token = {
            "ca": mint, "pair": pair,
            "pair_url": "https://www.geckoterminal.com/solana/pools/" + pair,
            "symbol": token_attrs.get("symbol") or "?",
            "name": token_attrs.get("name") or token_attrs.get("symbol") or "",
            "image": token_attrs.get("image_url") if str(token_attrs.get("image_url") or "").startswith("https://") else None,
            "price": _number(attrs.get("base_token_price_usd")),
            "mcap": _number(attrs.get("market_cap_usd")),
            "fdv": _number(attrs.get("fdv_usd")),
            "liq": _number(attrs.get("reserve_in_usd")),
            "liq_source": "GeckoTerminal", "liq_est": False,
            "vol6": volume or 0.0, "volume_window": volume_window,
            "chg6": change, "change_window": change_window,
            "buys6": int(_number(tx.get("buys")) or 0),
            "sells6": int(_number(tx.get("sells")) or 0),
            "chg": {}, "vol": {"h24": _number(volumes.get("h24"))},
            "txns": {}, "created": created, "dex": "GeckoTerminal",
            "websites": [], "socials": [], "feed_source": "geckoterminal",
            "market_data_source": "GeckoTerminal", "source_checked_at": provider_ts,
            "source_age_seconds": provider_age, "feed_stale": provider_age > 60,
        }
        previous = tokens_by_mint.get(mint)
        score = (token["liq"] or 0, token["vol6"] or 0)
        old_score = ((previous or {}).get("liq") or 0, (previous or {}).get("vol6") or 0)
        if previous is None or score > old_score:
            tokens_by_mint[mint] = token
    result = list(tokens_by_mint.values())
    result.sort(key=lambda token: (token.get("vol6") or 0, token.get("liq") or 0), reverse=True)
    return result[:24]


def _get_token_from_gecko(ca):
    """Return a display-only exact-pool GeckoTerminal snapshot when other feeds fail."""
    path = "/networks/solana/tokens/" + ca + "/pools"
    params = {"page": 1, "include": "base_token,quote_token"}
    payload = gecko_get(path, params)
    rows = payload.get("data") if isinstance(payload.get("data"), list) else []
    included = {item.get("id"): item.get("attributes") or {}
                for item in payload.get("included", [])
                if isinstance(item, dict) and item.get("id")}
    eligible = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        attrs = row.get("attributes") or {}
        relations = row.get("relationships") or {}
        base_id = ((relations.get("base_token") or {}).get("data") or {}).get("id")
        quote_id = ((relations.get("quote_token") or {}).get("data") or {}).get("id")
        base = included.get(base_id, {})
        quote = included.get(quote_id, {})
        base_mint = str(base.get("address") or (str(base_id).split("_", 1)[1] if str(base_id or "").startswith("solana_") else ""))
        quote_mint = str(quote.get("address") or (str(quote_id).split("_", 1)[1] if str(quote_id or "").startswith("solana_") else ""))
        is_base, is_quote = ca == base_mint, ca == quote_mint
        pair = str(attrs.get("address") or row.get("id") or "")
        if not (is_base or is_quote) or not CA_RE.match(pair):
            continue
        eligible.append((row, attrs, base if is_base else quote, is_base, pair))
    if not eligible:
        return None
    row, attrs, token_attrs, is_base, pair = max(
        eligible, key=lambda item: (_number(item[1].get("reserve_in_usd")) or 0,
                                   _number((item[1].get("volume_usd") or {}).get("h24")) or 0))
    volumes = attrs.get("volume_usd") or {}
    cache_key = "gecko:" + path + "?include=base_token,quote_token&page=1"
    provider_ts = (_cache.get(cache_key) or (time.time(),))[0]
    now = time.time()
    price_field = "base_token_price_usd" if is_base else "quote_token_price_usd"
    market_cap = _number(attrs.get("market_cap_usd")) if is_base else None
    fdv = _number(attrs.get("fdv_usd")) if is_base else None
    pool_rows = [{"address": item[4], "source": "geckoterminal",
                  "liquidityUSD": _number(item[1].get("reserve_in_usd")),
                  "selected": item[4] == pair}
                 for item in eligible]
    return {
        "ca": ca, "pair": pair,
        "pair_url": "https://www.geckoterminal.com/solana/pools/" + pair,
        "symbol": token_attrs.get("symbol") or "?",
        "name": token_attrs.get("name") or token_attrs.get("symbol") or "",
        "image": token_attrs.get("image_url") if str(token_attrs.get("image_url") or "").startswith("https://") else None,
        "price": _number(attrs.get(price_field)), "mcap": market_cap,
        "mcap_source": "GeckoTerminal" if market_cap else None,
        "mcap_type": "MC" if market_cap else "Unavailable",
        "fdv": fdv, "fdv_source": "GeckoTerminal" if fdv else None,
        "liq": _number(attrs.get("reserve_in_usd")), "liq_source": "GeckoTerminal",
        "vol": {"h24": _number(volumes.get("h24"))},
        "vol6": _number(volumes.get("h6")) or 0.0,
        "quote_source": "GeckoTerminal", "data_source": "GeckoTerminal",
        "market_source": "GeckoTerminal", "chart_source": "DexScreener",
        "quote_ts": provider_ts, "market_checked_at": provider_ts,
        "source_updated_at": None, "provider_price_age_ms": None,
        "status": "fallback", "quote_executable": False,
        "quote_stale": max(0.0, now - provider_ts) > 30,
        "all_pools": pool_rows, "decimals": None, "price_sol": None,
    }


def scan_traction(tokens):
    """Compare discovery-feed activity snapshots and store measured traction alerts."""
    now = int(time.time())
    con = db()
    try:
        for t in tokens or []:
            ca = t.get("ca")
            if not ca or not CA_RE.match(ca):
                continue
            vol5 = _number((t.get("vol") or {}).get("m5")) or 0.0
            tx5 = (t.get("txns") or {}).get("m5") or {}
            buys5 = int(_number(tx5.get("buys")) or 0)
            sells5 = int(_number(tx5.get("sells")) or 0)
            previous = con.execute("SELECT * FROM traction_snapshots WHERE ca=?", (ca,)).fetchone()
            alerted_at = int(previous["alerted_at"] or 0) if previous else 0
            if previous and now - int(previous["ts"] or 0) <= 300:
                old_vol = float(previous["vol5"] or 0)
                old_buys = int(previous["buys5"] or 0)
                growth = ((vol5 - old_vol) / max(old_vol, 25.0)) if vol5 > old_vol else 0.0
                buy_growth = buys5 - old_buys
                ratio = buys5 / max(sells5, 1)
                # Require both growing activity and meaningful current participation.
                qualifies = (vol5 >= 150 and buys5 >= 8 and buy_growth >= 3
                             and growth >= 0.55 and ratio >= 1.25)
                if qualifies and now - alerted_at >= 900:
                    score = min(99, max(50, int(50 + growth * 28 + min(buy_growth, 20))))
                    reason = "%d%% 5m volume growth · %d buys / %d sells" % (round(growth * 100), buys5, sells5)
                    con.execute("INSERT INTO traction_alerts(ca,symbol,image,score,reason,ts) VALUES(?,?,?,?,?,?)",
                                (ca, t.get("symbol") or "TOKEN", t.get("image"), score, reason, now))
                    alerted_at = now
            if previous:
                con.execute("""UPDATE traction_snapshots SET symbol=?,name=?,image=?,vol5=?,buys5=?,
                              sells5=?,mcap=?,ts=?,alerted_at=? WHERE ca=?""",
                            (t.get("symbol"), t.get("name"), t.get("image"), vol5, buys5, sells5,
                             t.get("mcap"), now, alerted_at, ca))
            else:
                con.execute("""INSERT INTO traction_snapshots(ca,symbol,name,image,vol5,buys5,sells5,mcap,ts,alerted_at)
                              VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (ca, t.get("symbol"), t.get("name"), t.get("image"), vol5, buys5,
                             sells5, t.get("mcap"), now, 0))
        con.execute("DELETE FROM traction_alerts WHERE ts<?", (now - 7 * 86400,))
    except Exception:
        app.logger.exception("Traction snapshot update failed")
    finally:
        con.close()


def build_trending():
    """Build discovery cards; actual token pages and paper fills re-resolve via DexPaprika."""
    primary_error = None
    try:
        addrs = collect_candidates()
        pairs = []
        if addrs:
            data = dex_get("/tokens/v1/solana/" + ",".join(addrs))
            pairs = data.get("pairs") or [] if isinstance(data, dict) else (data or [])
            if not isinstance(pairs, list):
                raise RuntimeError("DEX Screener returned an invalid token pool list")
    except Exception as exc:
        pairs, primary_error = [], exc
    # The discovery response already contains exact DEX Screener pool rows.
    # Seed the shared per-mint pool cache so opening a token card does not make
    # another request to /token-pairs/v1 (which is commonly rate limited).
    pools_by_mint = {}
    for p in pairs:
        if not isinstance(p, dict) or str(p.get("chainId") or "").lower() != "solana":
            continue
        pair_address = str(p.get("pairAddress") or "")
        if not CA_RE.match(pair_address):
            continue
        for token_info in (p.get("baseToken") or {}, p.get("quoteToken") or {}):
            mint = str(token_info.get("address") or "")
            if CA_RE.match(mint):
                pools_by_mint.setdefault(mint, []).append(p)
    for mint, pool_rows in pools_by_mint.items():
        _cache_set("dexscreener:pools:" + mint, pool_rows)
    best = {}
    for p in pairs:
        if p.get("chainId") != "solana":
            continue
        ca = (p.get("baseToken") or {}).get("address")
        if not ca:
            continue
        if ca not in best or _pair_score(p) > _pair_score(best[ca]):
            best[ca] = p
    tokens = [slim(p) for p in best.values()]
    tokens = [t for t in tokens if t["vol6"] > 0]
    tokens.sort(key=lambda t: t["vol6"], reverse=True)
    tokens = tokens[:24]
    if tokens:
        for token in tokens:
            token["market_checked_at"] = time.time()
            token["market_data_source"] = "DexScreener"
        sp = _sp_cached()
        if sp is None:
            cached_background("sol", SOL_REFERENCE_REFRESH_SECONDS, lambda: sol_usd_reference(force_refresh=True))
        for t in tokens:
            t["grad"] = graduation(t["ca"], t, sp)   # pump.fun curve progress for the coin tiles
        return tokens
    try:
        gecko_tokens = build_gecko_new_pools()
        if gecko_tokens:
            app.logger.warning("Discovery is using GeckoTerminal new-pool fallback after DexScreener returned no usable feed")
            return gecko_tokens
    except Exception as gecko_error:
        app.logger.info("GeckoTerminal discovery fallback unavailable: %s", gecko_error)
        if primary_error:
            combined = (str(primary_error) + " " + str(gecko_error)).lower()
            if "rate limit" in combined or "rate-limit" in combined or "429" in combined or "cooldown" in combined:
                raise RuntimeError("Discovery providers are rate-limited or in cooldown; fallback is unavailable") from primary_error
            raise RuntimeError("DEX Screener and GeckoTerminal discovery feeds are temporarily unavailable") from primary_error
        raise
    if primary_error:
        primary_text = str(primary_error).lower()
        if "rate limit" in primary_text or "rate-limit" in primary_text or "429" in primary_text or "cooldown" in primary_text:
            raise RuntimeError("DEX Screener discovery rate limit is active and GeckoTerminal returned no pools") from primary_error
        raise RuntimeError("DEX Screener discovery returned no usable pools; GeckoTerminal fallback was empty") from primary_error
    return []


# ---------- API ----------
@app.route("/api/sol")
def api_sol():
    t, warming, has_cache, quote_ts = cached_background("sol", SOL_REFERENCE_REFRESH_SECONDS, lambda: sol_usd_reference(force_refresh=True))
    now = time.time()
    local_age_ms = max(0, int((now - float((t or {}).get("quote_ts") or quote_ts or 0)) * 1000))
    source_age_ms = None
    if t and t.get("quote_source") == "DexPaprika" and _number(t.get("price_ts")) is not None:
        source_age_ms = max(0, int((now - float(t["price_ts"])) * 1000))
    age_ms = max(local_age_ms, source_age_ms or 0)
    max_age_ms = ((SOL_REFERENCE_MAX_PROVIDER_AGE_SECONDS + SOL_REFERENCE_REFRESH_SECONDS) * 1000
                  if t and t.get("quote_source") == "DexPaprika"
                  else SOL_REFERENCE_MAX_AGE_SECONDS * 1000)
    fresh = bool(_sol_reference_is_usable(t, now) and age_ms <= max_age_ms)
    status = (t or {}).get("status", "stale")
    if fresh and (source_age_ms or 0) > 12000:
        status = "delayed"
    response = jsonify({"price": t["price"] if fresh else None,
                        "quote_age_ms": age_ms, "quote_stale": not fresh,
                        "source": (t or {}).get("quote_source"),
                        "status": status,
                        "source_updated_at": (t or {}).get("source_updated_at") or (t or {}).get("price_ts"),
                        "block_id": (t or {}).get("block_id"),
                        "refreshing": bool(warming), "available": bool(fresh)})
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


@app.route("/api/trending")
def api_trending():
    tokens, warming, has_cache, cached_at = cached_background(
        "trending", 90, build_trending, default=[], empty_ttl=30)
    scan_traction_background(tokens)
    response = jsonify(tokens)
    response.headers["X-Feed-Warming"] = "1" if warming else "0"
    response.headers["X-Feed-Source"] = (tokens[0].get("feed_source") or "dexscreener") if tokens else "unavailable"
    if cached_at:
        response.headers["X-Feed-Age"] = str(max(0, int(time.time() - cached_at)))
    if tokens and tokens[0].get("source_age_seconds") is not None:
        response.headers["X-Feed-Data-Age"] = str(int(tokens[0]["source_age_seconds"]))
    retry_after = max(0, int(math.ceil(_backoff.get("trending", 0) - time.time())))
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    response.headers["X-Feed-Status"] = "stale" if tokens and tokens[0].get("feed_stale") else "refreshing" if warming else "ready" if has_cache else "unavailable"
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.get("/api/traction-alerts")
def api_traction_alerts():
    # The same cached discovery scan powers cards and alerts; this avoids an API call per user.
    tokens, warming, _, _ = cached_background("trending", 90, build_trending, default=[], empty_ttl=30)
    scan_traction_background(tokens)
    con = db()
    try:
        rows = con.execute("SELECT id,ca,symbol,image,score,reason,ts FROM traction_alerts "
                           "WHERE ts>? ORDER BY id DESC LIMIT 20", (int(time.time()) - 86400,)).fetchall()
    finally:
        con.close()
    response = jsonify(alerts=[dict(r) for r in rows], warming=warming)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.get("/api/market-caps")
def api_market_caps():
    """Return batched DEX Screener caps without confusing the pair's base token."""
    raw = request.args.get("ca", "")
    cas = list(dict.fromkeys(x.strip() for x in raw.split(",") if CA_RE.match(x.strip())))[:30]
    quotes = {}
    checked_at = int(time.time())
    if not cas:
        return jsonify(quotes=quotes, checked_at=checked_at, source="DexScreener")
    cache_key = "dexscreener:batch-pools:" + ",".join(sorted(cas))
    try:
        pairs = dexscreener_pairs_for_tokens(cas)
        cache_entry = _cache.get(cache_key)
        fetched_at = int(cache_entry[0]) if cache_entry else checked_at
        checked_at = fetched_at
        is_stale = int(time.time()) - fetched_at > MARKET_CAP_DISPLAY_MAX_AGE
        for address in cas:
            eligible = [row for row in pairs
                        if address in (str((row.get("baseToken") or {}).get("address") or ""),
                                       str((row.get("quoteToken") or {}).get("address") or ""))]
            # Prefer rows that actually quote the requested token as the base;
            # DEX Screener's marketCap/fdv fields describe the base token only.
            base_rows = [row for row in eligible
                         if str((row.get("baseToken") or {}).get("address") or "") == address]
            pair = max(base_rows or eligible, key=_pair_score) if eligible else None
            base_matches = bool(pair and str((pair.get("baseToken") or {}).get("address") or "") == address)
            mc = _number(pair.get("marketCap")) if pair and base_matches else None
            fdv = _number(pair.get("fdv")) if pair and base_matches else None
            snapshot = _dexscreener_token_snapshot(address, pair, fetched_at) if pair else None
            quotes[address] = {
                "mcap": mc if mc and mc > 0 and not is_stale else None,
                "mcap_type": "MC" if mc and mc > 0 and not is_stale else "Unavailable",
                "fdv": fdv if fdv and fdv > 0 and not is_stale else None,
                "price": _number((snapshot or {}).get("price")) if not is_stale else None,
                "liq": liq(pair) if pair and not is_stale else None,
                "pair": pair.get("pairAddress") if pair else None,
                "source": "DexScreener", "source_updated_at": None,
                "checked_at": fetched_at,
                "status": "stale" if is_stale else "available" if mc and mc > 0
                         else "market_cap_unavailable" if pair else "no_pair",
            }
    except Exception as exc:
        app.logger.info("DEX Screener batched market-cap read unavailable: %s", exc)
        for address in cas:
            quotes[address] = {"mcap": None, "mcap_type": "Unavailable", "fdv": None,
                               "price": None, "liq": None, "pair": None,
                               "source": "DexScreener", "source_updated_at": None,
                               "checked_at": checked_at, "status": "provider_unavailable"}
    response = jsonify(quotes=quotes, checked_at=checked_at, source="DexScreener")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/api/mcap/<ca>/refresh")
def api_mcap_refresh(ca):
    """Refresh exact-pool metrics, falling back to a non-tradable snapshot."""
    if not CA_RE.match(ca):
        return jsonify(error="Invalid contract address"), 400
    selected_pair = (request.args.get("pair") or "").strip() or None
    if not selected_pair:
        return jsonify(error="The chart pool is not identified. Reload the token page before refreshing its quote."), 409
    using_fallback = False
    ds_pair = None
    try:
        quote = fresh_verified_dexpaprika_quote(ca, selected_pair)
    except Exception as exc:
        app.logger.info("Manual DexPaprika quote refresh unavailable for %s: %s", ca, exc)
        try:
            ds_pair = exact_dexscreener_pool(ca, selected_pair, force=False)
            cache_entry = _cache.get("dexscreener:pools:" + ca)
            quote = _dexscreener_token_snapshot(ca, ds_pair, cache_entry[0] if cache_entry else time.time())
        except Exception as fallback_exc:
            app.logger.info("DEX Screener exact-pool fallback unavailable for %s: %s", ca, fallback_exc)
            quote = None
        if not quote:
            return jsonify(error="No current market snapshot is available. Demo orders remain paused."), 503
        using_fallback = True
    if not using_fallback:
        try:
            ds_pair = exact_dexscreener_pool(ca, selected_pair, force=False)
        except Exception as exc:
            app.logger.info("DEX Screener selected-pool metrics unavailable for %s: %s", ca, exc)
        ds_mcap = _number(ds_pair.get("marketCap")) if ds_pair else None
        ds_liq = liq(ds_pair) if ds_pair else None
        quote["mcap"] = ds_mcap if ds_mcap and ds_mcap > 0 else None
        quote["mcap_source"] = "DexScreener" if quote["mcap"] is not None else None
        quote["mcap_type"] = "MC" if quote["mcap"] is not None else "Unavailable"
        quote["fdv"] = (_number(ds_pair.get("fdv")) or quote.get("fdv")) if ds_pair else quote.get("fdv")
        if ds_liq and ds_liq > 0:
            quote["liq"] = ds_liq
            quote["liq_source"] = "DexScreener"
        quote["market_source"] = "DexScreener" if ds_pair else None
        ds_cache = _cache.get("dexscreener:pools:" + ca)
        quote["market_checked_at"] = ds_cache[0] if ds_pair and ds_cache else None
    stamp = quote["quote_ts"]
    _cache_set("tok:" + ca, quote, stamp)
    with _cache_lock:
        cached_keys = tuple(_cache)
    for key in cached_keys:
        if key.startswith("profile-prices:") and ca in key:
            _cache_delete(key)
        elif key.startswith("px:") and ca in key:
            _cache_delete(key)
    response = jsonify(
        price=quote.get("price"), mcap=quote.get("mcap"), mcap_source=quote.get("mcap_source"),
        mcap_type=quote.get("mcap_type", "Unavailable"),
        liq=quote.get("liq"), liq_source=quote.get("liq_source"), fdv=quote.get("fdv"),
        fdv_source=quote.get("fdv_source"), pair=quote.get("pair"),
        source="DexScreener" if using_fallback else "DexPaprika",
        quote_source="DexScreener" if using_fallback else "DexPaprika",
        market_source=quote.get("market_source"), status="fallback" if using_fallback else "live",
        market_checked_at=quote.get("market_checked_at"), chart_source="DexScreener",
        quote_stale=bool((using_fallback and time.time() - stamp > 30)
                         or (not using_fallback and (_number(quote.get("provider_price_age_ms")) is None
                             or quote.get("provider_price_age_ms") > PAPRIKA_MAX_PRICE_AGE * 1000))),
        data_status=("stale" if ((using_fallback and time.time() - stamp > 30)
                                 or (not using_fallback and (_number(quote.get("provider_price_age_ms")) is None
                                     or quote.get("provider_price_age_ms") > PAPRIKA_MAX_PRICE_AGE * 1000)))
                     else "fallback" if using_fallback
                     else "delayed" if (_number(quote.get("provider_price_age_ms")) or 0) > 10000 else "live"),
        quote_age_ms=max(0, int((time.time() - stamp) * 1000)),
        quote_executable=not using_fallback, ts=stamp, price_ts=quote.get("price_ts"),
        provider_price_age_ms=quote.get("provider_price_age_ms"), vol=quote.get("vol"),
        chg=quote.get("chg"), txns=quote.get("txns"), symbol=quote.get("symbol"), name=quote.get("name"),
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/api/token/<ca>/community")
def api_token_community(ca):
    """Public community snapshot: accounts holding or following this demo token."""
    if not CA_RE.match(ca):
        return jsonify(error="Invalid contract address"), 400
    uid = session.get("uid")
    con = db()
    try:
        holding_count = con.execute(
            "SELECT COUNT(*) AS n FROM positions WHERE ca=? AND tokens>0", (ca,)).fetchone()["n"]
        interest_count = con.execute(
            "SELECT COUNT(*) AS n FROM token_interests WHERE ca=?", (ca,)).fetchone()["n"]
        holder_rows = con.execute(
            """SELECT u.username,u.display_name,(u.avatar IS NOT NULL) AS has_avatar,
                      u.last_seen,p.tokens,p.cost_usd,p.cost_sol
               FROM positions p JOIN users u ON u.id=p.user_id
               WHERE p.ca=? AND p.tokens>0
               ORDER BY CASE WHEN u.last_seen>? THEN 0 ELSE 1 END,u.last_seen DESC,p.tokens DESC
               LIMIT 12""", (ca, int(time.time())-ONLINE_WINDOW)).fetchall()
        interest_rows = con.execute(
            """SELECT u.username,u.display_name,(u.avatar IS NOT NULL) AS has_avatar,
                      u.last_seen,i.created_at
               FROM token_interests i JOIN users u ON u.id=i.user_id
               WHERE i.ca=?
               ORDER BY CASE WHEN u.last_seen>? THEN 0 ELSE 1 END,u.last_seen DESC,i.created_at DESC
               LIMIT 12""", (ca, int(time.time())-ONLINE_WINDOW)).fetchall()
        mine = False
        if uid:
            mine = bool(con.execute("SELECT 1 FROM token_interests WHERE user_id=? AND ca=?",
                                    (uid, ca)).fetchone())
    finally:
        con.close()

    # Use one shared current quote for every holder. If the quote/liquidity is
    # unavailable, disclose that rather than comparing against cost basis as if it
    # were today's market value.
    # A missing/unindexed market quote is a normal feed state, not a server error.
    # Keep holder count and interest data available while clearly marking valuations
    # unavailable until a valid current indexed quote exists.
    current = {}
    token_hit = _cache.get("tok:" + ca)
    if token_hit and isinstance(token_hit[1], dict):
        candidate = token_hit[1]
        quote_age_ms = max(0, int((time.time() - token_hit[0]) * 1000))
        source_ts = _number(candidate.get("price_ts"))
        source_age_ms = max(0, int((time.time() - source_ts) * 1000)) if source_ts else None
        if quote_age_ms <= 35000 and source_age_ms is not None and source_age_ms <= PAPRIKA_MAX_PRICE_AGE * 1000:
            current = dict(candidate)
            current["quote_age_ms"] = quote_age_ms
            current["quote_stale"] = False
    if not current:
        marks = get_prices([ca])
        current = marks.get(ca) if isinstance(marks, dict) else None
        current = current if isinstance(current, dict) else {}
    current_price = _number(current.get("price"))
    current_liq = _number(current.get("liq"))
    current_age = _number(current.get("quote_age_ms"))
    current_fresh = bool(not current.get("quote_stale")
                         and current_age is not None and current_age <= 35000)
    def public_member(row, holder=False):
        member = {
            "username": row["username"],
            "display_name": row["display_name"] or row["username"],
            "avatar": avatar_ref(row["username"], row["has_avatar"]),
            "online": is_online(row["last_seen"]),
            "last_seen": row["last_seen"],
        }
        if holder:
            tokens = float(row["tokens"] or 0)
            cost = float(row["cost_usd"] or 0)
            valid = bool(current_fresh and current_price and current_price > 0
                         and current_liq and current_liq > 0)
            value = tokens * current_price if valid else None
            pnl = value - cost if valid else None
            member.update(tokens_held=tokens, value_usd=value, pnl_usd=pnl,
                          pnl_pct=(pnl / cost * 100 if valid and cost > 0 else None),
                          valuation_status="latest_indexed" if valid else "unavailable")
        return member

    response = jsonify(
        holders=[public_member(r, True) for r in holder_rows],
        interested=[public_member(r) for r in interest_rows],
        holding_count=int(holding_count or 0), interested_count=int(interest_count or 0),
        me_interested=mine, sampled_at=int(time.time()))
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.post("/api/token/<ca>/interest")
def api_token_interest(ca):
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in to add yourself to the token community list."), 401
    if not CA_RE.match(ca):
        return jsonify(error="Invalid contract address"), 400
    data = request.get_json(silent=True) or {}
    interested = bool(data.get("interested"))
    con = db()
    try:
        if interested:
            con.execute("INSERT INTO token_interests(user_id,ca,created_at) VALUES(?,?,?) "
                        "ON CONFLICT(user_id,ca) DO NOTHING", (uid, ca, int(time.time())))
        else:
            con.execute("DELETE FROM token_interests WHERE user_id=? AND ca=?", (uid, ca))
    finally:
        con.close()
    return jsonify(ok=True, interested=interested)


@app.route("/api/token/<ca>")
def api_token(ca):
    if not CA_RE.match(ca):
        return jsonify({"error": "Invalid contract address"}), 400
    key = "tok:" + ca
    t, warming, has_cache, quote_ts = cached_background(key, 30, lambda: get_token(ca), empty_ttl=15)
    if not has_cache:
        failure = _background_refresh_errors.get(key)
        now = time.time()
        cooldown_left = max(0.0, _backoff.get(key, 0.0) - now)
        if failure and (now - failure[0] <= 10 or cooldown_left > 0):
            retry_ms = max(1200, min(60000, int(max(cooldown_left, 1.2) * 1000)))
            response = jsonify({
                "error": "The market-data provider did not return a usable quote. The app is retrying; no old price will be used.",
                "provider_detail": failure[1],
                "retry_after_ms": retry_ms,
            })
            response.status_code = 503
        else:
            response = jsonify({"loading": True, "retry_after_ms": 1200})
            response.status_code = 202
        response.headers["Cache-Control"] = "no-store, no-cache, max-age=0"
        response.headers["Retry-After"] = str(max(1, int(math.ceil(cooldown_left))))
        return response
    if not t and warming:
        response = jsonify({"loading": True, "retry_after_ms": 1500})
        response.status_code = 202
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response
    if not t:
        return jsonify({"error": "Token not found on Solana"}), 404
    t = dict(t)
    if t.get("status") == "fallback":
        # DEX Screener snapshots have a fetch time but no provider price time.
        # Show them as fallback data only for a short bounded age and never as
        # an executable/current DexPaprika quote.
        t["ts"] = _number(t.get("quote_ts")) or quote_ts or time.time()
        fetch_age = max(0.0, time.time() - t["ts"])
        t["quote_age_ms"] = int(fetch_age * 1000)
        fallback_max_age = (DEXSCREENER_FALLBACK_MAX_AGE_SECONDS
                            if str(t.get("quote_source") or "").lower() == "dex screener" else 30)
        t["quote_stale"] = bool(fetch_age > fallback_max_age or not _number(t.get("price")))
        t["provider_price_age_ms"] = None
        t["data_status"] = "stale" if t["quote_stale"] else "fallback"
    else:
        t["ts"] = quote_ts if quote_ts is not None else time.time()
        fetch_age = max(0.0, time.time() - t["ts"])
        source_age = max(0.0, time.time() - float(t.get("price_ts") or 0)) if t.get("price_ts") else 10**9
        t["quote_age_ms"] = int(fetch_age * 1000)
        t["provider_price_age_ms"] = int(source_age * 1000)
        # Local response-cache age does not make the provider observation old.
        # Use the source timestamp for market freshness consistently.
        t["quote_stale"] = bool(source_age > PAPRIKA_MAX_PRICE_AGE or not _number(t.get("price")))
        t["data_status"] = "stale" if t["quote_stale"] else "delayed" if source_age > 10000 else "live"
    t["refreshing"] = warming
    t["data_source"] = t.get("quote_source") or "DexPaprika"
    t["quote_executable"] = bool(
        t.get("status") != "fallback" and not t["quote_stale"] and _number(t.get("price")) and t["price"] > 0
        and _number(t.get("liq")) and t["liq"] > 0
    )
    t["mcap_source"] = t.get("mcap_source") or (
        "Unavailable from DEX Screener" if t.get("status") == "fallback"
        else "Not provided by DexPaprika")
    t["max_buy_usd"] = (t["liq"] * MAX_BUY_LIQ_PCT) if t.get("liq") else None
    try:
        add_extras_fast(t, ca)
    except Exception:
        app.logger.exception("Could not add token history for %s", ca)
    response = jsonify(t)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


# ---------- Database & accounts ----------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("SOL_DEMO_DB", "").strip() or os.path.join(BASE_DIR, "sol_demo.db")
START_SOL = 1.0          # every new account starts with 1 demo SOL
MIN_BUY_SOL = 0.01
# Token cleanup: ONE flat demo fee per successful batch, however many tokens it removes.
CLEANUP_FEE_USD = Decimal("1.00")
CLEANUP_MAX_TOKENS = 50
try:
    # A held token whose deepest indexed pool holds less than this is treated as dead/rugged.
    CLEANUP_DEAD_LIQUIDITY_USD = max(0.0, float(os.environ.get("CLEANUP_DEAD_LIQUIDITY_USD", "100")))
except (TypeError, ValueError):
    CLEANUP_DEAD_LIQUIDITY_USD = 100.0
try:
    # A position whose sell price is this far below your average entry can't be sold normally:
    # the only way out is Clean Up. (Server-side rule; the browser only mirrors it for display.)
    SELL_LOSS_BLOCK_PCT = min(99.0, max(1.0, float(os.environ.get("SELL_LOSS_BLOCK_PCT", "95"))))
except (TypeError, ValueError):
    SELL_LOSS_BLOCK_PCT = 95.0
SL_MAX_PCT = SELL_LOSS_BLOCK_PCT - 1.0   # a stop loss must trigger before the sell lock does
SELL_LOSS_BLOCK_MESSAGE = ("This token is down %.0f%% or more from your entry, so it can't be sold normally. "
                           "Use Clean Up to remove it." % SELL_LOSS_BLOCK_PCT)
SOUND_KEYS = ("buy", "sell", "tip", "cleanup", "notification", "leaderboard")
SOUND_DEFAULTS = dict({"master": True}, **{k: True for k in SOUND_KEYS})
MAX_BUY_LIQ_PCT = 0.10   # one buy can't be bigger than 10% of the pool's liquidity
USER_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")


def _load_secret():
    """Secret key used to sign login cookies. Created once and saved in secret.key."""
    path = os.path.join(BASE_DIR, "secret.key")
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    key = secrets.token_hex(32)
    with open(path, "w") as f:
        f.write(key)
    return key


_configured_secret = os.environ.get("SECRET_KEY", "").strip()
_is_production = os.environ.get("APP_ENV", "").lower() == "production" or bool(os.environ.get("RENDER"))
if _is_production and not os.environ.get("DATABASE_URL", "").strip():
    raise RuntimeError("DATABASE_URL must point to persistent PostgreSQL in production")
if _is_production and not _configured_secret:
    raise RuntimeError("SECRET_KEY must be configured for production")
app.secret_key = _configured_secret or _load_secret()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "1" if os.environ.get("RENDER") else "0") == "1",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
_app_log_handler = logging.StreamHandler()
_app_log_handler.setFormatter(StructuredLogFormatter())
app.logger.handlers = [_app_log_handler]
app.logger.propagate = False
app.logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())


def _database_unavailable_response(exc):
    """Return a retryable service error instead of a generic 500 on DB outages."""
    app.logger.warning("Database connection failed while serving %s (%s)",
                       request.path, type(exc).__name__)
    if request.path.startswith("/api/"):
        response = jsonify(error="Account data is temporarily unavailable. Please retry shortly.")
    else:
        response = Response("Database temporarily unavailable. Please retry shortly.",
                            status=503, mimetype="text/plain")
    response.status_code = 503
    response.headers["Retry-After"] = "2"
    response.headers["Cache-Control"] = "no-store"
    return response


if psycopg2 is not None:
    app.register_error_handler(psycopg2.OperationalError, _database_unavailable_response)
    app.register_error_handler(psycopg2.InterfaceError, _database_unavailable_response)


class SafePostgresPool:
    """Small bounded pool that never holds a Python lock during network I/O.

    psycopg2's ThreadedConnectionPool can open a new socket while holding its
    internal mutex. A slow TLS connect can then stall every other getconn()
    caller. This pool uses a semaphore for capacity and a thread-safe idle
    queue; connects, health checks and closes all happen outside queue locks.
    """
    def __init__(self, url, maxconn=12):
        self.url = url
        self.maxconn = maxconn
        self._slots = threading.BoundedSemaphore(maxconn)
        self._idle = queue.LifoQueue(maxsize=maxconn)
        self._connect_kwargs = dict(
            cursor_factory=RealDictCursor,
            sslmode="require",
            connect_timeout=8,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=5,
            application_name="sol-demo-terminal",
        )

    def getconn(self, timeout=8):
        if not self._slots.acquire(timeout=timeout):
            raise psycopg2.OperationalError(
                "PostgreSQL connection pool is busy; timed out waiting for a slot")
        raw = None
        try:
            try:
                raw = self._idle.get_nowait()
            except queue.Empty:
                # This network operation is deliberately outside the queue lock.
                raw = psycopg2.connect(self.url, **self._connect_kwargs)
            if raw.closed:
                raise psycopg2.OperationalError("Pooled PostgreSQL connection is closed")
            status = raw.get_transaction_status()
            if status != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
                raw.rollback()
            if not raw.autocommit:
                raw.autocommit = True
            return raw
        except Exception:
            if raw is not None:
                try:
                    raw.close()
                except Exception:
                    pass
            self._slots.release()
            raise

    def putconn(self, raw, close=False):
        """Return an idle connection, or discard it; always release its slot."""
        if raw is None:
            return
        discard = bool(close)
        try:
            if not discard:
                if raw.closed:
                    discard = True
                else:
                    status = raw.get_transaction_status()
                    if status != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
                        raw.rollback()
                    if not raw.autocommit:
                        raw.autocommit = True
            if discard:
                try:
                    raw.close()
                except Exception:
                    pass
            else:
                try:
                    self._idle.put_nowait(raw)
                except queue.Full:
                    try:
                        raw.close()
                    except Exception:
                        pass
        except Exception:
            try:
                raw.close()
            except Exception:
                pass
        finally:
            self._slots.release()


def postgres_pool(url):
    global _pg_pool
    with _pg_pool_lock:
        if _pg_pool is None or getattr(_pg_pool, "url", None) != url:
            _pg_pool = SafePostgresPool(url, maxconn=12)
        return _pg_pool


class PostgresConnection:
    """Compatibility wrapper for PostgreSQL and the app's SQLite-style SQL."""
    def __init__(self, raw, pool):
        self.raw = raw
        self.pool = pool

    def execute(self, sql, params=()):
        sql = sql.replace("?", "%s")
        cur = self.raw.cursor()
        cur.execute(sql, params)
        return cur

    def close(self):
        raw, self.raw = self.raw, None
        if raw is None:
            return
        discard = bool(raw.closed)
        if not discard:
            try:
                if raw.get_transaction_status() != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
                    raw.rollback()
            except Exception:
                discard = True
        self.pool.putconn(raw, close=discard)


def db():
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if database_url:
        if psycopg2 is None:
            raise RuntimeError("Install psycopg2-binary to use DATABASE_URL")
        pool = postgres_pool(database_url)
        last_error = None
        for attempt in range(2):
            raw = None
            try:
                raw = pool.getconn(timeout=8)
                if raw.closed:
                    raise psycopg2.OperationalError("Pooled PostgreSQL connection is closed")
                # Always restore an idle state before changing autocommit.
                status = raw.get_transaction_status()
                if status != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
                    raw.rollback()
                if not raw.autocommit:
                    raw.autocommit = True
                # Validate on checkout. TLS failures such as "bad record mac"
                # cause this socket to be discarded rather than returned to users.
                with raw.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
                return PostgresConnection(raw, pool)
            except Exception as exc:
                last_error = exc
                if raw is not None:
                    pool.putconn(raw, close=True)
                app.logger.warning(
                    "Discarded an unhealthy PostgreSQL connection (attempt %s/2): %s",
                    attempt + 1, exc)
        raise psycopg2.OperationalError(
            "Could not obtain a healthy PostgreSQL connection after 2 attempts") from last_error
    con = sqlite3.connect(DB_PATH, timeout=20, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=20000")
    return con


def init_db():
    if os.environ.get("DATABASE_URL", "").strip():
        con = db()
        try:
            con.execute("""CREATE TABLE IF NOT EXISTS users(
                id BIGSERIAL PRIMARY KEY, username TEXT NOT NULL, pw_hash TEXT NOT NULL,
                sol DOUBLE PRECISION NOT NULL, created_at BIGINT NOT NULL,
                auto_claim INTEGER NOT NULL DEFAULT 1, start_sol DOUBLE PRECISION NOT NULL DEFAULT 1.0,
                last_reset BIGINT NOT NULL DEFAULT 0, last_seen BIGINT NOT NULL DEFAULT 0)""")
            con.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower ON users(LOWER(username))")
            con.execute("""CREATE TABLE IF NOT EXISTS positions(
                user_id BIGINT NOT NULL, ca TEXT NOT NULL, symbol TEXT, name TEXT, image TEXT,
                tokens DOUBLE PRECISION NOT NULL, cost_sol DOUBLE PRECISION NOT NULL,
                cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0, sl_pct DOUBLE PRECISION, tp_pct DOUBLE PRECISION,
                PRIMARY KEY(user_id, ca))""")
            con.execute("""CREATE TABLE IF NOT EXISTS trades(
                id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, ca TEXT NOT NULL, symbol TEXT, image TEXT,
                side TEXT NOT NULL, tokens DOUBLE PRECISION NOT NULL, price_usd DOUBLE PRECISION NOT NULL,
                sol DOUBLE PRECISION NOT NULL, sol_price DOUBLE PRECISION NOT NULL,
                pnl_sol DOUBLE PRECISION, pnl_pct DOUBLE PRECISION, ts BIGINT NOT NULL,
                mcap DOUBLE PRECISION, entry_mcap DOUBLE PRECISION,
                fee_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
                fee_sol DOUBLE PRECISION NOT NULL DEFAULT 0)""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user ON trades(user_id, ts)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user_ca_id ON trades(user_id, ca, id)")
            # Tip notes are stored on both ledger entries so sender and receiver
            # can see the same message in their own portfolio history.
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS note TEXT NOT NULL DEFAULT ''")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS fee_usd DOUBLE PRECISION NOT NULL DEFAULT 0")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS fee_sol DOUBLE PRECISION NOT NULL DEFAULT 0")
            con.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            con.execute("""CREATE TABLE IF NOT EXISTS tip_notifications(
                id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, sender_username TEXT NOT NULL,
                amount_sol DOUBLE PRECISION NOT NULL, created_at BIGINT NOT NULL,
                source_trade_id BIGINT NOT NULL UNIQUE, seen_at BIGINT,
                note TEXT NOT NULL DEFAULT '', sol_price DOUBLE PRECISION NOT NULL DEFAULT 0)""")
            con.execute("ALTER TABLE tip_notifications ADD COLUMN IF NOT EXISTS note TEXT NOT NULL DEFAULT ''")
            con.execute("ALTER TABLE tip_notifications ADD COLUMN IF NOT EXISTS sol_price DOUBLE PRECISION NOT NULL DEFAULT 0")
            con.execute("CREATE INDEX IF NOT EXISTS idx_tip_notifications_pending ON tip_notifications(user_id, seen_at, id)")
            # Backfill legacy incoming tips once. The marker and copy are atomic,
            # so normal startups do not repeatedly scan the complete trade ledger.
            con.execute("BEGIN")
            try:
                backfill = con.execute("INSERT INTO meta(key,value) VALUES('tip_notification_backfill_v1','1') ON CONFLICT(key) DO NOTHING")
                if getattr(backfill, "rowcount", 0) > 0:
                    con.execute("""INSERT INTO tip_notifications(user_id,sender_username,amount_sol,created_at,source_trade_id,note,sol_price)
                        SELECT t.user_id,
                               CASE WHEN LEFT(COALESCE(t.symbol,''),1)='@' THEN SUBSTRING(t.symbol FROM 2) ELSE COALESCE(t.symbol,'trader') END,
                               t.sol,t.ts,t.id,COALESCE(t.note,''),COALESCE(t.sol_price,0)
                        FROM trades t
                        WHERE t.side='tip_received'
                          AND NOT EXISTS (SELECT 1 FROM tip_notifications n WHERE n.source_trade_id=t.id)""")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            con.execute("""CREATE TABLE IF NOT EXISTS rewards(
                id BIGSERIAL PRIMARY KEY, day TEXT NOT NULL, user_id BIGINT NOT NULL, place INTEGER NOT NULL,
                sol DOUBLE PRECISION NOT NULL, profit_sol DOUBLE PRECISION NOT NULL,
                claimed INTEGER NOT NULL DEFAULT 1, seen INTEGER NOT NULL DEFAULT 1)""")
            con.execute("CREATE TABLE IF NOT EXISTS reward_settlements(day TEXT PRIMARY KEY, settled_at BIGINT NOT NULL, winner_count INTEGER NOT NULL DEFAULT 0)")
            con.execute("CREATE TABLE IF NOT EXISTS token_ath(ca TEXT PRIMARY KEY, price DOUBLE PRECISION NOT NULL, ts BIGINT NOT NULL)")
            # New verified-history cache: old token_ath values came from a single incomplete candle page.
            con.execute("CREATE TABLE IF NOT EXISTS token_ath_v2(ca TEXT PRIMARY KEY, price DOUBLE PRECISION NOT NULL, ts BIGINT NOT NULL, pair_address TEXT)")
            con.execute("""CREATE TABLE IF NOT EXISTS token_pool_ath(
                ca TEXT NOT NULL, pair_address TEXT NOT NULL,
                observed_high DOUBLE PRECISION, first_observed_at BIGINT, observed_updated_at BIGINT,
                history_high DOUBLE PRECISION, history_oldest_ts BIGINT,
                history_rows INTEGER NOT NULL DEFAULT 0, history_complete SMALLINT NOT NULL DEFAULT 0,
                history_checked_at BIGINT, history_success_at BIGINT, history_error TEXT,
                PRIMARY KEY(ca,pair_address))""")
            con.execute("""CREATE TABLE IF NOT EXISTS market_marks(
                ca TEXT NOT NULL, pair_address TEXT NOT NULL, price_usd DOUBLE PRECISION,
                market_cap DOUBLE PRECISION, market_cap_type TEXT NOT NULL DEFAULT 'Unavailable',
                liquidity_usd DOUBLE PRECISION, volume_24h DOUBLE PRECISION,
                source TEXT NOT NULL, market_source TEXT, source_updated_at DOUBLE PRECISION,
                received_at DOUBLE PRECISION NOT NULL, block TEXT, status TEXT NOT NULL,
                PRIMARY KEY(ca,pair_address))""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_market_marks_received ON market_marks(received_at)")
            con.execute("CREATE TABLE IF NOT EXISTS token_pool_index(ca TEXT PRIMARY KEY,pools_json TEXT NOT NULL,selected_pool TEXT,updated_at DOUBLE PRECISION NOT NULL)")
            con.execute("CREATE TABLE IF NOT EXISTS account_resets(id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, ts BIGINT NOT NULL)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_account_resets_user_ts ON account_resets(user_id, ts)")
            con.execute("ALTER TABLE positions ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS mcap DOUBLE PRECISION")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_mcap DOUBLE PRECISION")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS auto_claim INTEGER NOT NULL DEFAULT 1")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS start_sol DOUBLE PRECISION NOT NULL DEFAULT 1.0")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_reset BIGINT NOT NULL DEFAULT 0")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen BIGINT NOT NULL DEFAULT 0")
            con.execute("ALTER TABLE rewards ADD COLUMN IF NOT EXISTS claimed INTEGER NOT NULL DEFAULT 1")
            con.execute("ALTER TABLE rewards ADD COLUMN IF NOT EXISTS seen INTEGER NOT NULL DEFAULT 1")
            con.execute("ALTER TABLE positions ADD COLUMN IF NOT EXISTS sl_pct DOUBLE PRECISION")
            con.execute("ALTER TABLE positions ADD COLUMN IF NOT EXISTS tp_pct DOUBLE PRECISION")
            con.execute("ALTER TABLE positions ADD COLUMN IF NOT EXISTS pair_address TEXT")
            con.execute("ALTER TABLE positions ADD COLUMN IF NOT EXISTS tokens_exact TEXT")
            con.execute("ALTER TABLE positions ADD COLUMN IF NOT EXISTS cost_sol_exact TEXT")
            con.execute("ALTER TABLE positions ADD COLUMN IF NOT EXISTS cost_usd_exact TEXT")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS pair_address TEXT")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS idempotency_key TEXT")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS tokens_exact TEXT")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS sol_exact TEXT")
            con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_trades_idempotency ON trades(user_id,idempotency_key) WHERE idempotency_key IS NOT NULL")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS exit_reason TEXT")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_price_usd DOUBLE PRECISION")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name TEXT")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS sound_prefs TEXT")
            # Older PostgreSQL schemas created trades.pnl while every query uses pnl_sol.
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS pnl_sol DOUBLE PRECISION")
            _trade_cols = {r["column_name"] for r in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema=current_schema() AND table_name='trades'").fetchall()}
            if "pnl" in _trade_cols:
                con.execute("UPDATE trades SET pnl_sol=pnl WHERE pnl_sol IS NULL AND pnl IS NOT NULL")
            con.execute("""CREATE TABLE IF NOT EXISTS cleanup_batches(
                id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, idempotency_key TEXT NOT NULL,
                token_count INTEGER NOT NULL, fee_usd DOUBLE PRECISION NOT NULL, fee_sol DOUBLE PRECISION NOT NULL,
                fee_sol_exact TEXT, sol_usd DOUBLE PRECISION NOT NULL, created_at BIGINT NOT NULL,
                UNIQUE(user_id, idempotency_key))""")
            con.execute("""CREATE TABLE IF NOT EXISTS cleanup_items(
                id BIGSERIAL PRIMARY KEY, batch_id BIGINT NOT NULL, user_id BIGINT NOT NULL, ca TEXT NOT NULL,
                symbol TEXT, name TEXT, tokens_exact TEXT, cost_sol DOUBLE PRECISION, cost_usd DOUBLE PRECISION,
                reason TEXT, liquidity_usd DOUBLE PRECISION)""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_cleanup_batches_user ON cleanup_batches(user_id, id DESC)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_cleanup_items_batch ON cleanup_items(batch_id)")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS bio TEXT")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar TEXT")
            con.execute("""CREATE TABLE IF NOT EXISTS traction_snapshots(
                ca TEXT PRIMARY KEY, symbol TEXT, name TEXT, image TEXT,
                vol5 DOUBLE PRECISION NOT NULL DEFAULT 0, buys5 BIGINT NOT NULL DEFAULT 0,
                sells5 BIGINT NOT NULL DEFAULT 0, mcap DOUBLE PRECISION, ts BIGINT NOT NULL,
                alerted_at BIGINT NOT NULL DEFAULT 0)""")
            con.execute("""CREATE TABLE IF NOT EXISTS traction_alerts(
                id BIGSERIAL PRIMARY KEY, ca TEXT NOT NULL, symbol TEXT, image TEXT,
                score INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL, ts BIGINT NOT NULL)""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_traction_alerts_ts ON traction_alerts(ts)")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS active_seconds BIGINT NOT NULL DEFAULT 0")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS streak_days INTEGER NOT NULL DEFAULT 0")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active_day TEXT")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active_ping BIGINT NOT NULL DEFAULT 0")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS profile_theme TEXT NOT NULL DEFAULT 'theme_slate'")
            con.execute("CREATE TABLE IF NOT EXISTS achievement_unlocks(user_id BIGINT NOT NULL, achievement TEXT NOT NULL, unlocked_at BIGINT NOT NULL, notified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,achievement))")
            con.execute("ALTER TABLE achievement_unlocks ADD COLUMN IF NOT EXISTS notified INTEGER NOT NULL DEFAULT 1")
            con.execute("BEGIN")
            try:
                popup_replay = con.execute("INSERT INTO meta(key,value) VALUES('achievement_popup_retry_all_v2','1') ON CONFLICT(key) DO NOTHING")
                if getattr(popup_replay, "rowcount", 0) > 0:
                    con.execute("UPDATE achievement_unlocks SET notified=0")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            con.execute("CREATE TABLE IF NOT EXISTS community_tasks(user_id BIGINT NOT NULL, task TEXT NOT NULL, completed_at BIGINT NOT NULL, PRIMARY KEY(user_id,task))")
            con.execute("CREATE INDEX IF NOT EXISTS idx_achievement_user ON achievement_unlocks(user_id)")
            con.execute("CREATE TABLE IF NOT EXISTS profile_theme_unlocks(user_id BIGINT NOT NULL, theme TEXT NOT NULL, granted_at BIGINT NOT NULL, PRIMARY KEY(user_id,theme))")
            theme_grant_migration = con.execute("INSERT INTO meta(key,value) VALUES('kryptoing_profile_themes_v1','1') ON CONFLICT(key) DO NOTHING")
            # Idempotent grant: also adds newly introduced cosmetics to existing owner accounts.
            for theme in PROFILE_THEME_IDS:
                con.execute("INSERT INTO profile_theme_unlocks(user_id,theme,granted_at) "
                            "SELECT id,?,? FROM users WHERE LOWER(username)=LOWER(?) "
                            "ON CONFLICT(user_id,theme) DO NOTHING",
                            (theme, int(time.time()), "kryptoing"))
            con.execute("INSERT INTO profile_theme_unlocks(user_id,theme,granted_at) "
                        "SELECT id,'theme_atlas',? FROM users WHERE LOWER(username)=LOWER('atlasmarketlabs') "
                        "ON CONFLICT(user_id,theme) DO NOTHING", (int(time.time()),))
            # Index the hot leaderboard, profile history, reward-claim and type-ahead paths.
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_side_ts_user ON trades(side,ts,user_id)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user_side_ts ON trades(user_id,side,ts DESC)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user_id_desc ON trades(user_id,id DESC)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_rewards_user_claimed_day ON rewards(user_id,claimed,day)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_rewards_day_place ON rewards(day,place)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_users_display_name_lower ON users(LOWER(display_name))")
            con.execute("CREATE INDEX IF NOT EXISTS idx_users_username_lower_pattern ON users(LOWER(username) text_pattern_ops)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_users_display_name_lower_pattern ON users(LOWER(display_name) text_pattern_ops)")
            con.execute("CREATE TABLE IF NOT EXISTS token_interests(user_id BIGINT NOT NULL, ca TEXT NOT NULL, created_at BIGINT NOT NULL, PRIMARY KEY(user_id,ca))")
            con.execute("CREATE INDEX IF NOT EXISTS idx_token_interests_ca ON token_interests(ca,created_at DESC)")
            con.execute("UPDATE users SET sol_exact=CAST(sol AS TEXT) WHERE sol_exact IS NULL")
            con.execute("UPDATE positions SET tokens_exact=CAST(tokens AS TEXT) WHERE tokens_exact IS NULL")
            con.execute("UPDATE positions SET cost_sol_exact=CAST(cost_sol AS TEXT) WHERE cost_sol_exact IS NULL")
            con.execute("UPDATE positions SET cost_usd_exact=CAST(cost_usd AS TEXT) WHERE cost_usd_exact IS NULL")
            con.execute("UPDATE trades SET tokens_exact=CAST(tokens AS TEXT) WHERE tokens_exact IS NULL")
            display_migration = con.execute("INSERT INTO meta(key,value) VALUES('reward_celebration_display_ack_v1','1') ON CONFLICT(key) DO NOTHING")
            if getattr(display_migration, "rowcount", 0) > 0:
                yesterday = time.strftime("%Y-%m-%d", time.gmtime(int(time.time() // 86400 * 86400) - 86400))
                con.execute("UPDATE rewards SET seen=0 WHERE day=?", (yesterday,))
        finally:
            con.close()
        return

    con = db()
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        pw_hash TEXT NOT NULL,
        sol REAL NOT NULL,
        created_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS positions(
        user_id INTEGER NOT NULL, ca TEXT NOT NULL,
        symbol TEXT, name TEXT, image TEXT,
        tokens REAL NOT NULL, cost_sol REAL NOT NULL, sl_pct REAL, tp_pct REAL,
        PRIMARY KEY(user_id, ca));
    CREATE TABLE IF NOT EXISTS trades(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL, ca TEXT NOT NULL, symbol TEXT, image TEXT,
        side TEXT NOT NULL, tokens REAL NOT NULL, price_usd REAL NOT NULL,
        sol REAL NOT NULL, sol_price REAL NOT NULL,
        pnl_sol REAL, pnl_pct REAL, ts INTEGER NOT NULL, exit_reason TEXT, entry_price_usd REAL,
        note TEXT NOT NULL DEFAULT '', fee_usd REAL NOT NULL DEFAULT 0,
        fee_sol REAL NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS idx_trades_user ON trades(user_id, ts);
    CREATE INDEX IF NOT EXISTS idx_trades_user_ca_id ON trades(user_id, ca, id);
    CREATE TABLE IF NOT EXISTS tip_notifications(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, sender_username TEXT NOT NULL,
        amount_sol REAL NOT NULL, created_at INTEGER NOT NULL,
        source_trade_id INTEGER NOT NULL UNIQUE, seen_at INTEGER,
        note TEXT NOT NULL DEFAULT '', sol_price REAL NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS idx_tip_notifications_pending ON tip_notifications(user_id, seen_at, id);
    CREATE TABLE IF NOT EXISTS cleanup_batches(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, idempotency_key TEXT NOT NULL,
        token_count INTEGER NOT NULL, fee_usd REAL NOT NULL, fee_sol REAL NOT NULL,
        fee_sol_exact TEXT, sol_usd REAL NOT NULL, created_at INTEGER NOT NULL,
        UNIQUE(user_id, idempotency_key));
    CREATE TABLE IF NOT EXISTS cleanup_items(
        id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL, user_id INTEGER NOT NULL, ca TEXT NOT NULL,
        symbol TEXT, name TEXT, tokens_exact TEXT, cost_sol REAL, cost_usd REAL,
        reason TEXT, liquidity_usd REAL);
    CREATE INDEX IF NOT EXISTS idx_cleanup_batches_user ON cleanup_batches(user_id, id DESC);
    CREATE INDEX IF NOT EXISTS idx_cleanup_items_batch ON cleanup_items(batch_id);
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS rewards(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        day TEXT NOT NULL, user_id INTEGER NOT NULL, place INTEGER NOT NULL,
        sol REAL NOT NULL, profit_sol REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS reward_settlements(
        day TEXT PRIMARY KEY, settled_at INTEGER NOT NULL, winner_count INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS token_ath(ca TEXT PRIMARY KEY, price REAL NOT NULL, ts INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS token_ath_v2(ca TEXT PRIMARY KEY, price REAL NOT NULL, ts INTEGER NOT NULL, pair_address TEXT);
    CREATE TABLE IF NOT EXISTS token_pool_ath(
        ca TEXT NOT NULL, pair_address TEXT NOT NULL,
        observed_high REAL, first_observed_at INTEGER, observed_updated_at INTEGER,
        history_high REAL, history_oldest_ts INTEGER,
        history_rows INTEGER NOT NULL DEFAULT 0, history_complete INTEGER NOT NULL DEFAULT 0,
        history_checked_at INTEGER, history_success_at INTEGER, history_error TEXT,
        PRIMARY KEY(ca,pair_address));
    CREATE TABLE IF NOT EXISTS account_resets(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, ts INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_account_resets_user_ts ON account_resets(user_id, ts);
    CREATE TABLE IF NOT EXISTS traction_snapshots(
        ca TEXT PRIMARY KEY, symbol TEXT, name TEXT, image TEXT,
        vol5 REAL NOT NULL DEFAULT 0, buys5 INTEGER NOT NULL DEFAULT 0,
        sells5 INTEGER NOT NULL DEFAULT 0, mcap REAL, ts INTEGER NOT NULL,
        alerted_at INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS traction_alerts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ca TEXT NOT NULL, symbol TEXT, image TEXT,
        score INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL, ts INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_traction_alerts_ts ON traction_alerts(ts);
    CREATE TABLE IF NOT EXISTS market_marks(
        ca TEXT NOT NULL, pair_address TEXT NOT NULL, price_usd REAL,
        market_cap REAL, market_cap_type TEXT NOT NULL DEFAULT 'Unavailable',
        liquidity_usd REAL, volume_24h REAL, source TEXT NOT NULL,
        market_source TEXT, source_updated_at REAL, received_at REAL NOT NULL,
        block TEXT, status TEXT NOT NULL, PRIMARY KEY(ca,pair_address));
    CREATE INDEX IF NOT EXISTS idx_market_marks_received ON market_marks(received_at);
    CREATE TABLE IF NOT EXISTS token_pool_index(
        ca TEXT PRIMARY KEY, pools_json TEXT NOT NULL, selected_pool TEXT, updated_at REAL NOT NULL);
    """)
    # add new columns to databases created by older stages
    for table, col, decl in (("positions", "cost_usd", "REAL NOT NULL DEFAULT 0"),
                             ("trades", "mcap", "REAL"),
                             ("trades", "entry_mcap", "REAL"),
                             ("users", "auto_claim", "INTEGER NOT NULL DEFAULT 1"),
                             ("users", "start_sol", "REAL NOT NULL DEFAULT 1.0"),
                             ("users", "last_reset", "INTEGER NOT NULL DEFAULT 0"),
                             ("users", "last_seen", "INTEGER NOT NULL DEFAULT 0"),
                             ("rewards", "claimed", "INTEGER NOT NULL DEFAULT 1"),
                             ("rewards", "seen", "INTEGER NOT NULL DEFAULT 1"),
                             ("positions", "sl_pct", "REAL"),
                             ("positions", "tp_pct", "REAL"),
                             ("positions", "pair_address", "TEXT"),
                             ("positions", "tokens_exact", "TEXT"),
                             ("positions", "cost_sol_exact", "TEXT"),
                             ("positions", "cost_usd_exact", "TEXT"),
                             ("trades", "exit_reason", "TEXT"),
                             ("trades", "entry_price_usd", "REAL"),
                             ("trades", "pair_address", "TEXT"),
                             ("trades", "idempotency_key", "TEXT"),
                             ("trades", "tokens_exact", "TEXT"),
                             ("trades", "note", "TEXT NOT NULL DEFAULT ''"),
                             ("trades", "fee_usd", "REAL NOT NULL DEFAULT 0"),
                             ("trades", "fee_sol", "REAL NOT NULL DEFAULT 0"),
                             ("tip_notifications", "note", "TEXT NOT NULL DEFAULT ''"),
                             ("tip_notifications", "sol_price", "REAL NOT NULL DEFAULT 0"),
                             ("users", "display_name", "TEXT"),
                             ("users", "bio", "TEXT"),
                             ("users", "avatar", "TEXT"),
                             ("users", "sound_prefs", "TEXT"),
                             ("users", "active_seconds", "INTEGER NOT NULL DEFAULT 0"),
                             ("users", "streak_days", "INTEGER NOT NULL DEFAULT 0"),
                             ("users", "last_active_day", "TEXT"),
                             ("users", "last_active_ping", "INTEGER NOT NULL DEFAULT 0"),
                             ("users", "profile_theme", "TEXT NOT NULL DEFAULT 'theme_slate'")):
        have = [r["name"] for r in con.execute("PRAGMA table_info(%s)" % table)]
        if col not in have:
            con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, decl))
    if "sol_exact" not in [r["name"] for r in con.execute("PRAGMA table_info(users)")]:
        con.execute("ALTER TABLE users ADD COLUMN sol_exact TEXT")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_trades_idempotency ON trades(user_id,idempotency_key) WHERE idempotency_key IS NOT NULL")
    con.execute("UPDATE users SET sol_exact=CAST(sol AS TEXT) WHERE sol_exact IS NULL")
    con.execute("UPDATE positions SET tokens_exact=CAST(tokens AS TEXT) WHERE tokens_exact IS NULL")
    con.execute("UPDATE positions SET cost_sol_exact=CAST(cost_sol AS TEXT) WHERE cost_sol_exact IS NULL")
    con.execute("UPDATE positions SET cost_usd_exact=CAST(cost_usd AS TEXT) WHERE cost_usd_exact IS NULL")
    con.execute("UPDATE trades SET tokens_exact=CAST(tokens AS TEXT) WHERE tokens_exact IS NULL")
    # Index the hot leaderboard, profile history, reward-claim and type-ahead paths.
    con.execute("CREATE INDEX IF NOT EXISTS idx_trades_side_ts_user ON trades(side,ts,user_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user_side_ts ON trades(user_id,side,ts DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user_id_desc ON trades(user_id,id DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_rewards_user_claimed_day ON rewards(user_id,claimed,day)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_rewards_day_place ON rewards(day,place)")
    # Backfill legacy incoming tips once, atomically with the migration marker.
    con.execute("BEGIN")
    try:
        backfill = con.execute("INSERT INTO meta(key,value) VALUES('tip_notification_backfill_v1','1') ON CONFLICT(key) DO NOTHING")
        if backfill.rowcount > 0:
            con.execute("""INSERT INTO tip_notifications(user_id,sender_username,amount_sol,created_at,source_trade_id,note,sol_price)
                SELECT t.user_id,
                       CASE WHEN SUBSTR(COALESCE(t.symbol,''),1,1)='@' THEN SUBSTR(t.symbol,2) ELSE COALESCE(t.symbol,'trader') END,
                       t.sol,t.ts,t.id,COALESCE(t.note,''),COALESCE(t.sol_price,0)
                FROM trades t
                WHERE t.side='tip_received'
                  AND NOT EXISTS (SELECT 1 FROM tip_notifications n WHERE n.source_trade_id=t.id)""")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    con.execute("CREATE INDEX IF NOT EXISTS idx_users_display_name_lower ON users(LOWER(display_name))")
    con.execute("CREATE TABLE IF NOT EXISTS achievement_unlocks(user_id INTEGER NOT NULL, achievement TEXT NOT NULL, unlocked_at INTEGER NOT NULL, notified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,achievement))")
    unlock_columns = [r["name"] for r in con.execute("PRAGMA table_info(achievement_unlocks)")]
    if "notified" not in unlock_columns:
        con.execute("ALTER TABLE achievement_unlocks ADD COLUMN notified INTEGER NOT NULL DEFAULT 1")
    con.execute("BEGIN")
    try:
        popup_replay = con.execute("INSERT INTO meta(key,value) VALUES('achievement_popup_retry_all_v2','1') ON CONFLICT(key) DO NOTHING")
        if popup_replay.rowcount > 0:
            con.execute("UPDATE achievement_unlocks SET notified=0")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    con.execute("CREATE TABLE IF NOT EXISTS community_tasks(user_id INTEGER NOT NULL, task TEXT NOT NULL, completed_at INTEGER NOT NULL, PRIMARY KEY(user_id,task))")
    con.execute("CREATE INDEX IF NOT EXISTS idx_achievement_user ON achievement_unlocks(user_id)")
    con.execute("CREATE TABLE IF NOT EXISTS profile_theme_unlocks(user_id INTEGER NOT NULL, theme TEXT NOT NULL, granted_at INTEGER NOT NULL, PRIMARY KEY(user_id,theme))")
    con.execute("CREATE TABLE IF NOT EXISTS token_interests(user_id INTEGER NOT NULL, ca TEXT NOT NULL, created_at INTEGER NOT NULL, PRIMARY KEY(user_id,ca))")
    con.execute("CREATE INDEX IF NOT EXISTS idx_token_interests_ca ON token_interests(ca,created_at DESC)")
    theme_grant_migration = con.execute("INSERT INTO meta(key,value) VALUES('kryptoing_profile_themes_v1','1') ON CONFLICT(key) DO NOTHING")
    # Idempotent grant: also adds newly introduced cosmetics to existing owner accounts.
    for theme in PROFILE_THEME_IDS:
        con.execute("INSERT INTO profile_theme_unlocks(user_id,theme,granted_at) "
                    "SELECT id,?,? FROM users WHERE LOWER(username)=LOWER(?) "
                    "ON CONFLICT(user_id,theme) DO NOTHING",
                    (theme, int(time.time()), "kryptoing"))
    con.execute("INSERT INTO profile_theme_unlocks(user_id,theme,granted_at) "
                "SELECT id,'theme_atlas',? FROM users WHERE LOWER(username)=LOWER('atlasmarketlabs') "
                "ON CONFLICT(user_id,theme) DO NOTHING", (int(time.time()),))
    display_migration = con.execute("INSERT INTO meta(key,value) VALUES('reward_celebration_display_ack_v1','1') ON CONFLICT(key) DO NOTHING")
    if getattr(display_migration, "rowcount", 0) > 0:
        yesterday = time.strftime("%Y-%m-%d", time.gmtime(int(time.time() // 86400 * 86400) - 86400))
        con.execute("UPDATE rewards SET seen=0 WHERE day=?", (yesterday,))
    # old positions: estimate what they cost in USD from the buy trades
    for r in con.execute("SELECT user_id, ca, tokens FROM positions WHERE cost_usd=0 AND tokens>0").fetchall():
        b = con.execute("SELECT SUM(tokens*price_usd) AS v, SUM(tokens) AS q FROM trades "
                        "WHERE user_id=? AND ca=? AND side='buy'", (r["user_id"], r["ca"])).fetchone()
        if b and b["q"]:
            con.execute("UPDATE positions SET cost_usd=? WHERE user_id=? AND ca=?",
                        (r["tokens"] * b["v"] / b["q"], r["user_id"], r["ca"]))
    con.close()


init_db()


@app.get("/health")
def health_check():
    """Render health check: verify the app and configured database respond."""
    con = None
    try:
        con = db()
        con.execute("SELECT 1").fetchone()
        return jsonify(status="ok", database="ok"), 200
    except Exception:
        app.logger.exception("Health check could not reach the configured database")
        return jsonify(status="unavailable", database="unavailable"), 503
    finally:
        if con is not None:
            con.close()


class TradeError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.msg = msg
        self.code = code


def cache_age(key):
    hit = _cache.get(key)
    return time.time() - hit[0] if hit else 1e9


def sol_price():
    """Cached SOL/USD reference; preserve the fallback source and freshness checks."""
    try:
        snapshot = sol_usd_reference()
        if not _sol_reference_is_usable(snapshot):
            return None
        return float(snapshot["price"])
    except Exception:
        return None


def get_prices(cas):
    """Fetch cached portfolio marks concurrently with a small bounded worker pool."""
    addresses = [ca for ca in list(dict.fromkeys(cas)) if CA_RE.match(str(ca))]
    if not addresses:
        return {}

    def fetch_one(ca):
        key = "paprika:mark:" + ca
        try:
            def fetch_mark():
                pools = _paprika_pools_for_token(ca)
                if not pools:
                    raise RuntimeError("No DexPaprika pool is indexed for this mint")
                best = max(pools, key=_pair_score)
                pair = str(best.get("id") or "")
                if not pair:
                    raise RuntimeError("No exact pool address is available")
                return _paprika_quote_from_pool(ca, pair, pool_rows=pools, require_fresh=False)

            with _portfolio_mark_locks_guard:
                mark_lock = _portfolio_mark_locks.setdefault(ca, threading.Lock())
            with mark_lock:
                mark = cached(key, 30, fetch_mark)
            if not isinstance(mark, dict) or not mark:
                return ca, None
            mark = dict(mark)
            age = max(0.0, time.time() - (_cache.get(key) or (0,))[0])
            source_ts = _number(mark.get("price_ts"))
            source_age = max(0.0, time.time() - source_ts) if source_ts else 10**9
            mark["quote_age_ms"] = int(age * 1000)
            mark["provider_price_age_ms"] = int(source_age * 1000)
            mark["quote_ts"] = time.time() - age
            mark["quote_stale"] = source_age > PAPRIKA_MAX_PRICE_AGE or not _number(mark.get("price"))
            return ca, mark
        except Exception as exc:
            app.logger.debug("Portfolio mark unavailable for %s: %s", ca, exc)
            _cache_delete(key)
            _cache_delete("paprika:pools:" + ca)
            return ca, None

    out = {}
    # Keep concurrency below the provider's published free-tier rate ceilings.
    with ThreadPoolExecutor(max_workers=min(4, len(addresses))) as pool:
        for ca, mark in pool.map(fetch_one, addresses):
            if mark is not None:
                out[ca] = mark
    return out


def _position_mark_is_valid(mark, sol_usd):
    """Only call a portfolio mark current when the pool observation and SOL reference are recent."""
    token_age = _number(mark.get("quote_age_ms")) if isinstance(mark, dict) else None
    return bool(
        mark and not mark.get("quote_stale") and token_age is not None and token_age <= 35000
        and _number(mark.get("price")) and _number(mark.get("price")) > 0
        and _number(mark.get("liq")) and _number(mark.get("liq")) > 0
        and _number(mark.get("provider_price_age_ms")) is not None
        and _number(mark.get("provider_price_age_ms")) <= PAPRIKA_MAX_PRICE_AGE * 1000
        and sol_usd and sol_usd > 0 and cache_age("sol") <= 10
    )


def stored_market_mark(ca, pair_address=None):
    """Read a persisted selected-pool mark and derive freshness from receive time."""
    con = db()
    try:
        if pair_address:
            row = con.execute("SELECT * FROM market_marks WHERE ca=? AND pair_address=?",
                              (ca, pair_address)).fetchone()
        else:
            row = con.execute("SELECT * FROM market_marks WHERE ca=? ORDER BY received_at DESC LIMIT 1",
                              (ca,)).fetchone()
    finally:
        con.close()
    if not row:
        return None
    age = max(0.0, time.time() - float(row["received_at"] or 0))
    source_age = max(0.0, time.time() - float(row["source_updated_at"])) if row["source_updated_at"] else age
    status = row["status"]
    if age > 90 or source_age > 90:
        status = "stale"
    elif status == "live" and age > 30:
        status = "delayed"
    elif status == "fallback" and age > DEXSCREENER_MARKET_TTL:
        status = "stale"
    return {
        "ca": ca, "pair": row["pair_address"], "price": row["price_usd"],
        "mcap": row["market_cap"], "mcap_type": row["market_cap_type"],
        "liq": row["liquidity_usd"], "vol": {"h24": row["volume_24h"]},
        "source": row["source"], "market_source": row["market_source"],
        "source_updated_at": row["source_updated_at"], "received_at": row["received_at"],
        "quote_age_ms": int(age * 1000), "provider_price_age_ms": int(source_age * 1000),
        "quote_stale": status in ("stale", "unavailable"), "status": status,
    }


def snapshot(con, uid):
    """Value only positions with a current positive price and reported liquidity."""
    user = con.execute("SELECT sol, start_sol FROM users WHERE id=?", (uid,)).fetchone()
    rows = con.execute("SELECT * FROM positions WHERE user_id=? AND tokens>0", (uid,)).fetchall()
    sp = sol_price()
    prices = get_prices([r["ca"] for r in rows]) if rows and sp else {}
    positions, total, unpriced = [], float(user["sol"] or 0), 0
    for r in rows:
        mark = prices.get(r["ca"])
        valid = _position_mark_is_valid(mark, sp)
        price = mark.get("price") if valid else None
        value = (r["tokens"] * price / sp) if valid else None
        pnl = value - r["cost_sol"] if valid else None
        if valid:
            total += value
        else:
            unpriced += 1
        positions.append({
            "ca": r["ca"], "symbol": r["symbol"], "name": r["name"], "image": r["image"],
            "tokens": r["tokens"], "cost_sol": r["cost_sol"], "cost_usd": r["cost_usd"], "price": price,
            "sl_pct": r["sl_pct"], "tp_pct": r["tp_pct"],
            "value_sol": value, "pnl_sol": pnl,
            "pnl_pct": (pnl / r["cost_sol"] * 100) if valid and r["cost_sol"] > 0 else None,
            "valuation_status": "live" if valid else "unavailable",
        })
    positions.sort(key=lambda p: p["value_sol"] if p["value_sol"] is not None else -1, reverse=True)
    return {"sol": user["sol"], "total_sol": total, "positions": positions,
            "unpriced_positions": unpriced, "valuation_complete": unpriced == 0,
            "start_sol": user["start_sol"]}


def public_profile_snapshot(con, uid):
    """Return each position against its persisted exact-pool mark when available."""
    user = con.execute("SELECT sol,sol_exact,start_sol FROM users WHERE id=?", (uid,)).fetchone()
    if not user:
        return {"sol": 0, "total_sol": 0, "positions": [], "start_sol": 0,
                "valuation_pending": False, "unpriced_positions": 0, "valuation_complete": True}
    rows = con.execute("SELECT * FROM positions WHERE user_id=? AND tokens>0", (uid,)).fetchall()
    cash = decimal_from_row(user, "sol_exact", "sol")
    if not rows:
        return {"sol": float(cash), "total_sol": float(cash), "positions": [],
                "start_sol": user["start_sol"], "valuation_pending": False,
                "unpriced_positions": 0, "valuation_complete": True}

    cas_without_pair = sorted({r["ca"] for r in rows if not r["pair_address"]})
    key = "profile-prices:" + ",".join(cas_without_pair)

    def fetch_fallback_marks():
        sp = sol_price()
        return {"sol_price": sp, "prices": get_prices(cas_without_pair) if cas_without_pair and sp else {},
                "fetched_at": time.time()}

    if cas_without_pair:
        fallback, pending, has_cache, mark_ts = cached_background(
            key, 6, fetch_fallback_marks,
            default={"sol_price": _sp_cached(), "prices": {}, "fetched_at": 0})
    else:
        fallback, pending, has_cache, mark_ts = ({"sol_price": _sp_cached(), "prices": {}}, False, True, time.time())
    fallback = fallback or {}
    sp = fallback.get("sol_price") or _sp_cached()
    mark_age = max(0.0, time.time() - float(mark_ts or fallback.get("fetched_at") or 0))
    positions, total, unpriced = [], cash, 0
    ref_prices = None
    for row in rows:
        token = stored_market_mark(row["ca"], row["pair_address"])
        if not token and not row["pair_address"]:
            token = (fallback.get("prices") or {}).get(row["ca"])
            if token:
                token = dict(token)
                token.setdefault("status", "fallback")
        elif token:
            token = dict(token)
        fresh = bool(token and _position_mark_is_valid(token, sp)
                     and (row["pair_address"] or mark_age <= 10))
        price = _number(token.get("price")) if token else None
        reference = False
        if not fresh and sp:
            # No fresh pool mark: use Jupiter's reference price, clearly labelled, rather than no value.
            if ref_prices is None:
                ref_prices = _reference_prices([r["ca"] for r in rows])
            ref_row = ref_prices.get(row["ca"])
            if ref_row and _number(ref_row.get("price")):
                price, fresh, reference = float(ref_row["price"]), True, True
        tokens = decimal_from_row(row, "tokens_exact", "tokens")
        cost_sol = decimal_from_row(row, "cost_sol_exact", "cost_sol")
        cost_usd = decimal_from_row(row, "cost_usd_exact", "cost_usd")
        value_usd = (tokens * decimal_value(price, positive=True)) if price and price > 0 else None
        value_sol = (value_usd / decimal_value(sp, positive=True)) if fresh and value_usd is not None and sp else None
        pnl_usd = value_usd - cost_usd if value_usd is not None else None
        pnl_sol = value_sol - cost_sol if value_sol is not None else None
        if value_sol is not None:
            total += value_sol
        else:
            unpriced += 1
        entry_price = cost_usd / tokens if tokens > 0 else None
        mcap = _number(token.get("mcap")) if token else None
        entry_mcap = None
        if (mcap and price and price > 0 and entry_price is not None
                and token.get("mcap_type") == "MC"):
            entry_mcap = entry_price * (decimal_value(mcap) / decimal_value(price))
        age_ms = _number(token.get("quote_age_ms")) if token else None
        positions.append({
            "ca": row["ca"], "symbol": row["symbol"], "name": row["name"], "image": row["image"],
            "tokens": float(tokens), "tokens_exact": format(tokens, "f"),
            "cost_sol": float(cost_sol), "cost_usd": float(cost_usd),
            "entry_price_usd": float(entry_price) if entry_price is not None else None,
            "entry_market_cap": float(entry_mcap) if entry_mcap is not None else None,
            "price": price, "market_cap": mcap,
            "market_cap_type": token.get("mcap_type", "Unavailable") if token else "Unavailable",
            "market_cap_source": token.get("market_source") or token.get("mcap_source") if token else None,
            "liquidity_usd": _number(token.get("liq")) if token else None,
            "pool_address": token.get("pair") if token else row["pair_address"],
            "value_sol": float(value_sol) if value_sol is not None else None,
            "value_usd": float(value_usd) if value_usd is not None else None,
            "pnl_sol": float(pnl_sol) if pnl_sol is not None else None,
            "pnl_usd": float(pnl_usd) if pnl_usd is not None else None,
            "pnl_pct": float((pnl_usd / cost_usd) * Decimal(100)) if pnl_usd is not None and cost_usd > 0 else None,
            "sl_pct": row["sl_pct"], "tp_pct": row["tp_pct"],
            "source": "Jupiter Price V3" if reference else (token.get("source") or token.get("quote_source") if token else None),
            "source_updated_at": token.get("source_updated_at") or token.get("received_at") if token else None,
            "data_age_seconds": age_ms / 1000 if age_ms is not None else None,
            "status": "reference" if reference else (token.get("status") if token else "unavailable"),
            "valuation_status": "reference" if reference else (token.get("status") if fresh else (token.get("status") if token else "unavailable")),
        })
    positions.sort(key=lambda p: p["value_sol"] if p["value_sol"] is not None else -1, reverse=True)
    return {"sol": float(cash), "total_sol": float(total), "positions": positions,
            "start_sol": user["start_sol"], "valuation_pending": bool(pending and not has_cache),
            "unpriced_positions": unpriced, "valuation_complete": unpriced == 0}

def login_session(uid):
    session.clear()
    session["uid"] = uid
    session.permanent = True


@app.post("/api/signup")
def api_signup():
    d = request.get_json(silent=True) or {}
    name = str(d.get("username", "")).strip()
    pw = str(d.get("password", ""))
    if not USER_RE.match(name):
        return jsonify(error="Username: 3-16 letters, numbers or _"), 400
    if len(pw) < 6 or len(pw) > 128:
        return jsonify(error="Password must be at least 6 characters"), 400
    con = db()
    try:
        cur = con.execute(
            "INSERT INTO users(username, pw_hash, sol, created_at, sol_exact) VALUES(?,?,?,?,?) RETURNING id",
            (name, generate_password_hash(pw), START_SOL, int(time.time()), format(Decimal(str(START_SOL)), "f")))
        uid = cur.fetchone()["id"]
    except Exception as exc:
        is_duplicate = isinstance(exc, sqlite3.IntegrityError) or (psycopg2 is not None and isinstance(exc, psycopg2.IntegrityError))
        if is_duplicate:
            return jsonify(error="That username is taken"), 409
        raise
    finally:
        con.close()
    invalidate_public_cache()
    login_session(uid)
    session["signup_onboarding"] = True
    return jsonify(user=user_payload(uid))


@app.post("/api/login")
def api_login():
    d = request.get_json(silent=True) or {}
    name = str(d.get("username", "")).strip()
    pw = str(d.get("password", ""))
    con = db()
    try:
        u = con.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
    finally:
        con.close()
    if not u or not check_password_hash(u["pw_hash"], pw):
        return jsonify(error="Wrong username or password"), 401
    login_session(u["id"])
    return jsonify(user=user_payload(u["id"]))


@app.post("/api/logout")
def api_logout():
    session.clear()
    session.modified = True
    response = jsonify(ok=True, logged_out=True)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    response.delete_cookie(
        app.config.get("SESSION_COOKIE_NAME", "session"),
        path=app.config.get("SESSION_COOKIE_PATH", "/"),
        domain=app.config.get("SESSION_COOKIE_DOMAIN"),
        secure=app.config.get("SESSION_COOKIE_SECURE", False),
        httponly=app.config.get("SESSION_COOKIE_HTTPONLY", True),
        samesite=app.config.get("SESSION_COOKIE_SAMESITE"),
    )
    return response


def _reference_prices(cas):
    """Jupiter Price V3 reference prices for several mints in one request; {} on any failure."""
    try:
        return jupiter_price_v3(list(cas))
    except Exception as exc:
        app.logger.info("Jupiter reference prices unavailable: %s", str(exc)[:160])
        return {}


@app.get("/api/holding/<ca>")
def api_holding(ca):
    uid = session.get("uid")
    if not uid or not CA_RE.match(ca):
        return jsonify(tokens=0)
    con = db()
    try:
        r = con.execute("SELECT tokens, cost_sol, cost_usd, sl_pct, tp_pct FROM positions WHERE user_id=? AND ca=?",
                        (uid, ca)).fetchone()
    finally:
        con.close()
    if not r:
        return jsonify(tokens=0)
    ref = _reference_prices([ca]).get(ca)
    return jsonify(tokens=r["tokens"], cost_sol=r["cost_sol"], cost_usd=r["cost_usd"],
                   sl_pct=r["sl_pct"], tp_pct=r["tp_pct"],
                   ref_price_usd=(ref or {}).get("price"),
                   ref_source="Jupiter Price V3" if ref else None)


@app.post("/api/risk")
def api_risk_set():
    """Set percentage-based stop-loss/take-profit levels for one simulated position."""
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    d = request.get_json(silent=True) or {}
    ca = str(d.get("ca", ""))
    if not CA_RE.match(ca):
        return jsonify(error="Invalid contract address"), 400

    def parse_level(key, minimum, maximum):
        raw = d.get(key)
        if raw is None or raw == "":
            return None, None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None, "Enter a valid %s percentage" % key.replace("_pct", "").upper()
        if not math.isfinite(value) or value < minimum or value > maximum:
            return None, "%s must be between %.1f%% and %.0f%%" % (key.replace("_pct", "").upper(), minimum, maximum)
        return value, None

    sl_pct, err = parse_level("sl_pct", 0.5, SL_MAX_PCT)
    if err:
        return jsonify(error=err), 400
    tp_pct, err = parse_level("tp_pct", 0.5, 10000.0)
    if err:
        return jsonify(error=err), 400

    con = db()
    try:
        cur = con.execute("UPDATE positions SET sl_pct=?, tp_pct=? WHERE user_id=? AND ca=?",
                          (sl_pct, tp_pct, uid, ca))
        if getattr(cur, "rowcount", 0) == 0:
            return jsonify(error="Buy this token first to set risk levels"), 404
        row = con.execute("SELECT tokens, cost_usd, sl_pct, tp_pct FROM positions WHERE user_id=? AND ca=?",
                          (uid, ca)).fetchone()
    finally:
        con.close()
    entry = (row["cost_usd"] / row["tokens"]) if row and row["tokens"] > 0 else None
    return jsonify(ok=True, sl_pct=sl_pct, tp_pct=tp_pct,
                   sl_price=entry * (1 - sl_pct / 100) if entry and sl_pct is not None else None,
                   tp_price=entry * (1 + tp_pct / 100) if entry and tp_pct is not None else None)


_risk_check_last = {}
_risk_check_lock = threading.Lock()


def _auto_close_position(uid, ca, token, sp):
    """Close a paper position only after a fresh exact-pool quote is rechecked."""
    pair_hint = str((token or {}).get("pair") or "").strip()
    if not pair_hint:
        return None
    try:
        # Cached batch marks are used only to decide whether a threshold may have
        # been crossed. The actual simulated exit always re-requests that same pool.
        token = fresh_dexpaprika_quote(ca, pair_hint, require_fresh=True, force_pools=False)
        sp = fresh_sol_usd_price()
        if not sp or cache_age("sol") > 5:
            return None
    except Exception as exc:
        app.logger.info("Automatic paper exit paused for %s: latest quote unavailable (%s)", ca, exc)
        return None

    price = _number(token.get("price"))
    mcap = _number(token.get("mcap"))
    liquidity = _number(token.get("liq"))
    if not price or price <= 0 or not liquidity or liquidity <= 0:
        return None

    con = db()
    try:
        con.execute("BEGIN")
        user_sql = "SELECT * FROM users WHERE id=?"
        pos_sql = "SELECT * FROM positions WHERE user_id=? AND ca=?"
        if isinstance(con, PostgresConnection):
            user_sql += " FOR UPDATE"
            pos_sql += " FOR UPDATE"
        user = con.execute(user_sql, (uid,)).fetchone()
        pos = con.execute(pos_sql, (uid, ca)).fetchone()
        if time.time() - float(token.get("quote_ts") or 0) > 5 or cache_age("sol") > 5:
            con.execute("ROLLBACK")
            return None
        if not user or not pos or pos["tokens"] <= 0:
            con.execute("ROLLBACK")
            return None
        if pos["cost_usd"] <= 0:
            con.execute("ROLLBACK")
            return None

        entry_price = pos["cost_usd"] / pos["tokens"]
        sl_price = entry_price * (1 - pos["sl_pct"] / 100) if pos["sl_pct"] is not None else None
        tp_price = entry_price * (1 + pos["tp_pct"] / 100) if pos["tp_pct"] is not None else None
        reason = "STOP LOSS" if sl_price is not None and price <= sl_price else (
                 "TAKE PROFIT" if tp_price is not None and price >= tp_price else None)
        if not reason:
            con.execute("ROLLBACK")
            return None
        if loss_blocks_sell(price, pos["cost_usd"], pos["tokens"]):
            con.execute("ROLLBACK")
            app.logger.info("Automatic exit skipped for %s: position is down %.0f%%+, Clean Up only", ca, SELL_LOSS_BLOCK_PCT)
            return None

        tokens = float(pos["tokens"])
        gross_usd = tokens * price
        gross_sol = gross_usd / sp
        fee_usd = 0.10
        fee_sol = fee_usd / sp
        net_sol = gross_sol - fee_sol
        if not math.isfinite(net_sol) or net_sol <= 0:
            con.execute("ROLLBACK")
            return None
        cost_sol = float(pos["cost_sol"] or 0)
        pnl = net_sol - cost_sol
        pnl_pct = (pnl / cost_sol * 100) if cost_sol > 0 else 0.0
        supply = (mcap / price) if mcap and price else None
        entry_mc = entry_price * supply if supply and supply > 0 else None
        now = int(time.time())
        con.execute("DELETE FROM positions WHERE user_id=? AND ca=?", (uid, ca))
        adjust_user_balance(con, uid, Decimal(str(net_sol)))
        con.execute("""INSERT INTO trades(user_id, ca, symbol, image, side, tokens, price_usd,
                       sol, sol_price, pnl_sol, pnl_pct, ts, mcap, entry_mcap, exit_reason, fee_usd, fee_sol)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (uid, ca, token.get("symbol") or pos["symbol"], token.get("image") or pos["image"],
                     "sell", tokens, price, net_sol, sp, pnl, pnl_pct, now,
                     mcap, entry_mc, reason, fee_usd, fee_sol))
        refresh_achievements(con, uid)
        balance = con.execute("SELECT sol FROM users WHERE id=?", (uid,)).fetchone()["sol"]
        con.execute("COMMIT")
        invalidate_public_cache()
        return {"ca": ca, "symbol": token.get("symbol") or pos["symbol"], "reason": reason,
                "price": price, "mcap": mcap, "quote_source": "DexPaprika", "fee_usd": fee_usd, "fee_sol": fee_sol,
                "pnl_pct": pnl_pct, "pnl_sol": pnl, "balance_sol": balance}
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        app.logger.exception("Automatic paper exit failed for %s", ca)
        return None
    finally:
        con.close()


@app.post("/api/risk/check")
def api_risk_check():
    """Check configured risk levels against fresh DexPaprika portfolio marks."""
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    now = time.time()
    with _risk_check_lock:
        if now - _risk_check_last.get(uid, 0) < 3:
            return jsonify(closed=[])
        _risk_check_last[uid] = now

    con = db()
    try:
        rows = con.execute("SELECT ca,tokens,cost_usd,sl_pct,tp_pct FROM positions WHERE user_id=? AND tokens>0 "
                           "AND (sl_pct IS NOT NULL OR tp_pct IS NOT NULL)", (uid,)).fetchall()
    finally:
        con.close()
    if not rows:
        return jsonify(closed=[])

    prices = get_prices([r["ca"] for r in rows])
    try:
        sp = sol_price()
    except Exception:
        sp = None
    if not sp or cache_age("sol") > 10:
        return jsonify(closed=[])

    closed = []
    for row in rows:
        token = prices.get(row["ca"])
        if not _position_mark_is_valid(token, sp):
            continue
        tokens = float(row["tokens"] or 0)
        cost_usd = float(row["cost_usd"] or 0)
        if tokens <= 0 or cost_usd <= 0:
            continue
        cached_price = float(token["price"])
        entry_price = cost_usd / tokens
        sl_price = entry_price * (1 - row["sl_pct"] / 100) if row["sl_pct"] is not None else None
        tp_price = entry_price * (1 + row["tp_pct"] / 100) if row["tp_pct"] is not None else None
        candidate = ((sl_price is not None and cached_price <= sl_price)
                     or (tp_price is not None and cached_price >= tp_price))
        if not candidate:
            continue
        result = _auto_close_position(uid, row["ca"], token, sp)
        if result:
            closed.append(result)
    balance = None
    if closed:
        con = db()
        try:
            u = con.execute("SELECT sol FROM users WHERE id=?", (uid,)).fetchone()
            balance = u["sol"] if u else None
        finally:
            con.close()
    return jsonify(closed=closed, balance_sol=balance)


@app.get("/api/portfolio")
def api_portfolio():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        snap = public_profile_snapshot(con, uid)
        rows = con.execute("SELECT * FROM trades WHERE user_id=? ORDER BY id DESC LIMIT 30",
                           (uid,)).fetchall()
        snap["trades"] = [dict(r) for r in rows]
        snap["has_more_trades"] = len(rows) == 30
    finally:
        con.close()
    return jsonify(snap)


@app.get("/api/trades")
def api_trade_history():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    try:
        offset = max(0, int(request.args.get("offset", "0")))
        limit = min(100, max(1, int(request.args.get("limit", "30"))))
    except ValueError:
        return jsonify(error="Invalid page"), 400
    con = db()
    try:
        rows = con.execute("SELECT * FROM trades WHERE user_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
                           (uid, limit + 1, offset)).fetchall()
    finally:
        con.close()
    has_more = len(rows) > limit
    return jsonify(trades=[dict(r) for r in rows[:limit]], has_more=has_more)


# ---------- Rewards, ATH, graduation ----------
REWARD_BY_PLACE = {1: 0.80, 2: 0.50, 3: 0.35, 4: 0.20, 5: 0.15}
REWARD_SOL = 0.80         # legacy display fallback; actual payout is position-based
MIN_REWARD_PROFIT = 0.01  # you need at least this much realized profit (in SOL) to win
BOARD_SIZE = 50
_last_settle_check = {"day": None}
_settle_rewards_lock = threading.Lock()


def day_str(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def effective_streak(streak_days, last_active_day, now=None):
    """A streak only counts while the last active day is today or yesterday.
    Anything older means a day was missed, so the displayed streak is 0 until the
    next visit restarts it at 1."""
    now = time.time() if now is None else now
    if last_active_day in (day_str(now), day_str(now - 86400)):
        return int(streak_days or 0)
    return 0


def avatar_ref(username, avatar):
    if avatar:
        url = "/api/avatar/" + str(username)
        if isinstance(avatar, str) and avatar.startswith("data:image/"):
            version = format(binascii.crc32(avatar.encode("ascii")) & 0xffffffff, "x")
            return url + "?v=" + version
        return url
    return avatar


def record_reward_receipt(con, uid, amount, day, ts=None):
    """Add a visible, non-trading reward credit to the account's transaction history."""
    amount = float(amount or 0)
    if amount <= 0:
        return
    ref = "daily-reward:" + str(day)
    if con.execute("SELECT id FROM trades WHERE user_id=? AND ca=? AND side='reward' LIMIT 1",
                   (uid, ref)).fetchone():
        return
    con.execute("""INSERT INTO trades(user_id,ca,symbol,image,side,tokens,price_usd,sol,sol_price,
                   pnl_sol,pnl_pct,ts) VALUES(?,?,?,NULL,'reward',0,0,?,?,NULL,NULL,?)""",
                (uid, ref, "DAILY REWARD", amount, _sp_cached() or 0.0, int(ts or time.time())))


def claim_pending_rewards(con, uid):
    """Credit all pending leaderboard prizes inside the caller's transaction."""
    lock_sql = "SELECT id FROM users WHERE id=?"
    if isinstance(con, PostgresConnection):
        lock_sql += " FOR UPDATE"
    user = con.execute(lock_sql, (uid,)).fetchone()
    if not user:
        return 0.0, 0.0, []
    pending = con.execute("SELECT id,day,place,sol,profit_sol FROM rewards "
                          "WHERE user_id=? AND claimed=0 ORDER BY day,place", (uid,)).fetchall()
    amount = sum(float(row["sol"] or 0) for row in pending)
    if amount > 0:
        con.execute("UPDATE rewards SET claimed=1 WHERE user_id=? AND claimed=0", (uid,))
        adjust_user_balance(con, uid, Decimal(str(amount)))
        for row in pending:
            record_reward_receipt(con, uid, row["sol"], row["day"])
    balance = con.execute("SELECT sol FROM users WHERE id=?", (uid,)).fetchone()["sol"]
    claimed = [{**dict(row), "claimed": 1} for row in pending]
    return amount, balance, claimed


def _settle_rewards_impl(now=None):
    """Settle each finished UTC day once, repairing the legacy first-run skip safely."""
    now = now or time.time()
    today = day_str(now)
    if _last_settle_check["day"] == today:
        return
    today_start = int(now // 86400 * 86400)
    yesterday_start = today_start - 86400
    con = db()
    try:
        con.execute("BEGIN" if isinstance(con, PostgresConnection) else "BEGIN IMMEDIATE")
        # Serialize settlement workers before reading the cursor. The old code
        # initialized this cursor to yesterday and returned, permanently skipping
        # that first payout until the following day.
        initial = str(today_start - 2 * 86400)
        con.execute("INSERT INTO meta(key,value) VALUES('last_settled',?) ON CONFLICT(key) DO NOTHING",
                    (initial,))
        lock_sql = "SELECT value FROM meta WHERE key='last_settled'"
        if isinstance(con, PostgresConnection):
            lock_sql += " FOR UPDATE"
        row = con.execute(lock_sql).fetchone()
        last = int(row["value"])
        # Always audit yesterday once: deployments using the old first-run code
        # may already have advanced last_settled past it without paying anyone.
        # Settle only the most recently finished day per request; a long-offline
        # deployment must not make every user wait through months of catch-up.
        d, guard = yesterday_start, 0
        while d < today_start and guard < 400:
            reward_day = day_str(d)
            settled = con.execute("SELECT day,winner_count FROM reward_settlements WHERE day=?", (reward_day,)).fetchone()
            existing = con.execute("SELECT COUNT(*) AS n FROM rewards WHERE day=?", (reward_day,)).fetchone()["n"]
            if existing:
                # Repair missing receipts from earlier releases without crediting
                # the balance a second time.
                old_rows = con.execute("SELECT user_id,SUM(sol) AS amount,MAX(claimed) AS claimed "
                                       "FROM rewards WHERE day=? GROUP BY user_id", (reward_day,)).fetchall()
                if not settled:
                    # Earlier clients marked a reward seen before confirming that
                    # its celebration had actually painted. Re-offer yesterday's
                    # event once as the new display acknowledgement ships.
                    con.execute("UPDATE rewards SET seen=0 WHERE day=?", (reward_day,))
                for old in old_rows:
                    if old["claimed"]:
                        record_reward_receipt(con, old["user_id"], old["amount"], reward_day, d + 86400)
                winner_count = len(old_rows)
            else:
                # No reward rows means there is nothing to pay or display yet.
                # Rebuild from recorded sells even if an older settlement marker
                # says winners existed; an empty legacy marker must not
                # permanently hide yesterday's valid winners.
                winners = con.execute(
                    """SELECT t.user_id, SUM(t.pnl_sol) AS p, SUM(t.pnl_sol) / u.start_sol AS roi, u.auto_claim AS ac
                       FROM trades t JOIN users u ON u.id = t.user_id
                       WHERE t.side='sell' AND t.ts>=? AND t.ts<?
                       GROUP BY t.user_id, u.start_sol, u.auto_claim
                       HAVING SUM(t.pnl_sol) >= ?
                       ORDER BY roi DESC, p DESC, t.user_id ASC LIMIT 5""",
                    (d, d + 86400, MIN_REWARD_PROFIT)).fetchall()
                for place, w in enumerate(winners, 1):
                    prize = REWARD_BY_PLACE.get(place, 0.0)
                    if prize <= 0:
                        continue
                    receipt_ref = "daily-reward:" + reward_day
                    already_credited = con.execute(
                        "SELECT id FROM trades WHERE user_id=? AND ca=? AND side='reward' LIMIT 1",
                        (w["user_id"], receipt_ref)).fetchone() is not None
                    claimed = 1 if already_credited or w["ac"] else 0
                    con.execute("INSERT INTO rewards(day,user_id,place,sol,profit_sol,claimed,seen) "
                                "VALUES(?,?,?,?,?,?,0)",
                                (reward_day, w["user_id"], place, prize, w["p"], claimed))
                    if claimed and not already_credited:
                        adjust_user_balance(con, w["user_id"], Decimal(str(prize)))
                        record_reward_receipt(con, w["user_id"], prize, reward_day, d + 86400)
                winner_count = len(winners)
            con.execute("""INSERT INTO reward_settlements(day,settled_at,winner_count) VALUES(?,?,?)
                           ON CONFLICT(day) DO UPDATE SET settled_at=excluded.settled_at,
                           winner_count=excluded.winner_count""",
                        (reward_day, int(now), winner_count))
            last = max(last, d)
            d += 86400
            guard += 1
        con.execute("UPDATE meta SET value=? WHERE key='last_settled'", (str(last),))
        con.execute("COMMIT")
        invalidate_public_cache()
        _last_settle_check["day"] = today
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        app.logger.exception("Daily reward settlement failed")
    finally:
        con.close()


def settle_rewards(now=None):
    """Run settlement at most once at a time, outside normal request handling."""
    if not _settle_rewards_lock.acquire(blocking=False):
        return
    try:
        return _settle_rewards_impl(now)
    finally:
        _settle_rewards_lock.release()


# ---- Pool-scoped observations and provider history ----
# One token can migrate across many pools. Keep observed maxima and GeckoTerminal
# history per exact (mint, pool) pair; the old token-wide row mixed pools and could
# present one market's maximum as another market's ATH.
_ath_mem = {}
_ath_inflight = set()
_ath_lock = threading.Lock()
_ath_background_pending = set()


def _ath_record(ca, pair):
    pair = str(pair or "")
    if not CA_RE.match(str(ca or "")) or not CA_RE.match(pair):
        return None
    key = (ca, pair)
    with _ath_lock:
        cached_record = _ath_mem.get(key)
        if cached_record is not None:
            return dict(cached_record)
    con = db()
    try:
        row = con.execute("SELECT * FROM token_pool_ath WHERE ca=? AND pair_address=?", key).fetchone()
    finally:
        con.close()
    record = dict(row) if row else {
        "ca": ca, "pair_address": pair, "observed_high": None,
        "first_observed_at": None, "observed_updated_at": None,
        "history_high": None, "history_oldest_ts": None, "history_rows": 0,
        "history_complete": 0, "history_checked_at": None,
        "history_success_at": None, "history_error": None,
    }
    with _ath_lock:
        record = _ath_mem.setdefault(key, record)
        return dict(record)


def _ath_save(ca, price, pair=None):
    """Persist a validated observed maximum independently for each selected pool."""
    price = _number(price)
    pair = str(pair or "")
    if not price or price <= 0 or not CA_RE.match(str(ca or "")) or not CA_RE.match(pair):
        return
    record = _ath_record(ca, pair) or {}
    old_high = _number(record.get("observed_high")) or 0.0
    if price <= old_high:
        return
    now = int(time.time())
    con = db()
    try:
        con.execute("""INSERT INTO token_pool_ath(ca,pair_address,observed_high,first_observed_at,observed_updated_at)
                       VALUES(?,?,?,?,?) ON CONFLICT(ca,pair_address) DO UPDATE SET
                       observed_high=CASE WHEN observed_high IS NULL OR excluded.observed_high>observed_high
                         THEN excluded.observed_high ELSE observed_high END,
                       first_observed_at=COALESCE(first_observed_at,excluded.first_observed_at),
                       observed_updated_at=excluded.observed_updated_at""",
                    (ca, pair, price, now, now))
    finally:
        con.close()
    _ath_record(ca, pair)
    with _ath_lock:
        current = _ath_mem.get((ca, pair)) or {}
        old = _number(current.get("observed_high")) or 0.0
        current["observed_high"] = max(old, price)
        current["first_observed_at"] = current.get("first_observed_at") or now
        current["observed_updated_at"] = now
        current["ca"] = ca
        current["pair_address"] = pair
        _ath_mem[(ca, pair)] = current


def _ath_save_history(ca, pair, *, checked_at, history_high=None,
                      oldest_ts=None, rows=0, complete=False, error=None):
    """Save history-fetch state without discarding a previously verified high on failure."""
    key = (ca, pair)
    if error:
        con = db()
        try:
            con.execute("""INSERT INTO token_pool_ath(ca,pair_address,history_checked_at,history_error)
                           VALUES(?,?,?,?) ON CONFLICT(ca,pair_address) DO UPDATE SET
                           history_checked_at=excluded.history_checked_at,
                           history_error=excluded.history_error""",
                        (ca, pair, int(checked_at), str(error)[:80]))
        finally:
            con.close()
    else:
        con = db()
        try:
            con.execute("""INSERT INTO token_pool_ath(ca,pair_address,history_high,history_oldest_ts,
                           history_rows,history_complete,history_checked_at,history_success_at,history_error)
                           VALUES(?,?,?,?,?,?,?,?,NULL) ON CONFLICT(ca,pair_address) DO UPDATE SET
                           history_high=excluded.history_high,history_oldest_ts=excluded.history_oldest_ts,
                           history_rows=excluded.history_rows,history_complete=excluded.history_complete,
                           history_checked_at=excluded.history_checked_at,
                           history_success_at=excluded.history_success_at,history_error=NULL""",
                        (ca, pair, history_high, oldest_ts, int(rows), int(bool(complete)),
                         int(checked_at), int(checked_at)))
        finally:
            con.close()
    with _ath_lock:
        _ath_mem.pop(key, None)
    _ath_record(ca, pair)


def _fetch_ohlcv_ath(ca, pair, created_ms=None):
    """Fetch and validate daily OHLC only for the exact selected pool."""
    key = (ca, pair)
    checked_at = time.time()
    try:
        if not CA_RE.match(str(ca or "")) or not CA_RE.match(str(pair or "")):
            raise ValueError("Invalid mint or pool address for ATH history")
        params = {"aggregate": 1, "limit": 1000, "currency": "usd"}
        response = http_session().get(
            f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pair}/ohlcv/day",
            params=params,
            headers={"Accept": "application/json;version=20230203", "User-Agent": "sol-demo/1.0"},
            timeout=(2.5, 7))
        response.raise_for_status()
        payload = response.json()
        pool_id = str(((payload.get("data") or {}).get("id")) or "") if isinstance(payload, dict) else ""
        if pool_id and pool_id.split("_")[-1] != pair:
            raise ValueError("GeckoTerminal returned history for a different pool")
        rows = (((payload.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or [])
        valid_bars = []
        for candle in rows:
            if not isinstance(candle, (list, tuple)) or len(candle) < 5:
                continue
            try:
                ts = int(candle[0])
            except (TypeError, ValueError, OverflowError):
                continue
            o, high, low, close = (_number(candle[i]) for i in (1, 2, 3, 4))
            if (ts <= 0 or ts > time.time() + 300 or not all(x is not None and x > 0 for x in (o, high, low, close))
                    or low > min(o, close) or high < max(o, close) or high < low):
                continue
            valid_bars.append((ts, high))
        if not valid_bars:
            raise RuntimeError("GeckoTerminal returned no valid daily candles for this pool")
        highest = max(high for _, high in valid_bars)
        oldest = min(ts for ts, _ in valid_bars)
        created_value = _number(created_ms)
        if created_value is not None and created_value > 100000000000:
            created_value /= 1000.0
        # This identifies whether returned daily history reaches the pool's
        # creation day. It does not prove a lifetime maximum between samples.
        covers_start = bool(created_value and oldest <= created_value + 86400)
        _ath_save_history(ca, pair, checked_at=checked_at, history_high=highest,
                          oldest_ts=oldest, rows=len(valid_bars), complete=covers_start)
    except Exception as exc:
        try:
            _ath_save_history(ca, pair, checked_at=checked_at, error=type(exc).__name__)
        except Exception:
            app.logger.debug("Pool ATH history state could not be saved for %s", ca, exc_info=True)
        app.logger.debug("Pool ATH history temporarily unavailable for %s", ca, exc_info=True)
    finally:
        with _ath_lock:
            _ath_inflight.discard(key)


def ath_value(ca, pair, price, created_ms=None):
    pair = str(pair or "")
    record = _ath_record(ca, pair) if pair else None
    now = time.time()
    attempted_at = _number(record.get("history_checked_at")) if record else None
    successful_at = _number(record.get("history_success_at")) if record else None
    retry_due = bool(attempted_at and record.get("history_error") and now - attempted_at >= 300)
    history_expired = bool(successful_at and not (record or {}).get("history_error")
                           and now - successful_at >= 3600)
    key = (ca, pair)
    with _ath_lock:
        should_fetch = (bool(pair) and CA_RE.match(pair) and key not in _ath_inflight
                        and (not attempted_at or retry_due or history_expired))
        if should_fetch:
            _ath_inflight.add(key)
    if should_fetch:
        threading.Thread(target=_fetch_ohlcv_ath, args=(ca, pair, created_ms),
                         name="ath-history", daemon=True).start()
    _ath_save(ca, price, pair)
    return (_ath_record(ca, pair) or {}).get("observed_high") if pair else None


# ---- pump.fun graduation progress ----
# pump.fun curve: 30 virtual SOL + 1.073B virtual tokens at the start, graduates at 85 SOL deposited.
def graduation(ca, t, sp):
    dex = (t.get("dex") or "").replace(".", "").replace("-", "").lower()
    if not (ca.endswith("pump") or dex in ("pumpfun", "pumpswap")):
        return {"state": "na"}
    if dex != "pumpfun":
        return {"state": "graduated", "pct": 100.0}
    if not sp or not t.get("mcap"):
        return {"state": "curve", "pct": None, "grad_mcap": None}
    mc_sol = t["mcap"] / sp                                  # supply is 1B, so mcap(SOL) = price(SOL) * 1B
    virtual_sol = math.sqrt(max(mc_sol, 0) * 32.19)         # v_sol^2 = price * k
    pct = max(0.0, min(100.0, (virtual_sol - 30) / 85 * 100))
    return {"state": "curve", "pct": pct, "grad_mcap": 410.8 * sp}


def add_extras(t, ca):
    sp = _sp_cached()
    if sp is None:
        cached_background("sol", SOL_REFERENCE_REFRESH_SECONDS, lambda: sol_usd_reference(force_refresh=True))
    ath_value(ca, t.get("pair"), t.get("price"), t.get("created"))
    _attach_ath_fields(t, ca)
    t["grad"] = graduation(ca, t, sp)


def _ath_background_refresh(ca, pair, price, created_ms):
    try:
        ath_value(ca, pair, price, created_ms)
    except Exception:
        app.logger.debug("Background ATH refresh unavailable for %s", ca, exc_info=True)
    finally:
        with _ath_lock:
            _ath_background_pending.discard((ca, pair))


def _attach_ath_fields(t, ca):
    """Attach a provider-history high separately from the observed pool high."""
    pair = str(t.get("pair") or "")
    price = _number(t.get("price"))
    # Keep token-detail polling off the database path. The worker/tracker loads
    # persistent history in the background; this request uses its warmed cache.
    record = _ath_mem.get((ca, pair)) if pair else None
    history_high = _number(record.get("history_high")) if record else None
    has_history = bool(history_high and int(record.get("history_rows") or 0) > 0
                       and record.get("history_success_at")) if record else False
    tracked_high = _number(record.get("observed_high")) if record else None
    mcap = _number(t.get("mcap"))
    supply = (mcap / price if mcap and price and price > 0 and t.get("mcap_type") == "MC"
              else None)
    t["ath"] = history_high if has_history else None
    t["available_history_ath"] = history_high if has_history else None
    t["tracked_ath"] = tracked_high
    t["tracked_ath_since"] = _number(record.get("first_observed_at")) if record else None
    t["ath_mcap"] = history_high * supply if (has_history and supply) else None
    t["ath_history_ready"] = bool(record and record.get("history_checked_at"))
    t["ath_history_available"] = has_history
    t["ath_history_error"] = bool(record and record.get("history_error"))
    t["ath_history_complete"] = bool(record and record.get("history_complete"))
    t["ath_history_rows"] = int(record.get("history_rows") or 0) if record else 0
    t["ath_history_age_seconds"] = (max(0, int(time.time() - float(record["history_success_at"])))
                                      if has_history else None)
    t["ath_label"] = "Available pool-history high" if has_history else "Pool-history ATH unavailable"
    t["ath_source"] = "GeckoTerminal daily OHLC for selected pool" if has_history else None
    t["from_ath"] = ((price / history_high - 1) * 100
                      if has_history and price and price > 0 else None)


def add_extras_fast(t, ca):
    """Attach cached ATH metadata immediately; perform ATH database I/O off-request."""
    sp = _sp_cached()
    if sp is None:
            cached_background("sol", SOL_REFERENCE_REFRESH_SECONDS, lambda: sol_usd_reference(force_refresh=True))
    price = _number(t.get("price"))
    pair = t.get("pair")
    if price and price > 0 and pair:
        pending_key = (ca, str(pair))
        with _ath_lock:
            if pending_key not in _ath_background_pending:
                _ath_background_pending.add(pending_key)
                _cache_executor.submit(_ath_background_refresh, ca, pair, price, t.get("created"))
    _attach_ath_fields(t, ca)
    t["grad"] = graduation(ca, t, sp)


# ---------- Trading ----------
def decimal_from_row(row, exact_column, legacy_column):
    """Read a canonical decimal string first, with a legacy-column fallback."""
    value = row[exact_column] if exact_column in row.keys() else None
    if value in (None, ""):
        value = row[legacy_column]
    return decimal_value(value or "0")


def update_user_balance(con, uid, balance):
    value = decimal_value(balance)
    if value < 0:
        raise ValueError("Demo balance cannot be negative")
    canonical = format(value, "f")
    con.execute("UPDATE users SET sol=?,sol_exact=? WHERE id=?", (float(value), canonical, uid))


def adjust_user_balance(con, uid, delta):
    row = con.execute("SELECT sol,sol_exact FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        raise ValueError("Demo balance account was not found")
    current = decimal_from_row(row, "sol_exact", "sol")
    update_user_balance(con, uid, current + decimal_value(delta))
    return current + decimal_value(delta)


def jupiter_order_quote(input_mint, output_mint, input_raw):
    """Fetch quote-only data from Swap API V2; never build, sign, or execute a swap."""
    if not os.environ.get("JUPITER_API_KEY", "").strip():
        raise RuntimeError("Jupiter Swap API key is missing. Add JUPITER_API_KEY in Render Environment to enable demo quotes.")
    params = {"inputMint": input_mint, "outputMint": output_mint, "amount": str(input_raw)}
    response = _jupiter_get("https://api.jup.ag/swap/v2/order", params)
    if response.status_code == 429:
        raise RuntimeError("Jupiter quote rate limit reached; wait briefly and retry")
    if response.status_code in (401, 403):
        raise RuntimeError("Jupiter rejected JUPITER_API_KEY. Check the key in Render Environment and redeploy.")
    if response.status_code == 400:
        try:
            error_payload = response.json()
        except ValueError:
            error_payload = {}
        if not isinstance(error_payload, dict):
            error_payload = {}
        error_text = str(error_payload.get("errorMessage") or error_payload.get("error") or "")[:160]
        if any(word in error_text.lower() for word in ("route", "tradable", "not found", "amount", "minimum")):
            raise RuntimeError("Jupiter has no usable route for this token or amount: %s" % error_text)
        raise RuntimeError("Jupiter could not prepare a quote for this token or amount (HTTP 400)")
    if response.status_code >= 500:
        raise RuntimeError("Jupiter Swap API is temporarily unavailable (HTTP %s)" % response.status_code)
    if response.status_code >= 400:
        raise RuntimeError("Jupiter Swap API rejected the quote request (HTTP %s)" % response.status_code)
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Jupiter returned invalid JSON for the quote") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Jupiter returned a malformed quote")
    # A quote-only request must not acquire a transaction payload. No signer or
    # transaction execution endpoint is used anywhere in this application.
    if payload.get("transaction") not in (None, ""):
        raise RuntimeError("Jupiter returned a transaction where a quote was expected")
    return payload


def _demo_quote_expire():
    now = time.time()
    with _demo_quotes_lock:
        for key in list(_demo_quotes):
            if now - _demo_quotes[key]["created_at"] > 20 or _demo_quotes[key].get("used"):
                _demo_quotes.pop(key, None)


def token_decimals_for_quote(ca, token):
    decimals = token.get("decimals") if isinstance(token, dict) else None
    if decimals is None:
        cached_meta = _cache.get("paprika:token:" + ca) or _cache.get("paprika:token-meta:" + ca)
        metadata = cached_meta[1] if cached_meta and isinstance(cached_meta[1], dict) else None
        if metadata is None:
            try:
                metadata = paprika_token_info(ca)
            except Exception:
                metadata = None
        decimals = metadata.get("decimals") if isinstance(metadata, dict) else None
    if decimals is None:
        try:
            price_row = jupiter_price_v3([ca]).get(ca)
            decimals = price_row.get("decimals") if price_row else None
        except Exception:
            decimals = None
    try:
        decimals = int(decimals)
    except (TypeError, ValueError):
        raise RuntimeError("Token decimals are unavailable; a safe indicative quote cannot be calculated")
    if decimals < 0 or decimals > 18:
        raise RuntimeError("Token decimals are outside the supported range")
    return decimals


def cached_token_for_order(ca, pair_hint):
    """Read the token-page snapshot without performing slow provider calls per order."""
    hit = _cache.get("tok:" + ca)
    token = hit[1] if hit and isinstance(hit[1], dict) else None
    if not token:
        raise ValueError("The selected pool is still loading. Wait for the token page to finish, then request a quote.")
    if str(token.get("ca") or ca) != ca or str(token.get("pair") or "") != pair_hint:
        raise ValueError("The selected pool changed. Reload the token page before requesting a quote.")
    return dict(token)


def jupiter_price_impact_percent(payload):
    """Normalize V2's current percentage-points field and its deprecated ratio field."""
    current = _signed_number(payload.get("priceImpact"))
    if current is not None:
        return current
    deprecated = _number(payload.get("priceImpactPct"))
    return deprecated * 100 if deprecated is not None else None


@app.post("/api/demo-quote")
def api_demo_quote():
    """Prepare a short-lived Jupiter indicative quote for a simulated order."""
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    data = request.get_json(silent=True) or {}
    ca = str(data.get("ca") or "")
    pair_hint = str(data.get("pair") or "").strip()
    side = data.get("side")
    unit = "USD" if data.get("unit") == "USD" else "SOL"
    if not CA_RE.match(ca) or not CA_RE.match(pair_hint) or side not in ("buy", "sell"):
        return jsonify(error="Invalid quote request"), 400
    try:
        amount = decimal_value(data.get("amount"), positive=True)
        if amount > Decimal("100000"):
            raise ValueError("Order amount is too large")
        token = cached_token_for_order(ca, pair_hint)
        decimals = token_decimals_for_quote(ca, token)
        sol_usd = decimal_value(fresh_sol_usd_price(), positive=True)
        sol_reference = (_cache.get("sol") or (0, {}))[1]
        fee_usd = Decimal("0.10")
        fee_sol = fee_usd / sol_usd
        if side == "buy":
            principal_sol = amount if unit == "SOL" else amount / sol_usd
            if principal_sol < Decimal(str(MIN_BUY_SOL)):
                raise ValueError("Minimum buy is %.2f SOL" % MIN_BUY_SOL)
            balance_con = db()
            try:
                user = balance_con.execute("SELECT sol,sol_exact FROM users WHERE id=?", (uid,)).fetchone()
            finally:
                balance_con.close()
            balance = decimal_from_row(user, "sol_exact", "sol") if user else Decimal(0)
            if principal_sol + fee_sol > balance:
                raise ValueError("Not enough demo SOL for this buy plus the $0.10 simulated fee")
            liquidity = _number(token.get("liq"))
            market_checked_at = _number(token.get("market_checked_at"))
            price_checked_at = _number(token.get("price_ts"))
            liquidity_checked_at = (price_checked_at if token.get("liq_source") == "DexPaprika"
                                    else market_checked_at)
            liquidity_age = time.time() - liquidity_checked_at if liquidity_checked_at else None
            liquidity_fresh = bool(liquidity and liquidity > 0 and liquidity_age is not None
                                   and 0 <= liquidity_age <= 60)
            max_usd = Decimal(str(liquidity)) * Decimal(str(MAX_BUY_LIQ_PCT)) if liquidity_fresh else None
            if max_usd is not None and principal_sol * sol_usd > max_usd:
                raise ValueError("Order exceeds the selected pool liquidity limit")
            in_raw = raw_amount(principal_sol, 9)
            input_mint, output_mint = WSOL, ca
            input_decimals, output_decimals = 9, decimals
        else:
            if amount > Decimal("100"):
                raise ValueError("Sell percentage must be 100 or less")
            con = db()
            try:
                position = con.execute("SELECT * FROM positions WHERE user_id=? AND ca=?", (uid, ca)).fetchone()
            finally:
                con.close()
            if not position:
                raise ValueError("You don't hold this token")
            # Jupiter quotes are routed by mint, not by pool, so a different selected
            # pool on the page must not block a sell of the same token.
            held = decimal_from_row(position, "tokens_exact", "tokens")
            sell_tokens = held * amount / Decimal(100)
            in_raw = raw_amount(sell_tokens, decimals)
            if in_raw <= 0:
                raise ValueError("The selected sell amount is smaller than one token unit")
            sell_tokens = human_amount(in_raw, decimals)
            principal_sol = Decimal(0)
            input_mint, output_mint = ca, WSOL
            input_decimals, output_decimals = decimals, 9

        requested_at = time.time()
        raw_quote = jupiter_order_quote(input_mint, output_mint, in_raw)
        validate_jupiter_quote(raw_quote, input_mint, output_mint, in_raw, requested_at, time.time())
        out_raw = str(raw_quote["outAmount"])
        out_amount = human_amount(out_raw, output_decimals)
        if side == "buy":
            output_tokens = out_amount
            if output_tokens <= 0:
                raise ValueError("Jupiter returned no token output")
            fill_sol_per_token = simulated_fill_price(in_raw, out_raw, 9, decimals)
        else:
            output_sol = out_amount
            if output_sol <= 0:
                raise ValueError("Jupiter returned no SOL output")
            fill_sol_per_token = output_sol / sell_tokens
            if loss_blocks_sell(fill_sol_per_token * sol_usd, decimal_from_row(position, "cost_usd_exact", "cost_usd"), held):
                raise ValueError(SELL_LOSS_BLOCK_MESSAGE)
            output_tokens = sell_tokens
            principal_sol = output_sol
        checked_at = _number(token.get("market_checked_at"))
        market_cap = _number(token.get("mcap"))
        if (market_cap is None or market_cap <= 0 or checked_at is None
                or time.time() - checked_at > 60):
            market_cap = None
        current_liquidity = _number(token.get("liq"))
        liq_checked_at = (_number(token.get("price_ts")) if token.get("liq_source") == "DexPaprika"
                          else checked_at)
        liq_age = time.time() - liq_checked_at if liq_checked_at else None
        if (current_liquidity is None or current_liquidity <= 0 or liq_age is None
                or not 0 <= liq_age <= 60):
            current_liquidity = None
        fill_price_usd = fill_sol_per_token * sol_usd
        quote_id = secrets.token_urlsafe(24)
        created_at = time.time()
        provider_expiry = raw_quote.get("expireAt")
        if provider_expiry:
            if str(provider_expiry).isdigit():
                provider_expiry = float(provider_expiry)
                if provider_expiry > 10**12:
                    provider_expiry /= 1000
            else:
                provider_expiry = _parse_source_timestamp(provider_expiry)
        expires_at = min(created_at + 15, provider_expiry) if provider_expiry else created_at + 15
        if expires_at <= created_at:
            raise ValueError("Jupiter quote expired before it could be reviewed")
        quote_record = {
            "uid": uid, "ca": ca, "pair": pair_hint, "side": side, "unit": unit,
            "requested_amount": format(amount, "f"), "input_raw": str(in_raw),
            "output_raw": out_raw, "input_decimals": input_decimals,
            "output_decimals": output_decimals, "token_decimals": decimals,
            "sol_usd": format(sol_usd, "f"), "principal_sol": format(principal_sol, "f"),
            "tokens": format(output_tokens, "f"), "sell_tokens": format(output_tokens, "f"),
            "fill_price_usd": format(fill_price_usd, "f"), "fee_usd": format(fee_usd, "f"),
            "fee_sol": format(fee_sol, "f"), "market_cap": market_cap,
            "liquidity": current_liquidity, "symbol": token.get("symbol"),
            "name": token.get("name"), "image": token.get("image"),
            "price_impact_pct": jupiter_price_impact_percent(raw_quote),
            "sol_price_source": (sol_reference or {}).get("quote_source"),
            "sol_price_status": (sol_reference or {}).get("status", "stale"),
            "sol_price_checked_at": (sol_reference or {}).get("quote_ts"),
            "created_at": created_at, "expires_at": expires_at, "used": False,
        }
        _demo_quote_expire()
        with _demo_quotes_lock:
            _demo_quotes[quote_id] = quote_record
        impact = jupiter_price_impact_percent(raw_quote)
        return jsonify(
            ok=True, quote_id=quote_id, side=side, symbol=quote_record["symbol"],
            input_amount=quote_record["requested_amount"], input_unit=unit,
            output_tokens=quote_record["tokens"] if side == "buy" else None,
            output_sol=quote_record["principal_sol"] if side == "sell" else None,
            simulated_fill_price=float(fill_price_usd), price_impact_pct=impact,
            sol_price=float(sol_usd), fee_usd=float(fee_usd), expires_at=quote_record["expires_at"],
            source="Jupiter Swap API V2", quote_only=True, transaction=None,
            market_cap=market_cap, market_cap_type=token.get("mcap_type", "Unavailable") if market_cap is not None else "Unavailable",
            market_cap_source=token.get("mcap_source") if market_cap is not None else None,
            sol_price_source=quote_record["sol_price_source"],
            sol_price_status=quote_record["sol_price_status"],
            sol_price_checked_at=quote_record["sol_price_checked_at"],
            pool_address=pair_hint,
        )
    except (ValueError, InvalidOperation) as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        app.logger.info("Indicative Jupiter quote unavailable for %s: %s", ca, exc)
        return jsonify(error=str(exc)[:220] or "No valid indicative Jupiter quote is available. Demo confirmation is disabled."), 503


@app.post("/api/trade")
def api_trade():
    """Commit a fresh quote-only demo order atomically and idempotently."""
    data = request.get_json(silent=True) or {}
    uid = session.get("uid")
    quote_id = str(data.get("quote_id") or "")
    idempotency_key = str(data.get("idempotency_key") or "")
    if not uid:
        return jsonify(error="Log in first"), 401
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,96}", idempotency_key):
        return jsonify(error="A valid idempotency key is required"), 400

    con = db()
    try:
        existing = con.execute("SELECT * FROM trades WHERE user_id=? AND idempotency_key=?",
                               (uid, idempotency_key)).fetchone()
        if existing:
            user = con.execute("SELECT sol,sol_exact FROM users WHERE id=?", (uid,)).fetchone()
            pos = con.execute("SELECT * FROM positions WHERE user_id=? AND ca=?",
                              (uid, existing["ca"])).fetchone()
            return jsonify(ok=True, already_processed=True, side=existing["side"],
                           symbol=existing["symbol"], tokens=existing["tokens"],
                           tokens_exact=existing["tokens_exact"], price=existing["price_usd"],
                           sol=existing["sol"], usd=(float(existing["sol"] or 0) * float(existing["sol_price"] or 0)),
                           pnl_sol=existing["pnl_sol"], pnl_pct=existing["pnl_pct"],
                           mcap=existing["mcap"], balance_sol=user["sol"] if user else 0,
                           balance_sol_exact=user["sol_exact"] if user else "0",
                           holding=pos["tokens"] if pos else 0,
                           holding_exact=pos["tokens_exact"] if pos else "0",
                           cost_sol=pos["cost_sol"] if pos else 0,
                           cost_usd=pos["cost_usd"] if pos else 0,
                           sl_pct=pos["sl_pct"] if pos else None,
                           tp_pct=pos["tp_pct"] if pos else None,
                           pair=existing["pair_address"], trade_ts=existing["ts"])

        with _demo_quotes_lock:
            quote = _demo_quotes.get(quote_id)
            if (not quote or quote.get("uid") != uid or quote.get("ca") != data.get("ca")
                    or quote.get("pair") != data.get("pair") or quote.get("side") != data.get("side")):
                return jsonify(error="This quote is missing or does not match the order. Request a new quote."), 409
            if quote.get("used") or time.time() >= quote.get("expires_at", quote["created_at"] + 15):
                _demo_quotes.pop(quote_id, None)
                return jsonify(error="This quote expired. Request a fresh indicative quote."), 409
            quote["used"] = True
            quote = dict(quote)

        con.execute("BEGIN" if isinstance(con, PostgresConnection) else "BEGIN IMMEDIATE")
        user_sql = "SELECT * FROM users WHERE id=?"
        if isinstance(con, PostgresConnection):
            user_sql += " FOR UPDATE"
        user = con.execute(user_sql, (uid,)).fetchone()
        if not user:
            raise TradeError("Log in first", 401)
        # Check again under the database transaction to close the repeat-click race.
        existing = con.execute("SELECT * FROM trades WHERE user_id=? AND idempotency_key=?",
                               (uid, idempotency_key)).fetchone()
        if existing:
            con.execute("ROLLBACK")
            pos = con.execute("SELECT * FROM positions WHERE user_id=? AND ca=?",
                              (uid, existing["ca"])).fetchone()
            return jsonify(ok=True, already_processed=True, side=existing["side"],
                           symbol=existing["symbol"], tokens=existing["tokens"],
                           tokens_exact=existing["tokens_exact"], price=existing["price_usd"],
                           sol=existing["sol"], pnl_sol=existing["pnl_sol"], pnl_pct=existing["pnl_pct"],
                           mcap=existing["mcap"], balance_sol=user["sol"],
                           balance_sol_exact=user["sol_exact"], holding=pos["tokens"] if pos else 0,
                           holding_exact=pos["tokens_exact"] if pos else "0",
                           cost_sol=pos["cost_sol"] if pos else 0,
                           cost_usd=pos["cost_usd"] if pos else 0,
                           sl_pct=pos["sl_pct"] if pos else None,
                           tp_pct=pos["tp_pct"] if pos else None,
                           pair=existing["pair_address"], trade_ts=existing["ts"])

        if time.time() >= quote.get("expires_at", quote["created_at"] + 15):
            raise TradeError("This quote expired before the order could be recorded. Request a fresh quote.", 409)
        side = quote["side"]
        ca = quote["ca"]
        pair = quote["pair"]
        sp = decimal_value(quote["sol_usd"], positive=True)
        fee_usd = decimal_value(quote["fee_usd"], positive=True)
        fee_sol = decimal_value(quote["fee_sol"], positive=True)
        price = decimal_value(quote["fill_price_usd"], positive=True)
        mcap = decimal_value(quote["market_cap"]) if quote.get("market_cap") is not None else None
        balance = decimal_from_row(user, "sol_exact", "sol")
        pnl = None
        pnl_pct = None
        entry_mc = mcap
        avg_entry = None
        gross_sol = None

        pos_sql = "SELECT * FROM positions WHERE user_id=? AND ca=?"
        if isinstance(con, PostgresConnection):
            pos_sql += " FOR UPDATE"
        position = con.execute(pos_sql, (uid, ca)).fetchone()
        if side == "buy":
            principal_sol = decimal_value(quote["principal_sol"], positive=True)
            tokens = decimal_value(quote["tokens"], positive=True)
            total_debit = principal_sol + fee_sol
            if total_debit > balance:
                raise TradeError("Not enough demo SOL for this buy plus the $0.10 simulated fee")
            if position and position["pair_address"] and position["pair_address"] != pair:
                raise TradeError("This open position belongs to another pool. Sell it before changing pools.", 409)
            cost_sol = principal_sol + fee_sol
            cost_usd = principal_sol * sp + fee_usd
            if position:
                old_tokens = decimal_from_row(position, "tokens_exact", "tokens")
                old_cost_sol = decimal_from_row(position, "cost_sol_exact", "cost_sol")
                old_cost_usd = decimal_from_row(position, "cost_usd_exact", "cost_usd")
                new_tokens = old_tokens + tokens
                new_cost_sol = old_cost_sol + cost_sol
                new_cost_usd = old_cost_usd + cost_usd
                con.execute("""UPDATE positions SET symbol=?,name=?,image=?,tokens=?,cost_sol=?,cost_usd=?,
                              pair_address=?,tokens_exact=?,cost_sol_exact=?,cost_usd_exact=?
                              WHERE user_id=? AND ca=?""",
                            (quote["symbol"], quote["name"], quote["image"], float(new_tokens),
                             float(new_cost_sol), float(new_cost_usd), pair, format(new_tokens, "f"),
                             format(new_cost_sol, "f"), format(new_cost_usd, "f"), uid, ca))
            else:
                new_tokens, new_cost_sol, new_cost_usd = tokens, cost_sol, cost_usd
                con.execute("""INSERT INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd,
                              pair_address,tokens_exact,cost_sol_exact,cost_usd_exact)
                              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (uid, ca, quote["symbol"], quote["name"], quote["image"], float(tokens),
                             float(cost_sol), float(cost_usd), pair, format(tokens, "f"),
                             format(cost_sol, "f"), format(cost_usd, "f")))
            update_user_balance(con, uid, balance - total_debit)
            sol_amount = principal_sol
            usd = principal_sol * sp
            net_sol = total_debit
            trade_tokens = tokens
        else:
            if not position or decimal_from_row(position, "tokens_exact", "tokens") <= 0:
                raise TradeError("You don't hold this token")
            # Sell fills come from a mint-routed Jupiter quote; pool identity is not required.
            held = decimal_from_row(position, "tokens_exact", "tokens")
            held_cost_sol = decimal_from_row(position, "cost_sol_exact", "cost_sol")
            held_cost_usd = decimal_from_row(position, "cost_usd_exact", "cost_usd")
            if loss_blocks_sell(price, held_cost_usd, held):
                raise TradeError(SELL_LOSS_BLOCK_MESSAGE, 409)
            trade_tokens = decimal_value(quote["sell_tokens"], positive=True)
            if trade_tokens > held:
                raise TradeError("The sell quote exceeds the open token amount. Request a new quote.", 409)
            fraction = trade_tokens / held
            cost_part = held_cost_sol * fraction
            cost_usd_part = held_cost_usd * fraction
            gross_sol = decimal_value(quote["principal_sol"], positive=True)
            net_sol = gross_sol - fee_sol
            if net_sol <= 0:
                raise TradeError("This sale is too small to cover the $0.10 simulated fee")
            pnl = net_sol - cost_part
            pnl_pct = pnl / cost_part * Decimal(100) if cost_part > 0 else Decimal(0)
            avg_entry = held_cost_usd / held if held > 0 else None
            left_tokens = held - trade_tokens
            left_cost_sol = held_cost_sol - cost_part
            left_cost_usd = held_cost_usd - cost_usd_part
            if left_tokens <= 0:
                con.execute("DELETE FROM positions WHERE user_id=? AND ca=?", (uid, ca))
                new_tokens = new_cost_sol = new_cost_usd = Decimal(0)
            else:
                new_tokens, new_cost_sol, new_cost_usd = left_tokens, left_cost_sol, left_cost_usd
                con.execute("""UPDATE positions SET tokens=?,cost_sol=?,cost_usd=?,tokens_exact=?,
                              cost_sol_exact=?,cost_usd_exact=? WHERE user_id=? AND ca=?""",
                            (float(left_tokens), float(left_cost_sol), float(left_cost_usd),
                             format(left_tokens, "f"), format(left_cost_sol, "f"),
                             format(left_cost_usd, "f"), uid, ca))
            update_user_balance(con, uid, balance + net_sol)
            sol_amount = net_sol
            usd = net_sol * sp

        trade_ts = int(time.time())
        con.execute("""INSERT INTO trades(user_id,ca,symbol,image,side,tokens,price_usd,sol,sol_price,
                      pnl_sol,pnl_pct,ts,mcap,entry_mcap,entry_price_usd,fee_usd,fee_sol,
                      pair_address,idempotency_key,tokens_exact)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (uid, ca, quote["symbol"], quote["image"], side, float(trade_tokens), float(price),
                     float(sol_amount), float(sp), float(pnl) if pnl is not None else None,
                     float(pnl_pct) if pnl_pct is not None else None, trade_ts,
                     float(mcap) if mcap is not None else None,
                     float(entry_mc) if entry_mc is not None else None,
                     float(avg_entry) if avg_entry is not None else float(price),
                     float(fee_usd), float(fee_sol), pair, idempotency_key, format(trade_tokens, "f")))
        refresh_achievements(con, uid)
        new_achievements = take_achievement_notices(con, uid)
        updated_user = con.execute("SELECT sol,sol_exact FROM users WHERE id=?", (uid,)).fetchone()
        left = con.execute("SELECT * FROM positions WHERE user_id=? AND ca=?", (uid, ca)).fetchone()
        con.execute("COMMIT")
        invalidate_public_cache()
        return jsonify(ok=True, side=side, symbol=quote["symbol"],
                       tokens=float(trade_tokens), tokens_exact=format(trade_tokens, "f"),
                       price=float(price), simulated_fill_price=float(price),
                       sol=float(sol_amount), usd=float(usd),
                       gross_sol=float(gross_sol) if gross_sol is not None else None,
                       pnl_sol=float(pnl) if pnl is not None else None,
                       pnl_pct=float(pnl_pct) if pnl_pct is not None else None,
                       mcap=float(mcap) if mcap is not None else None,
                       balance_sol=updated_user["sol"], balance_sol_exact=updated_user["sol_exact"],
                       holding=left["tokens"] if left else 0,
                       holding_exact=left["tokens_exact"] if left else "0",
                       cost_sol=left["cost_sol"] if left else 0,
                       cost_usd=left["cost_usd"] if left else 0,
                       sl_pct=left["sl_pct"] if left else None,
                       tp_pct=left["tp_pct"] if left else None,
                       liq=float(quote["liquidity"]) if quote.get("liquidity") is not None else None,
                       pair=pair, quote_ts=quote["created_at"], price_ts=None,
                       source_updated_at=None, quote_source="Jupiter Swap API V2",
                       quote_executable=True, quote_status="indicative", fee_usd=float(fee_usd),
                       fee_sol=float(fee_sol), net_sol=float(net_sol),
                       entry_mcap=float(entry_mc) if entry_mc is not None else None,
                       sol_price=float(sp), sol_price_source=quote["sol_price_source"],
                       sol_price_status=quote["sol_price_status"],
                       trade_ts=trade_ts, new_achievements=new_achievements)
    except TradeError as exc:
        try: con.execute("ROLLBACK")
        except Exception: pass
        return jsonify(error=exc.msg), exc.code
    except Exception:
        try: con.execute("ROLLBACK")
        except Exception: pass
        app.logger.exception("Demo trade could not be committed")
        return jsonify(error="The demo trade could not be recorded. Your balance and position were not confirmed."), 500
    finally:
        con.close()

# ---------- Leaderboard ----------
def win_rate(w, l):
    n = (w or 0) + (l or 0)
    return (w / n * 100.0) if n else None


def alltime_board():
    con = db()
    try:
        users = con.execute("SELECT id, username, display_name, avatar IS NOT NULL AS has_avatar, sol, start_sol, last_seen FROM users").fetchall()
        pos = con.execute("SELECT user_id, ca, tokens, cost_sol FROM positions WHERE tokens>0").fetchall()
        st = {r["user_id"]: r for r in con.execute(
            """SELECT user_id,
                      SUM(CASE WHEN pnl_sol>0 THEN 1 ELSE 0 END) AS w,
                      SUM(CASE WHEN pnl_sol<0 THEN 1 ELSE 0 END) AS l,
                      COALESCE(SUM(pnl_sol),0) AS net
               FROM trades WHERE side='sell' AND pnl_sol IS NOT NULL GROUP BY user_id""").fetchall()}
        paid = {r["user_id"]: r["s"] for r in con.execute(
            "SELECT user_id, SUM(sol) AS s FROM rewards WHERE claimed=1 GROUP BY user_id").fetchall()}
    finally:
        con.close()
    sp = sol_price()
    prices = get_prices(sorted({p["ca"] for p in pos})) if pos and sp else {}
    total = {u["id"]: u["sol"] for u in users}
    unpriced_by_user = {u["id"]: 0 for u in users}
    for p in pos:
        mark = prices.get(p["ca"])
        if _position_mark_is_valid(mark, sp):
            total[p["user_id"]] += p["tokens"] * mark["price"] / sp
        else:
            # Do not present historical cost basis as if it were current market value.
            unpriced_by_user[p["user_id"]] += 1
    # ranked by RETURN on the starting balance, so a $20 start can beat a $1,000 start
    # reward SOL is NOT counted as trading return (otherwise a tiny account + 1 SOL reward would look like +1000%)
    ret = {u["id"]: ((total[u["id"]] - paid.get(u["id"], 0)) / u["start_sol"] - 1) * 100 for u in users}
    ranked = sorted(users, key=lambda u: ret[u["id"]], reverse=True)[:BOARD_SIZE]
    out = []
    for i, u in enumerate(ranked):
        s = st.get(u["id"])
        w = (s["w"] or 0) if s else 0
        l = (s["l"] or 0) if s else 0
        out.append({"rank": i + 1, "username": u["username"],
                    "display_name": u["display_name"] or u["username"], "avatar": avatar_ref(u["username"],u["has_avatar"]),
                    "total_sol": total[u["id"]],
                    "start_sol": u["start_sol"], "return_pct": ret[u["id"]],
                    "wins": w, "losses": l, "win_rate": win_rate(w, l),
                    "realized_sol": (s["net"] or 0) if s else 0, "online": is_online(u["last_seen"]),
                    "unpriced_positions": unpriced_by_user[u["id"]],
                    "valuation_complete": unpriced_by_user[u["id"]] == 0})
    return out


def _start_leaderboard_refresh():
    global _leaderboard_refreshing
    with _leaderboard_refresh_lock:
        if _leaderboard_refreshing:
            return
        _leaderboard_refreshing = True

    def refresh():
        global _leaderboard_refreshing
        try:
            with app.app_context():
                api_leaderboard(_refresh=True)
        except Exception:
            app.logger.debug("Leaderboard cache refresh failed", exc_info=True)
        finally:
            with _leaderboard_refresh_lock:
                _leaderboard_refreshing = False

    threading.Thread(target=refresh, name="leaderboard-cache", daemon=True).start()


@app.get("/api/leaderboard")
def api_leaderboard(_refresh=False):
    now = time.time()
    if not _refresh:
        cached_board = _cache.get("leaderboard:api")
        if cached_board:
            age = now - cached_board[0]
            if age < 8:
                response = jsonify(cached_board[1])
                response.headers["Cache-Control"] = "no-store, max-age=0"
                return response
            _start_leaderboard_refresh()
            response = jsonify(cached_board[1])
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["X-Data-Stale"] = "1"
            return response
    ts0 = int(now // 86400 * 86400)
    con = db()
    try:
        rows = con.execute(
            """SELECT u.username, u.avatar IS NOT NULL AS has_avatar, u.display_name, u.last_seen AS seen, u.start_sol AS st,
                      COALESCE(SUM(t.pnl_sol),0) AS p, COUNT(CASE WHEN t.side='sell' THEN 1 END) AS n,
                      SUM(CASE WHEN t.pnl_sol>0 THEN 1 ELSE 0 END) AS w,
                      SUM(CASE WHEN t.pnl_sol<0 THEN 1 ELSE 0 END) AS l,
                      COALESCE(SUM(CASE WHEN t.pnl_sol>0 THEN t.pnl_sol END),0) AS g,
                      COALESCE(SUM(CASE WHEN t.pnl_sol<0 THEN t.pnl_sol END),0) AS ls
               FROM trades t JOIN users u ON u.id = t.user_id
               WHERE t.side IN ('buy','sell') AND t.ts >= ?
               GROUP BY t.user_id, u.username, (u.avatar IS NOT NULL), u.display_name, u.last_seen, u.start_sol
               ORDER BY (COALESCE(SUM(t.pnl_sol),0) / u.start_sol) DESC,
                        COALESCE(SUM(t.pnl_sol),0) DESC, t.user_id ASC LIMIT ?""", (ts0, BOARD_SIZE)).fetchall()
        today = [{"rank": i + 1, "username": r["username"], "display_name": r["display_name"] or r["username"], "avatar": avatar_ref(r["username"],r["has_avatar"]), "profit_sol": r["p"], "roi": r["p"] / r["st"] * 100,
                  "gain_sol": r["g"], "loss_sol": r["ls"], "wins": r["w"] or 0, "losses": r["l"] or 0,
                  "win_rate": win_rate(r["w"], r["l"]), "sells": r["n"], "online": is_online(r["seen"])}
                 for i, r in enumerate(rows)]
        week_start = int(now) - 7 * 86400
        wrows = con.execute(
            """SELECT u.username, u.avatar IS NOT NULL AS has_avatar, u.display_name, u.last_seen AS seen, u.start_sol AS st,
                      SUM(t.pnl_sol) AS p, COUNT(*) AS n,
                      SUM(CASE WHEN t.pnl_sol>0 THEN 1 ELSE 0 END) AS w,
                      SUM(CASE WHEN t.pnl_sol<0 THEN 1 ELSE 0 END) AS l,
                      COALESCE(SUM(CASE WHEN t.pnl_sol>0 THEN t.pnl_sol END),0) AS g,
                      COALESCE(SUM(CASE WHEN t.pnl_sol<0 THEN t.pnl_sol END),0) AS ls
               FROM trades t JOIN users u ON u.id=t.user_id
               WHERE t.side='sell' AND t.ts>=?
               GROUP BY t.user_id,u.username,(u.avatar IS NOT NULL),u.display_name,u.last_seen,u.start_sol
               ORDER BY (SUM(t.pnl_sol)/u.start_sol) DESC LIMIT ?""", (week_start, BOARD_SIZE)).fetchall()
        week = [{"rank": i + 1, "username": r["username"], "display_name": r["display_name"] or r["username"], "avatar": avatar_ref(r["username"],r["has_avatar"]), "profit_sol": r["p"], "roi": r["p"] / r["st"] * 100,
                 "gain_sol": r["g"], "loss_sol": r["ls"], "wins": r["w"] or 0, "losses": r["l"] or 0,
                 "win_rate": win_rate(r["w"], r["l"]), "sells": r["n"], "online": is_online(r["seen"])}
                for i, r in enumerate(wrows)]
        community_rows = con.execute(
            """SELECT u.username,u.display_name,u.avatar IS NOT NULL AS has_avatar,u.last_seen AS seen,
                      COUNT(DISTINCT a.achievement)+COUNT(DISTINCT c.task) AS achievements,
                      CASE WHEN u.last_active_day IN (?,?) THEN COALESCE(u.streak_days,0) ELSE 0 END AS streak_days,
                      COALESCE(u.active_seconds,0) AS active_seconds
               FROM users u LEFT JOIN achievement_unlocks a ON a.user_id=u.id
               LEFT JOIN community_tasks c ON c.user_id=u.id
               GROUP BY u.id,u.username,u.display_name,(u.avatar IS NOT NULL),u.last_seen,u.last_active_day,u.streak_days,u.active_seconds,u.created_at
               ORDER BY achievements DESC, streak_days DESC, active_seconds DESC, u.created_at ASC LIMIT ?""",
            (day_str(now), day_str(now - 86400), BOARD_SIZE)).fetchall()
        community = [{"rank":i+1,"username":r["username"],"display_name":r["display_name"] or r["username"],"avatar":avatar_ref(r["username"],r["has_avatar"]),
                      "achievements":r["achievements"],"streak_days":r["streak_days"],
                      "active_seconds":r["active_seconds"],"online":is_online(r["seen"])}
                     for i,r in enumerate(community_rows)]
        wday = con.execute("SELECT MAX(day) AS d FROM reward_settlements").fetchone()["d"]
        winners = []
        if wday:
            winners = [dict(x) for x in con.execute(
                """SELECT r.place AS rank, u.username, u.display_name, u.avatar IS NOT NULL AS has_avatar, u.last_seen AS seen, r.sol, r.profit_sol, r.claimed
                   FROM rewards r JOIN users u ON u.id = r.user_id
                   WHERE r.day=? ORDER BY r.place""", (wday,)).fetchall()]
    finally:
        con.close()
    for x in winners:
        x["online"] = is_online(x.pop("seen", 0))
        x["avatar"] = avatar_ref(x["username"],x.get("has_avatar"))
    alltime, _, _, _ = cached_background("board:all", 15, alltime_board, default=[])
    payload = dict(today=today, week=week, alltime=alltime or [],
                   winners=winners, winners_day=wday, community=community, reset_in=int(ts0 + 86400 - now),
                   reward_sol=REWARD_SOL, reward_by_place=REWARD_BY_PLACE, min_profit=MIN_REWARD_PROFIT)
    _cache_set("leaderboard:api", payload)
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


ACHIEVEMENTS = {
    "new_arrival": ("New Arrival", "Joined the terminal", "theme_slate"),
    "regular": ("Regular", "Account is 7 days old", "theme_ocean"),
    "veteran": ("Veteran", "Account is 30 days old", "theme_ember"),
    "og": ("OG", "Account is 90 days old", "theme_gold"),
    "legend": ("Legend", "Account is 180 days old", "theme_legend"),
    "streak_3": ("Getting Consistent", "3 active days in a row", "frame_spark"),
    "streak_7": ("One Week Strong", "7 active days in a row", "theme_ocean"),
    "streak_14": ("Two Week Run", "14 active days in a row", "frame_flame"),
    "streak_30": ("Monthly Regular", "30 active days in a row", "theme_ember"),
    "streak_100": ("Century Streak", "100 active days in a row", "frame_flame"),
    "first_trade": ("First Trade", "Complete your first demo trade", "frame_spark"),
    "trades_10": ("Getting Active", "Complete 10 demo trades", "theme_ocean"),
    "trades_100": ("Century", "Complete 100 demo trades", "theme_gold"),
    "first_profit": ("First Green Trade", "Close a profitable demo trade", "frame_flame"),
    "profits_10": ("Consistent Closer", "Close 10 profitable demo trades", "theme_legend"),
    "time_1h": ("One Hour In", "Spend 1 active hour in the terminal", "theme_slate"),
    "time_5h": ("Regular Screen Time", "Spend 5 active hours in the terminal", "theme_ocean"),
    "time_25h": ("Dedicated", "Spend 25 active hours in the terminal", "theme_gold"),
    "time_50h": ("Terminal Veteran", "Spend 50 active hours in the terminal", "theme_legend"),
    "exit_liquidity_champ": ("Exit Liquidity Champ", "Record 3 demo sells below entry. A tongue-in-cheek sandbox badge, not a goal to repeat.", "theme_sunset"),
    "red_candle_survivor": ("Red Candle Survivor", "Record 8 demo sells below entry. Review the replays and learn from the rough patch.", "theme_cyber"),
    "market_scout": ("Market Scout", "Complete demo trades on 5 different tokens.", "theme_mint"),
    "community_regular": ("Community Regular", "Complete all 3 optional community tasks.", "theme_violet"),
}
SOCIAL_TASKS = {"x":"Follow @KRYPTO1NG on X", "tg":"Join the trading Telegram", "share":"Share SOL Demo Terminal"}
ADS_TASKS = {"atlas_discord":"Join Atlas Discord"}
ALL_COMMUNITY_TASKS = {**SOCIAL_TASKS, **ADS_TASKS}


def ensure_owner_profile_themes(con, uid):
    """Keep the two project-owner cosmetics granted without relying on client state."""
    user = con.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
    if not user:
        return
    username = str(user["username"] or "").lower()
    now = int(time.time())
    if username == "kryptoing":
        grants = ("theme_kryptoing", "theme_atlas")
    elif username == "atlasmarketlabs":
        grants = ("theme_atlas",)
    else:
        grants = ()
    for theme in grants:
        con.execute("INSERT INTO profile_theme_unlocks(user_id,theme,granted_at) VALUES(?,?,?) "
                    "ON CONFLICT(user_id,theme) DO NOTHING", (uid, theme, now))


def ensure_prestige_theme(con, uid):
    """Grant Kryptoing Prestige after the three Support the builder tasks."""
    ensure_owner_profile_themes(con, uid)
    placeholders = ",".join("?" for _ in SOCIAL_TASKS)
    row = con.execute(
        "SELECT COUNT(DISTINCT task) AS n FROM community_tasks WHERE user_id=? AND task IN (" + placeholders + ")",
        (uid, *SOCIAL_TASKS.keys())).fetchone()
    if int(row["n"] or 0) >= len(SOCIAL_TASKS):
        con.execute("INSERT INTO profile_theme_unlocks(user_id,theme,granted_at) VALUES(?,?,?) "
                    "ON CONFLICT(user_id,theme) DO NOTHING",
                    (uid, "theme_kryptoing", int(time.time())))
    return con.execute("SELECT 1 FROM profile_theme_unlocks WHERE user_id=? AND theme=?",
                       (uid, "theme_kryptoing")).fetchone() is not None


def ensure_atlas_theme(con, uid):
    """Grant the blue Atlas theme after the Atlas Discord task."""
    ensure_owner_profile_themes(con, uid)
    row = con.execute("SELECT 1 FROM community_tasks WHERE user_id=? AND task='atlas_discord'", (uid,)).fetchone()
    if row:
        con.execute("INSERT INTO profile_theme_unlocks(user_id,theme,granted_at) VALUES(?,?,?) "
                    "ON CONFLICT(user_id,theme) DO NOTHING",
                    (uid, "theme_atlas", int(time.time())))
    return con.execute("SELECT 1 FROM profile_theme_unlocks WHERE user_id=? AND theme=?",
                       (uid, "theme_atlas")).fetchone() is not None


def refresh_achievements(con, uid):
    u = con.execute("SELECT created_at,active_seconds,streak_days,last_active_day FROM users WHERE id=?", (uid,)).fetchone()
    if not u: return
    streak_now = effective_streak(u["streak_days"], u["last_active_day"])
    age = max(0, int((time.time()-u["created_at"])/86400))
    counts = con.execute("""SELECT COUNT(*) AS n,
                           COUNT(CASE WHEN side='sell' AND pnl_sol>0 THEN 1 END) AS wins,
                           COUNT(CASE WHEN side='sell' AND pnl_sol<0 THEN 1 END) AS losses
                           FROM trades WHERE user_id=? AND side IN ('buy','sell')""", (uid,)).fetchone()
    n, wins, losses = counts["n"], counts["wins"], counts["losses"]
    distinct_tokens = con.execute("SELECT COUNT(DISTINCT ca) AS n FROM trades WHERE user_id=? AND side='buy'", (uid,)).fetchone()["n"]
    community_task_slots = ",".join("?" for _ in SOCIAL_TASKS)
    community_tasks = con.execute("SELECT COUNT(DISTINCT task) AS n FROM community_tasks WHERE user_id=? AND task IN (" + community_task_slots + ")",
                                  (uid, *SOCIAL_TASKS.keys())).fetchone()["n"]
    candidates = ["new_arrival"]
    if age >= 7: candidates.append("regular")
    if age >= 30: candidates.append("veteran")
    if age >= 90: candidates.append("og")
    if age >= 180: candidates.append("legend")
    if streak_now >= 3: candidates.append("streak_3")
    if streak_now >= 7: candidates.append("streak_7")
    if streak_now >= 14: candidates.append("streak_14")
    if streak_now >= 30: candidates.append("streak_30")
    if streak_now >= 100: candidates.append("streak_100")
    if n >= 1: candidates.append("first_trade")
    if n >= 10: candidates.append("trades_10")
    if n >= 100: candidates.append("trades_100")
    if wins >= 1: candidates.append("first_profit")
    if wins >= 10: candidates.append("profits_10")
    if losses >= 3: candidates.append("exit_liquidity_champ")
    if losses >= 8: candidates.append("red_candle_survivor")
    if distinct_tokens >= 5: candidates.append("market_scout")
    if community_tasks >= len(SOCIAL_TASKS): candidates.append("community_regular")
    for seconds, key in ((3600,"time_1h"),(18000,"time_5h"),(90000,"time_25h"),(180000,"time_50h")):
        if int(u["active_seconds"] or 0) >= seconds: candidates.append(key)
    if candidates:
        # Set notified explicitly: upgraded databases may retain a legacy DEFAULT 1
        # on this column, while fresh databases use DEFAULT 0. Newly earned badges
        # must be queued for their one-time popup in either case.
        values = ",".join("(?,?,?,0)" for _ in candidates)
        params = []
        unlocked_at = int(time.time())
        for key in candidates:
            params.extend((uid, key, unlocked_at))
        con.execute("INSERT INTO achievement_unlocks(user_id,achievement,unlocked_at,notified) VALUES " + values +
                    " ON CONFLICT(user_id,achievement) DO NOTHING", tuple(params))


def take_achievement_notices(con, uid):
    """Return pending achievement notices without consuming them prematurely.

    The browser acknowledges each popup only after it is closed. If a page
    crashes or the user navigates away, the notice remains pending for retry.
    """
    rows = con.execute("SELECT achievement,unlocked_at FROM achievement_unlocks "
                       "WHERE user_id=? AND notified=0 ORDER BY unlocked_at,achievement", (uid,)).fetchall()
    notices = []
    for row in rows:
        key = row["achievement"]
        definition = ACHIEVEMENTS.get(key, (key, "", ""))
        notices.append({"id": key, "name": definition[0], "description": definition[1],
                        "theme": definition[2], "unlocked_at": row["unlocked_at"]})
    return notices

@app.get("/api/achievements")
def api_achievements():
    uid=session.get("uid")
    if not uid: return jsonify(error="Log in first"),401
    con=db()
    try:
        refresh_achievements(con,uid)
        notices=take_achievement_notices(con,uid)
        unlocked={r["achievement"]:r["unlocked_at"] for r in con.execute("SELECT achievement,unlocked_at FROM achievement_unlocks WHERE user_id=?",(uid,)).fetchall()}
        tasks={r["task"]:r["completed_at"] for r in con.execute("SELECT task,completed_at FROM community_tasks WHERE user_id=?",(uid,)).fetchall()}
        theme_unlocked=ensure_prestige_theme(con, uid)
        atlas_theme_unlocked=ensure_atlas_theme(con, uid)
    finally: con.close()
    items=[{"id":k,"name":v[0],"description":v[1],"theme":v[2],"unlocked_at":unlocked.get(k),"unlocked":k in unlocked} for k,v in ACHIEVEMENTS.items()]
    task_items=[{"id":k,"name":v,"completed":k in tasks,"completed_at":tasks.get(k),"group":"support"} for k,v in SOCIAL_TASKS.items()]
    task_items += [{"id":k,"name":v,"completed":k in tasks,"completed_at":tasks.get(k),"group":"ads"} for k,v in ADS_TASKS.items()]
    return jsonify(achievements=items,tasks=task_items,unlocked_count=len(unlocked),new_achievements=notices,
                   theme_unlocked=theme_unlocked,atlas_theme_unlocked=atlas_theme_unlocked)


@app.post("/api/achievements/ack")
def api_ack_achievement_notices():
    uid=session.get("uid")
    if not uid: return jsonify(error="Log in first"),401
    payload=request.get_json(silent=True) or {}
    raw_ids=payload.get("ids", [])
    if not isinstance(raw_ids, list):
        return jsonify(error="Invalid achievement list"),400
    ids=[]
    for value in raw_ids[:100]:
        key=str(value)
        if key in ACHIEVEMENTS and key not in ids:
            ids.append(key)
    if not ids:
        return jsonify(ok=True,acknowledged=0)
    con=db()
    try:
        placeholders=",".join("?" for _ in ids)
        cur=con.execute("UPDATE achievement_unlocks SET notified=1 WHERE user_id=? AND notified=0 AND achievement IN ("+placeholders+")",
                        (uid,*ids))
        acknowledged=max(0,getattr(cur,"rowcount",0))
    finally: con.close()
    return jsonify(ok=True,acknowledged=acknowledged)


@app.post("/api/community-task/<task>")
def api_community_task(task):
    uid=session.get("uid")
    if not uid: return jsonify(error="Log in first"),401
    if task not in ALL_COMMUNITY_TASKS: return jsonify(error="Unknown task"),404
    # External membership is user-confirmed; these tasks do not claim API verification.
    con=db()
    try:
        before_prestige = con.execute("SELECT 1 FROM profile_theme_unlocks WHERE user_id=? AND theme='theme_kryptoing'", (uid,)).fetchone() is not None
        before_atlas = con.execute("SELECT 1 FROM profile_theme_unlocks WHERE user_id=? AND theme='theme_atlas'", (uid,)).fetchone() is not None
        cur=con.execute("INSERT INTO community_tasks(user_id,task,completed_at) VALUES(?,?,?) ON CONFLICT(user_id,task) DO NOTHING",(uid,task,int(time.time())))
        newly_earned = getattr(cur,"rowcount",0)>0
        refresh_achievements(con, uid)
        support_count = con.execute("SELECT COUNT(DISTINCT task) AS n FROM community_tasks WHERE user_id=? AND task IN (?,?,?)",
                                     (uid, *SOCIAL_TASKS.keys())).fetchone()["n"]
        theme_unlocked = ensure_prestige_theme(con, uid)
        atlas_theme_unlocked = ensure_atlas_theme(con, uid)
        acquired_theme = None
        if not before_prestige and theme_unlocked:
            acquired_theme = "theme_kryptoing"
        elif not before_atlas and atlas_theme_unlocked:
            acquired_theme = "theme_atlas"
        new_achievements = take_achievement_notices(con, uid)
    finally: con.close()
    return jsonify(ok=True,task=task,verified=(task=="share"),newly_earned=newly_earned,
                   theme_unlocked=theme_unlocked,atlas_theme_unlocked=atlas_theme_unlocked,
                   acquired_theme=acquired_theme, tasks_completed=min(support_count,len(SOCIAL_TASKS)),
                   name=ALL_COMMUNITY_TASKS[task],new_achievements=new_achievements)


@app.post("/api/activity/heartbeat")
def api_activity_heartbeat():
    uid=session.get("uid")
    if not uid: return jsonify(ok=False),401
    now=int(time.time())
    today=day_str(now)
    con=db()
    try:
        u=con.execute("SELECT last_active_day,streak_days,last_active_ping FROM users WHERE id=?",(uid,)).fetchone()
        if not u: return jsonify(ok=False),404
        last=u["last_active_day"]
        if last != today:
            yesterday=day_str(now-86400)
            streak=(int(u["streak_days"] or 0)+1) if last==yesterday else 1
            con.execute("UPDATE users SET last_active_day=?,streak_days=?,last_active_ping=? WHERE id=?",(today,streak,now,uid))
        else:
            last_ping=int(u["last_active_ping"] or 0)
            elapsed=now-last_ping
            if last_ping and elapsed>=50:
                # Server-side rate limit: at most one minute of active time per 50 seconds.
                con.execute("UPDATE users SET active_seconds=COALESCE(active_seconds,0)+?,last_active_ping=? WHERE id=?",(min(60,elapsed),now,uid))
            elif not last_ping:
                con.execute("UPDATE users SET last_active_ping=? WHERE id=?",(now,uid))
        refresh_achievements(con,uid)
        notices=take_achievement_notices(con,uid)
        celebrate=pending_celebration(con,uid)
    finally: con.close()
    return jsonify(ok=True,new_achievements=notices,celebrate=celebrate)

@app.get("/api/trader/<username>")
def api_trader(username):
    if not USER_RE.match(username):
        return jsonify(error="Trader not found"), 404
    now = int(time.time())
    ts0 = int(now // 86400 * 86400)
    con = db()
    try:
        u = con.execute("SELECT id,username,created_at,last_seen,start_sol,display_name,bio,avatar,profile_theme "
                        "FROM users WHERE username=?", (username,)).fetchone()
        if not u:
            return jsonify(error="Trader not found"), 404
        refresh_achievements(con, u["id"])
        snap = public_profile_snapshot(con, u["id"])
        s = con.execute("""SELECT SUM(CASE WHEN pnl_sol>0 THEN 1 ELSE 0 END) AS w,
                          SUM(CASE WHEN pnl_sol<0 THEN 1 ELSE 0 END) AS l,
                          COALESCE(SUM(pnl_sol),0) AS net
                   FROM trades WHERE user_id=? AND side='sell' AND pnl_sol IS NOT NULL""", (u["id"],)).fetchone()
        wins = [dict(r) for r in con.execute(
            "SELECT id,symbol,image,ca,pnl_sol,pnl_pct,entry_mcap,mcap,ts,entry_price_usd,price_usd "
            "FROM trades WHERE user_id=? AND side='sell' AND pnl_sol>0 ORDER BY pnl_sol DESC LIMIT 5",
            (u["id"],)).fetchall()]
        losses = [dict(r) for r in con.execute(
            "SELECT id,symbol,image,ca,pnl_sol,pnl_pct,entry_mcap,mcap,ts,entry_price_usd,price_usd "
            "FROM trades WHERE user_id=? AND side='sell' AND pnl_sol<0 ORDER BY pnl_sol ASC LIMIT 5",
            (u["id"],)).fetchall()]
        recent = [dict(r) for r in con.execute(
            "SELECT id,symbol,image,ca,pnl_sol,pnl_pct,entry_mcap,mcap,ts,entry_price_usd,price_usd,exit_reason "
            "FROM trades WHERE user_id=? AND side='sell' ORDER BY id DESC LIMIT 24", (u["id"],)).fetchall()]
        n = con.execute("SELECT COUNT(*) AS c FROM trades WHERE user_id=? AND side IN ('buy','sell')", (u["id"],)).fetchone()["c"]
        day = con.execute("SELECT COALESCE(SUM(pnl_sol),0) AS p FROM trades "
                          "WHERE user_id=? AND side='sell' AND ts>=?", (u["id"], ts0)).fetchone()["p"]
        won = con.execute("SELECT COUNT(*) AS c FROM rewards WHERE user_id=?", (u["id"],)).fetchone()["c"]
        curve_rows = con.execute("SELECT ts,pnl_sol FROM trades WHERE user_id=? AND side='sell' "
                                 "AND pnl_sol IS NOT NULL AND ts>=? ORDER BY ts ASC",
                                 (u["id"], now - 30 * 86400)).fetchall()
        unlocked_rows = con.execute("SELECT achievement,unlocked_at FROM achievement_unlocks WHERE user_id=? ORDER BY unlocked_at", (u["id"],)).fetchall()
        task_rows = con.execute("SELECT task,completed_at FROM community_tasks WHERE user_id=? ORDER BY completed_at", (u["id"],)).fetchall()
        streak_row = con.execute("SELECT streak_days,active_seconds,last_active_day FROM users WHERE id=?", (u["id"],)).fetchone()
    finally:
        con.close()
    w, l = (s["w"] or 0), (s["l"] or 0)
    daily = {}
    for r in curve_rows:
        key = time.strftime("%b %d", time.gmtime(r["ts"]))
        daily[key] = daily.get(key, 0.0) + float(r["pnl_sol"] or 0)
    cumulative, curve = 0.0, [{"label": "Start", "value": 0.0}]
    for label, value in daily.items():
        cumulative += value
        curve.append({"label": label, "value": round(cumulative, 8)})
    unrealized = sum(float(p["pnl_sol"]) for p in snap["positions"] if p.get("pnl_sol") is not None)
    roi = ((snap["total_sol"] / u["start_sol"] - 1) * 100) if u["start_sol"] else 0.0
    achievement_data = [{"id":r["achievement"],"name":ACHIEVEMENTS.get(r["achievement"],(r["achievement"],"",""))[0],
                         "description":ACHIEVEMENTS.get(r["achievement"],(r["achievement"],"",""))[1],
                         "theme":ACHIEVEMENTS.get(r["achievement"],(r["achievement"],"",""))[2],
                         "unlocked_at":r["unlocked_at"]} for r in unlocked_rows]
    task_data = [{"id":r["task"],"name":SOCIAL_TASKS.get(r["task"],r["task"]),"completed_at":r["completed_at"]} for r in task_rows]
    return jsonify(username=u["username"], display_name=u["display_name"] or u["username"],
                   bio=u["bio"] or "", avatar=avatar_ref(u["username"],u["avatar"]), joined=u["created_at"],
                   total_sol=snap["total_sol"], cash_sol=snap["sol"], start_sol=u["start_sol"],
                   today_profit_sol=day, trades=n, rewards=won, wins=w, losses=l,
                   win_rate=win_rate(w, l), net_sol=s["net"] or 0,
                   unrealized_sol=unrealized, roi_pct=roi,
                   valuation_pending=snap["valuation_pending"],
                   valuation_complete=snap.get("valuation_complete", True),
                   unpriced_positions=snap.get("unpriced_positions", 0),
                   positions=snap["positions"], top_wins=wins, top_losses=losses,
                   recent_trades=recent, equity_curve=curve,
                   online=is_online(u["last_seen"]), last_seen=u["last_seen"], achievements=achievement_data,
                   community_badges=task_data, streak_days=effective_streak(streak_row["streak_days"], streak_row["last_active_day"]),
                   active_seconds=streak_row["active_seconds"], profile_theme=u["profile_theme"] or "theme_slate")


@app.get("/api/profile/me")
def api_profile_me():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        refresh_achievements(con, uid)
        ensure_prestige_theme(con, uid)
        ensure_atlas_theme(con, uid)
        u = con.execute("SELECT username,display_name,bio,avatar,profile_theme FROM users WHERE id=?", (uid,)).fetchone()
        unlocked = [r["achievement"] for r in con.execute("SELECT achievement FROM achievement_unlocks WHERE user_id=?", (uid,)).fetchall()]
        theme_grants = {r["theme"] for r in con.execute("SELECT theme FROM profile_theme_unlocks WHERE user_id=?", (uid,)).fetchall()}
    finally:
        con.close()
    if not u:
        return jsonify(error="Account not found"), 404
    available = sorted({ACHIEVEMENTS[k][2] for k in unlocked if k in ACHIEVEMENTS and ACHIEVEMENTS[k][2].startswith("theme_")} | {"theme_slate"} | theme_grants)
    return jsonify(username=u["username"], display_name=u["display_name"] or u["username"],
                   bio=u["bio"] or "", avatar=u["avatar"], profile_theme=u["profile_theme"] or "theme_slate",
                   available_themes=available)


@app.get("/api/avatar/<username>")
def api_avatar(username):
    if not USER_RE.match(username):
        abort(404)
    con = db()
    try:
        row = con.execute("SELECT avatar FROM users WHERE username=?", (username,)).fetchone()
    finally:
        con.close()
    avatar = row["avatar"] if row else None
    match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", avatar or "")
    if not match:
        abort(404)
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError):
        abort(404)
    response = Response(raw, mimetype="image/" + match.group(1))
    response.headers["Cache-Control"] = "public, max-age=60"
    return response


@app.post("/api/profile/me")
def api_profile_save():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    d = request.get_json(silent=True) or {}
    display_name = str(d.get("display_name", "")).strip()[:32]
    bio = str(d.get("bio", "")).strip()[:180]
    avatar = d.get("avatar")
    profile_theme = str(d.get("profile_theme", "theme_slate"))[:32]
    if not display_name:
        return jsonify(error="Display name can't be empty"), 400
    if avatar is not None:
        if avatar == "":
            avatar = None
        elif not isinstance(avatar, str) or len(avatar) > 190000:
            return jsonify(error="Avatar is too large. Try a smaller image."), 413
        else:
            match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", avatar)
            if not match:
                return jsonify(error="Use a PNG, JPG or WebP image"), 400
            try:
                raw = base64.b64decode(match.group(2), validate=True)
            except (binascii.Error, ValueError):
                return jsonify(error="Invalid image data"), 400
            if not raw or len(raw) > 140000:
                return jsonify(error="Avatar must be under 140 KB"), 413
    con = db()
    try:
        ensure_prestige_theme(con, uid)
        ensure_atlas_theme(con, uid)
        unlocked = [r["achievement"] for r in con.execute("SELECT achievement FROM achievement_unlocks WHERE user_id=?", (uid,)).fetchall()]
        theme_grants = {r["theme"] for r in con.execute("SELECT theme FROM profile_theme_unlocks WHERE user_id=?", (uid,)).fetchall()}
        allowed = {"theme_slate"} | {ACHIEVEMENTS[k][2] for k in unlocked if k in ACHIEVEMENTS and ACHIEVEMENTS[k][2].startswith("theme_")} | theme_grants
        if profile_theme not in allowed:
            return jsonify(error="That profile theme is still locked"), 403
        if avatar is None and "avatar" not in d:
            con.execute("UPDATE users SET display_name=?,bio=?,profile_theme=? WHERE id=?", (display_name, bio, profile_theme, uid))
        else:
            con.execute("UPDATE users SET display_name=?,bio=?,avatar=?,profile_theme=? WHERE id=?",
                        (display_name, bio, avatar, profile_theme, uid))
        uname = con.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()["username"]
    finally:
        con.close()
    invalidate_public_cache()
    return jsonify(ok=True, display_name=display_name, bio=bio, avatar=avatar_ref(uname,avatar), profile_theme=profile_theme)


@app.get("/api/replay/<int:trade_id>")
def api_replay(trade_id):
    con = db()
    try:
        t = con.execute("""SELECT t.*,u.username,u.display_name,u.avatar FROM trades t
                           JOIN users u ON u.id=t.user_id WHERE t.id=?""", (trade_id,)).fetchone()
        if t and t["side"] == "sell":
            history = con.execute("""SELECT id,side,tokens,price_usd,sol,pnl_sol,pnl_pct,ts,
                                     mcap,entry_mcap,entry_price_usd,exit_reason
                                     FROM trades WHERE user_id=? AND ca=? ORDER BY id""",
                                  (t["user_id"], t["ca"])).fetchall()
        else:
            history = []
    finally:
        con.close()
    if not t or t["side"] != "sell":
        return jsonify(error="Closed trade replay not found"), 404

    # Reconstruct the full position cycle containing this sell. A replay opened
    # from any partial sell therefore includes the original buy and every later
    # partial/final exit, using the exact fills stored by the simulator.
    target_index = next((i for i, row in enumerate(history) if row["id"] == t["id"]), None)
    if target_index is None:
        return jsonify(error="Trade history is unavailable"), 404
    held = 0.0
    cycle_start = None
    selected_start = None
    selected_held_after = 0.0
    for i, row in enumerate(history[:target_index + 1]):
        amount = max(0.0, float(row["tokens"] or 0))
        if row["side"] == "buy":
            if held <= 1e-9:
                cycle_start = i
            held += amount
        else:
            if i == target_index:
                selected_start = cycle_start
            held = max(0.0, held - amount)
            if held <= max(1e-8, amount * 1e-8):
                held = 0.0
                cycle_start = None
        if i == target_index:
            selected_held_after = held

    if selected_start is None:
        # Older accounts can have sells without the corresponding retained buy.
        selected_start = target_index
    end_index = target_index
    held = selected_held_after
    closed = held <= 1e-9
    if not closed:
        for i in range(target_index + 1, len(history)):
            row = history[i]
            amount = max(0.0, float(row["tokens"] or 0))
            if row["side"] == "buy":
                held += amount
            else:
                held = max(0.0, held - amount)
                if held <= max(1e-8, amount * 1e-8):
                    held = 0.0
            end_index = i
            if held <= 1e-9:
                closed = True
                break

    cycle = history[selected_start:end_index + 1]
    fills = []
    held = 0.0
    total_bought = total_sold = total_pnl = sold_cost = 0.0
    entry_value = entry_tokens = 0.0
    for row in cycle:
        side = row["side"]
        amount = max(0.0, float(row["tokens"] or 0))
        price = float(row["price_usd"] or 0)
        before = held
        if side == "buy":
            held += amount
            total_bought += amount
            if price > 0:
                entry_value += amount * price
                entry_tokens += amount
            sold_pct = None
        else:
            sold_pct = min(100.0, (amount / before * 100.0)) if before > 0 else None
            held = max(0.0, held - amount)
            total_sold += amount
            if row["pnl_sol"] is not None:
                total_pnl += float(row["pnl_sol"] or 0)
            if row["pnl_pct"] is not None and row["pnl_pct"] > -99.9:
                cost = float(row["sol"] or 0) / (1 + float(row["pnl_pct"]) / 100.0)
                if math.isfinite(cost) and cost > 0:
                    sold_cost += cost
            else:
                fill_entry = float(row["entry_price_usd"] or 0)
                if fill_entry > 0:
                    sold_cost += amount * fill_entry
        fills.append({"id": row["id"], "side": side, "tokens": amount,
                      "price_usd": price, "sol": row["sol"], "pnl_sol": row["pnl_sol"],
                      "pnl_pct": row["pnl_pct"], "ts": row["ts"],
                      "sold_pct": sold_pct, "held_after": held, "mcap": row["mcap"]})

    buys = [fill for fill in fills if fill["side"] == "buy"]
    sells = [fill for fill in fills if fill["side"] == "sell"]
    entry = entry_value / entry_tokens if entry_tokens > 0 else None
    exit_price = sells[-1]["price_usd"] if sells else t["price_usd"]
    if not entry and sells:
        fallback = next((float(row["entry_price_usd"]) for row in cycle
                         if row["side"] == "sell" and row["entry_price_usd"]), None)
        entry = fallback
    if not entry and t["price_usd"] and t["pnl_pct"] is not None and t["pnl_pct"] > -99.9:
        entry = t["price_usd"] / (1 + t["pnl_pct"] / 100.0)
    start_ts = int(fills[0]["ts"] if fills else t["ts"])
    end_ts = int(fills[-1]["ts"] if fills else t["ts"])

    # Use actual GeckoTerminal OHLC bars over the recorded position lifetime.
    # Adaptive resolution keeps long holds readable while staying within the
    # public endpoint's per-request candle limit.
    bars = []
    pair = None
    bar_seconds = None
    market_history_pending = False
    try:
        token, token_loading, token_cached, _ = cached_background(
            "tok:" + t["ca"], 2.2, lambda: get_token(t["ca"]), default=None, empty_ttl=2.2)
        pair = token.get("pair") if token else None
        market_history_pending = bool(token_loading and not token_cached)
        if pair:
            span = max(1, end_ts - start_ts)
            if span <= 12 * 3600:
                unit, aggregate, bucket = "minute", 1, 60
            elif span <= 3 * 86400:
                unit, aggregate, bucket = "minute", 5, 300
            elif span <= 9 * 86400:
                unit, aggregate, bucket = "minute", 15, 900
            elif span <= 40 * 86400:
                unit, aggregate, bucket = "hour", 1, 3600
            elif span <= 160 * 86400:
                unit, aggregate, bucket = "hour", 4, 14400
            else:
                unit, aggregate, bucket = "day", 1, 86400
            bar_seconds = bucket
            key = "replayohlc:%s:%s:%s:%s:%s" % (pair, unit, aggregate, start_ts, end_ts)
            def load_replay_bars():
                response = http_session().get(
                    "https://api.geckoterminal.com/api/v2/networks/solana/pools/%s/ohlcv/%s" % (pair, unit),
                    params={"aggregate": aggregate, "limit": 1000, "currency": "usd",
                            "before_timestamp": end_ts + 1},
                    headers={"Accept": "application/json", "User-Agent": "sol-demo/1.0"}, timeout=5)
                response.raise_for_status()
                raw = response.json().get("data", {}).get("attributes", {}).get("ohlcv_list", [])
                return sorted(({"t": int(c[0]), "o": float(c[1]), "h": float(c[2]),
                                "l": float(c[3]), "c": float(c[4])} for c in raw),
                              key=lambda bar: bar["t"])
            bars, bars_loading, bars_cached, _ = cached_background(
                key, 300, load_replay_bars, default=[], empty_ttl=10)
            market_history_pending = market_history_pending or bool(bars_loading and not bars)
            bars = [bar for bar in bars if start_ts <= bar["t"] <= end_ts]
    except Exception:
        bars = []

    realized_pct = (total_pnl / sold_cost * 100.0) if sold_cost > 0 else None
    selected_fill = next((fill for fill in sells if fill["id"] == t["id"]), None)
    history_complete = bool(bars and bar_seconds
                            and bars[0]["t"] - start_ts <= bar_seconds * 2
                            and end_ts - bars[-1]["t"] <= bar_seconds * 2)
    disclaimer = ("Real pool OHLC history with recorded simulated fills." if history_complete else
                  "Partial market candle history with recorded fills." if bars else
                  "Market candle history is unavailable for this time range; the chart uses recorded fill prices only.")
    if not closed:
        disclaimer += " This position still had tokens open at the end of recorded activity."
    return jsonify(id=t["id"], username=t["username"], display_name=t["display_name"] or t["username"],
                   avatar=avatar_ref(t["username"],t["avatar"]), symbol=t["symbol"], image=t["image"], ca=t["ca"],
                   tokens=total_sold or t["tokens"], entry_price_usd=entry,
                   exit_price_usd=exit_price, entry_mcap=(buys[0].get("mcap") if buys else t["entry_mcap"]),
                   exit_mcap=(cycle[-1]["mcap"] if cycle else t["mcap"]),
                   pnl_sol=total_pnl if sells else t["pnl_sol"], pnl_pct=realized_pct,
                   sol=sum(float(fill["sol"] or 0) for fill in sells), ts=end_ts,
                   entry_estimated=not bool(entry_value),
                   exit_reason=((cycle[-1]["exit_reason"] or "Manual close") if closed and cycle and cycle[-1]["side"] == "sell"
                                else "Position still open"),
                   fills=fills, selected_fill_id=t["id"], selected_fill=selected_fill,
                   candles=bars, bar_seconds=bar_seconds, market_history=bool(bars),
                   market_history_complete=history_complete, market_history_pending=market_history_pending,
                   closed=closed,
                   disclaimer=disclaimer)


@app.get("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    users = []
    if q and len(q) <= 32 and not CA_RE.match(q):
        like = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        prefix, contains = like + "%", "%" + like + "%"
        con = db()
        try:
            def find_matches(pattern):
                return con.execute(
                    """SELECT username,display_name,avatar IS NOT NULL AS has_avatar,last_seen FROM users
                       WHERE LOWER(username) LIKE LOWER(?) ESCAPE '\\'
                          OR LOWER(COALESCE(display_name,'')) LIKE LOWER(?) ESCAPE '\\'
                       ORDER BY CASE WHEN LOWER(username)=LOWER(?) THEN 0
                                     WHEN LOWER(COALESCE(display_name,''))=LOWER(?) THEN 1
                                     ELSE 2 END,
                                LENGTH(username),LOWER(username) LIMIT 8""",
                    (pattern, pattern, q, q)).fetchall()
            rows = find_matches(prefix)
            # Substring scanning is only used when no username/display-name
            # begins with the typed text; the common type-ahead path stays small.
            if not rows:
                rows = find_matches(contains)
        finally:
            con.close()
        users = [{"username": r["username"], "display_name": r["display_name"] or r["username"],
                  "avatar": avatar_ref(r["username"],r["has_avatar"]), "online": is_online(r["last_seen"])} for r in rows]
    return jsonify(users=users, is_ca=bool(CA_RE.match(q)))


@app.post("/api/tip")
def api_tip():
    """Transfer simulated demo SOL; USD input is converted at the server quote."""
    sender_id = session.get("uid")
    if not sender_id:
        return jsonify(error="Log in first"), 401
    data = request.get_json(silent=True) or {}
    recipient_name = str(data.get("recipient", "")).strip()
    request_id = str(data.get("request_id", "")).strip()
    currency = str(data.get("currency", "sol")).strip().lower()
    if currency not in ("sol", "usd"):
        return jsonify(error="Choose SOL or USD"), 400
    if not USER_RE.fullmatch(recipient_name):
        return jsonify(error="Enter a valid username"), 400
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", request_id):
        return jsonify(error="Please retry the tip"), 400

    raw_amount = data.get("amount", data.get("amount_sol"))
    if isinstance(raw_amount, bool):
        return jsonify(error="Enter a valid tip amount"), 400
    try:
        amount_input = float(raw_amount)
    except (TypeError, ValueError):
        return jsonify(error="Enter a valid tip amount"), 400
    if not math.isfinite(amount_input) or amount_input <= 0:
        return jsonify(error="Enter a valid tip amount"), 400

    note = str(data.get("note", "") or "").replace("\r\n", "\n").replace("\r", "\n")
    note = "".join(ch for ch in note if ch.isprintable() or ch in "\n\t").strip()
    if len(note) > 180:
        return jsonify(error="Notes must be 180 characters or fewer"), 400

    # A $0.10 simulated service fee is charged on every demo tip. A usable SOL/USD
    # quote is required so both SOL and USD inputs debit the same fee value.
    try:
        quote = fresh_sol_usd_price()
    except Exception:
        quote = 0.0
    try:
        quote = float(quote)
    except (TypeError, ValueError):
        quote = 0.0
    if not math.isfinite(quote) or quote <= 0:
        return jsonify(error="A current SOL/USD quote is unavailable. Please try again shortly."), 503
    fee_usd = 0.10
    fee_sol = fee_usd / quote
    if currency == "usd":
        amount = round(amount_input / quote, 6)
    else:
        amount = round(amount_input, 6)
    if not math.isfinite(amount) or amount < 0.001 or amount > 100000:
        return jsonify(error="Tips must be at least 0.001 demo SOL and no more than 100,000 demo SOL"), 400
    amount_usd = round(amount * quote, 2) if quote > 0 else None

    con = db()
    try:
        con.execute("BEGIN" if isinstance(con, PostgresConnection) else "BEGIN IMMEDIATE")
        reference = "tip:" + request_id
        # Idempotent replay returns the original transfer, including its note and
        # quote, instead of applying changed retry form values a second time.
        previous = con.execute("SELECT id,sol,symbol,sol_price,note,fee_usd,fee_sol FROM trades WHERE user_id=? AND ca=? AND side='tip_sent' LIMIT 1",
                               (sender_id, reference)).fetchone()
        if previous:
            sender = con.execute("SELECT sol FROM users WHERE id=?", (sender_id,)).fetchone()
            con.execute("COMMIT")
            old_sol = float(previous["sol"] or 0)
            old_quote = float(previous["sol_price"] or 0)
            return jsonify(ok=True, already_processed=True, balance_sol=sender["sol"],
                           amount_sol=old_sol, amount_usd=(round(old_sol * old_quote, 2) if old_quote > 0 else None),
                           sol_price=old_quote, note=previous["note"] or "",
                           fee_usd=float(previous["fee_usd"] or 0), fee_sol=float(previous["fee_sol"] or 0),
                           total_debit_sol=old_sol+float(previous["fee_sol"] or 0),
                           recipient=str(previous["symbol"] or "@trader").lstrip("@"))

        recipient = con.execute("SELECT id,username FROM users WHERE LOWER(username)=LOWER(?)",
                                (recipient_name,)).fetchone()
        if not recipient:
            con.execute("ROLLBACK")
            return jsonify(error="That user could not be found"), 404
        if int(recipient["id"]) == int(sender_id):
            con.execute("ROLLBACK")
            return jsonify(error="You can't tip your own account"), 400

        id_sql = "SELECT id,username,sol FROM users WHERE id IN (?,?) ORDER BY id"
        if isinstance(con, PostgresConnection):
            id_sql += " FOR UPDATE"
        accounts = con.execute(id_sql, (sender_id, recipient["id"])).fetchall()
        # Re-check after row locks so simultaneous retries cannot double debit.
        previous = con.execute("SELECT id,sol,symbol,sol_price,note,fee_usd,fee_sol FROM trades WHERE user_id=? AND ca=? AND side='tip_sent' LIMIT 1",
                               (sender_id, reference)).fetchone()
        if previous:
            sender_after_retry = con.execute("SELECT sol FROM users WHERE id=?", (sender_id,)).fetchone()
            con.execute("COMMIT")
            old_sol = float(previous["sol"] or 0)
            old_quote = float(previous["sol_price"] or 0)
            return jsonify(ok=True, already_processed=True, balance_sol=sender_after_retry["sol"],
                           amount_sol=old_sol, amount_usd=(round(old_sol * old_quote, 2) if old_quote > 0 else None),
                           sol_price=old_quote, note=previous["note"] or "",
                           fee_usd=float(previous["fee_usd"] or 0), fee_sol=float(previous["fee_sol"] or 0),
                           total_debit_sol=old_sol+float(previous["fee_sol"] or 0),
                           recipient=str(previous["symbol"] or "@trader").lstrip("@"))
        account_by_id = {int(row["id"]): row for row in accounts}
        sender = account_by_id.get(int(sender_id))
        receiver = account_by_id.get(int(recipient["id"]))
        if not sender or not receiver:
            con.execute("ROLLBACK")
            return jsonify(error="One of these accounts no longer exists"), 404
        balance = float(sender["sol"] or 0)
        total_debit = amount + fee_sol
        if total_debit > balance + 1e-9:
            con.execute("ROLLBACK")
            return jsonify(error="Not enough demo SOL for this tip plus the $0.10 simulated fee", balance_sol=balance), 400
        now = int(time.time())
        adjust_user_balance(con, sender_id, -Decimal(str(total_debit)))
        adjust_user_balance(con, recipient["id"], Decimal(str(amount)))
        con.execute("""INSERT INTO trades(user_id,ca,symbol,image,side,tokens,price_usd,sol,sol_price,
                       pnl_sol,pnl_pct,ts,note,fee_usd,fee_sol) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (sender_id, reference, "@" + receiver["username"], None, "tip_sent",
                     amount, 0.0, amount, quote, None, None, now, note, fee_usd, fee_sol))
        receiver_trade = con.execute("""INSERT INTO trades(user_id,ca,symbol,image,side,tokens,price_usd,sol,sol_price,
                       pnl_sol,pnl_pct,ts,note,fee_usd,fee_sol) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                    (receiver["id"], reference, "@" + sender["username"], None, "tip_received",
                     amount, 0.0, amount, quote, None, None, now, note, 0.0, 0.0)).fetchone()
        con.execute("""INSERT INTO tip_notifications(user_id,sender_username,amount_sol,created_at,source_trade_id,note,sol_price)
                       VALUES(?,?,?,?,?,?,?)""",
                    (receiver["id"], sender["username"], amount, now, receiver_trade["id"], note, quote))
        new_balance = con.execute("SELECT sol FROM users WHERE id=?", (sender_id,)).fetchone()["sol"]
        con.execute("COMMIT")
    except Exception:
        try: con.execute("ROLLBACK")
        except Exception: pass
        raise
    finally:
        con.close()
    invalidate_public_cache()
    return jsonify(ok=True, already_processed=False, balance_sol=new_balance,
                   amount_sol=amount, amount_usd=amount_usd, sol_price=quote,
                   fee_usd=fee_usd, fee_sol=fee_sol, total_debit_sol=total_debit,
                   note=note, currency=currency, recipient=receiver["username"])


# ---------- Sound preferences (per user, stored on the users table) ----------
def parse_sound_prefs(raw):
    """Return the complete sound preference map; missing/invalid data means 'all enabled'."""
    prefs = dict(SOUND_DEFAULTS)
    if raw:
        try:
            stored = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        except (TypeError, ValueError):
            stored = None
        if isinstance(stored, dict):
            for key in prefs:
                if isinstance(stored.get(key), bool):
                    prefs[key] = stored[key]
    return prefs


def parse_sound_update(value):
    """Validate a partial {key: bool} update. Returns (updates, error_message)."""
    if not isinstance(value, dict) or not value:
        return None, "Send the sound switches you want to change"
    updates = {}
    for key, raw in value.items():
        if key not in SOUND_DEFAULTS:
            return None, "Unknown sound setting"
        if isinstance(raw, bool):
            updates[key] = raw
        elif raw in (0, 1) and not isinstance(raw, bool):
            updates[key] = bool(raw)
        elif isinstance(raw, str) and raw.strip().lower() in ("true", "false", "on", "off", "1", "0"):
            updates[key] = raw.strip().lower() in ("true", "on", "1")
        else:
            return None, "Invalid value for a sound setting"
    return updates, None


def loss_blocks_sell(price_usd, cost_usd, tokens):
    """True when selling at price_usd would be at least SELL_LOSS_BLOCK_PCT below the average entry."""
    try:
        price, cost, qty = Decimal(str(price_usd)), Decimal(str(cost_usd)), Decimal(str(tokens))
    except (InvalidOperation, ValueError):
        return False
    if not (price.is_finite() and cost.is_finite() and qty.is_finite()) or qty <= 0 or cost <= 0 or price < 0:
        return False
    entry = cost / qty
    return price <= entry * (Decimal(100) - Decimal(str(SELL_LOSS_BLOCK_PCT))) / Decimal(100)


@app.context_processor
def _inject_sell_lock():
    return {"sell_block_pct": SELL_LOSS_BLOCK_PCT}


# ---------- Token cleanup (paper-trading only: removes simulated holdings) ----------
_cleanup_inflight = set()
_cleanup_inflight_lock = threading.Lock()
CLEANUP_REASON_LABELS = {
    "no_pool": "No trading pool found",
    "drained_liquidity": "Liquidity drained",
    "down_loss": "Down %.0f%%+" % SELL_LOSS_BLOCK_PCT,
}


def _pool_liquidity_raw(pool):
    """Reported pool liquidity in USD. 0 is a real reading; None means the provider omitted it."""
    if not isinstance(pool, dict):
        return None
    value = _number(pool.get("liquidity_usd"))
    if value is None:
        liquidity = pool.get("liquidity")
        value = _number(liquidity.get("usd")) if isinstance(liquidity, dict) else None
    return value


def cleanup_assess_token(ca, position=None):
    """Classify one held mint from live pool data (and, with a position, its loss from entry).

    state is 'dead' only when the provider answered and the token has no
    indexed pool, or even its deepest pool is below the dead-liquidity floor.
    Anything the provider could not answer is 'unverified' and is never
    eligible, so an outage cannot wipe a healthy holding.
    """
    try:
        pools = _paprika_pools_for_token(ca)
    except Exception as exc:
        app.logger.info("Cleanup check could not read pools for %s: %s", ca, exc)
        return {"ca": ca, "state": "unverified", "reason": "provider_unavailable",
                "label": "Couldn't verify right now", "liquidity_usd": None}
    if not isinstance(pools, list):
        return {"ca": ca, "state": "unverified", "reason": "provider_unavailable",
                "label": "Couldn't verify right now", "liquidity_usd": None}
    if not pools:
        return {"ca": ca, "state": "dead", "reason": "no_pool",
                "label": CLEANUP_REASON_LABELS["no_pool"], "liquidity_usd": 0.0}
    readings = [x for x in (_pool_liquidity_raw(p) for p in pools) if x is not None]
    if not readings:
        return {"ca": ca, "state": "unverified", "reason": "liquidity_unreported",
                "label": "Liquidity not reported", "liquidity_usd": None}
    best = max(readings)
    if best < CLEANUP_DEAD_LIQUIDITY_USD:
        return {"ca": ca, "state": "dead", "reason": "drained_liquidity",
                "label": CLEANUP_REASON_LABELS["drained_liquidity"], "liquidity_usd": best}
    if position is not None:
        # Healthy pool, but is the position down 95%+? That makes it Clean Up only. A price that is
        # missing or stale never makes a token eligible.
        try:
            mark = (get_prices([ca]) or {}).get(ca)
        except Exception as exc:
            app.logger.info("Cleanup loss check could not price %s: %s", ca, exc)
            mark = None
        price = _number(mark.get("price")) if isinstance(mark, dict) else None
        if (isinstance(mark, dict) and not mark.get("quote_stale") and price is not None and price > 0
                and loss_blocks_sell(price, position["cost_usd"], position["tokens"])):
            return {"ca": ca, "state": "dead", "reason": "down_loss",
                    "label": CLEANUP_REASON_LABELS["down_loss"], "liquidity_usd": best}
    return {"ca": ca, "state": "sellable", "reason": None, "label": "Still tradable",
            "liquidity_usd": best}


def cleanup_assess_many(cas, positions=None):
    cas = list(dict.fromkeys(cas))
    if not cas:
        return {}
    positions = positions or {}
    if len(cas) == 1:
        return {cas[0]: cleanup_assess_token(cas[0], positions.get(cas[0]))}
    with ThreadPoolExecutor(max_workers=min(4, len(cas)), thread_name_prefix="cleanup-check") as pool:
        return dict(zip(cas, pool.map(lambda c: cleanup_assess_token(c, positions.get(c)), cas)))


def _cleanup_fee_quote():
    """Authoritative $1 -> demo SOL conversion from the server's SOL/USD reference."""
    try:
        quote = Decimal(str(fresh_sol_usd_price()))
    except Exception:
        return None, None
    if not quote.is_finite() or quote <= 0:
        return None, None
    fee_sol = (CLEANUP_FEE_USD / quote).quantize(Decimal("0.000000001"), rounding=ROUND_UP)
    return quote, fee_sol


def _cleanup_batch_payload(con, batch, user_row=None):
    items = con.execute("SELECT ca,symbol,name,tokens_exact,cost_sol,cost_usd,reason,liquidity_usd "
                        "FROM cleanup_items WHERE batch_id=? ORDER BY id", (batch["id"],)).fetchall()
    user = user_row or con.execute("SELECT sol,sol_exact FROM users WHERE id=?", (batch["user_id"],)).fetchone()
    return {
        "ok": True, "batch_id": int(batch["id"]), "count": int(batch["token_count"]),
        "cleaned": [{"ca": i["ca"], "symbol": i["symbol"], "name": i["name"], "reason": i["reason"],
                     "tokens_exact": i["tokens_exact"], "cost_usd": i["cost_usd"]} for i in items],
        "fee_usd": float(batch["fee_usd"]), "fee_sol": float(batch["fee_sol"]),
        "sol_usd": float(batch["sol_usd"]), "ts": int(batch["created_at"]),
        "balance_sol": user["sol"] if user else 0,
        "balance_sol_exact": user["sol_exact"] if user else "0",
    }


@app.get("/api/cleanup/eligible")
def api_cleanup_eligible():
    """List the signed-in user's holdings that are verifiably rugged/dead/unsellable."""
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        user = con.execute("SELECT sol,sol_exact FROM users WHERE id=?", (uid,)).fetchone()
        rows = con.execute("SELECT * FROM positions WHERE user_id=? AND tokens>0 ORDER BY ca", (uid,)).fetchall()
    finally:
        con.close()
    assessments = cleanup_assess_many([r["ca"] for r in rows if CA_RE.match(str(r["ca"]))],
                                      {r["ca"]: r for r in rows})
    eligible, healthy, unverified = [], 0, 0
    for r in rows:
        a = assessments.get(r["ca"])
        if not a or a["state"] == "unverified":
            unverified += 1
        elif a["state"] == "sellable":
            healthy += 1
        else:
            eligible.append({
                "ca": r["ca"], "symbol": r["symbol"] or "?", "name": r["name"] or "",
                "image": r["image"], "tokens": r["tokens"],
                "tokens_exact": r["tokens_exact"] if "tokens_exact" in r.keys() else None,
                "cost_sol": r["cost_sol"], "cost_usd": r["cost_usd"],
                "reason": a["reason"], "reason_label": a["label"], "liquidity_usd": a["liquidity_usd"],
            })
    quote, fee_sol = _cleanup_fee_quote()
    response = jsonify(eligible=eligible, checked=len(rows), healthy=healthy, unverified=unverified,
                       fee_usd=float(CLEANUP_FEE_USD), fee_sol=float(fee_sol) if fee_sol else None,
                       sol_usd=float(quote) if quote else None, max_tokens=CLEANUP_MAX_TOKENS,
                       dead_liquidity_usd=CLEANUP_DEAD_LIQUIDITY_USD, loss_block_pct=SELL_LOSS_BLOCK_PCT,
                       balance_sol=user["sol"] if user else 0)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.post("/api/cleanup")
def api_cleanup():
    """Remove selected dead holdings for ONE flat $1 demo fee, atomically and idempotently."""
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    data = request.get_json(silent=True) or {}
    key = str(data.get("idempotency_key") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,96}", key):
        return jsonify(error="Please retry the cleanup", code="bad_request"), 400
    raw_cas = data.get("cas")
    if not isinstance(raw_cas, list) or not raw_cas or not all(isinstance(c, str) for c in raw_cas):
        return jsonify(error="Select at least one token to clean up", code="bad_request"), 400
    cas = list(dict.fromkeys(c.strip() for c in raw_cas))
    if len(cas) > CLEANUP_MAX_TOKENS:
        return jsonify(error="You can clean up at most %d tokens at a time" % CLEANUP_MAX_TOKENS,
                       code="too_many"), 400
    if not all(CA_RE.match(c) for c in cas):
        return jsonify(error="One of the selected tokens is invalid", code="bad_request"), 400

    with _cleanup_inflight_lock:
        if uid in _cleanup_inflight:
            return jsonify(error="A cleanup is already in progress", code="in_progress"), 409
        _cleanup_inflight.add(uid)
    try:
        con = db()
        try:
            # Replay of an already-recorded batch: return it, charge nothing more.
            prior = con.execute("SELECT * FROM cleanup_batches WHERE user_id=? AND idempotency_key=?",
                                (uid, key)).fetchone()
            if prior:
                payload = _cleanup_batch_payload(con, prior)
                payload["already_processed"] = True
                return jsonify(payload)
            owned = con.execute("SELECT * FROM positions WHERE user_id=? AND tokens>0 AND ca IN (%s)"
                                % ",".join("?" * len(cas)), [uid] + cas).fetchall()
        finally:
            con.close()
        owned_by_ca = {r["ca"]: r for r in owned}
        missing = [c for c in cas if c not in owned_by_ca]
        if missing:
            return jsonify(error="Some selected tokens are no longer in your portfolio. Nothing was charged.",
                           code="not_owned", missing=missing), 409

        # Eligibility is decided here, from provider data, never from the browser.
        assessments = cleanup_assess_many(cas, owned_by_ca)
        unverified = [c for c in cas if assessments[c]["state"] == "unverified"]
        if unverified:
            names = ", ".join(str(owned_by_ca[c]["symbol"] or c[:6]) for c in unverified[:5])
            return jsonify(error="Couldn't verify %s right now, so nothing was cleaned up or charged. Try again shortly." % names,
                           code="unverified", tokens=unverified), 409
        blocked = [c for c in cas if assessments[c]["state"] != "dead"]
        if blocked:
            names = ", ".join(str(owned_by_ca[c]["symbol"] or c[:6]) for c in blocked[:5])
            return jsonify(error="%s can still be traded, so it isn't eligible for cleanup. Nothing was charged." % names,
                           code="not_eligible", tokens=blocked), 409

        quote, fee_sol = _cleanup_fee_quote()
        if not quote:
            return jsonify(error="A current SOL/USD quote is unavailable, so the $1 fee can't be converted yet. Nothing was charged. Try again shortly.",
                           code="no_quote"), 503

        con = db()
        try:
            con.execute("BEGIN" if isinstance(con, PostgresConnection) else "BEGIN IMMEDIATE")
            user_sql = "SELECT sol,sol_exact FROM users WHERE id=?"
            if isinstance(con, PostgresConnection):
                user_sql += " FOR UPDATE"
            user = con.execute(user_sql, (uid,)).fetchone()
            if not user:
                con.execute("ROLLBACK")
                session.clear()
                return jsonify(error="Account not found. Log in again."), 401
            prior = con.execute("SELECT * FROM cleanup_batches WHERE user_id=? AND idempotency_key=?",
                                (uid, key)).fetchone()
            if prior:
                payload = _cleanup_batch_payload(con, prior, user)
                con.execute("COMMIT")
                payload["already_processed"] = True
                return jsonify(payload)
            pos_sql = ("SELECT * FROM positions WHERE user_id=? AND tokens>0 AND ca IN (%s)"
                       % ",".join("?" * len(cas)))
            if isinstance(con, PostgresConnection):
                pos_sql += " FOR UPDATE"
            locked = {r["ca"]: r for r in con.execute(pos_sql, [uid] + cas).fetchall()}
            if len(locked) != len(cas):
                con.execute("ROLLBACK")
                return jsonify(error="Some selected tokens are no longer in your portfolio. Nothing was charged.",
                               code="not_owned"), 409
            balance = decimal_from_row(user, "sol_exact", "sol")
            if balance < fee_sol:
                con.execute("ROLLBACK")
                return jsonify(error="Not enough demo SOL for the $1.00 cleanup fee (about %s SOL). Nothing was charged."
                                     % format(fee_sol.quantize(Decimal("0.0001"), rounding=ROUND_UP), "f"),
                               code="insufficient_balance", balance_sol=float(balance),
                               fee_sol=float(fee_sol), fee_usd=float(CLEANUP_FEE_USD)), 402
            now = int(time.time())
            batch = con.execute(
                "INSERT INTO cleanup_batches(user_id,idempotency_key,token_count,fee_usd,fee_sol,fee_sol_exact,sol_usd,created_at) "
                "VALUES(?,?,?,?,?,?,?,?) RETURNING id",
                (uid, key, len(cas), float(CLEANUP_FEE_USD), float(fee_sol), format(fee_sol, "f"),
                 float(quote), now)).fetchone()
            batch_id = int(batch["id"])
            for ca in cas:
                p, a = locked[ca], assessments[ca]
                exact = p["tokens_exact"] if "tokens_exact" in p.keys() and p["tokens_exact"] else str(p["tokens"])
                con.execute("INSERT INTO cleanup_items(batch_id,user_id,ca,symbol,name,tokens_exact,cost_sol,cost_usd,reason,liquidity_usd) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (batch_id, uid, ca, p["symbol"], p["name"], exact, p["cost_sol"], p["cost_usd"],
                             a["reason"], a["liquidity_usd"]))
                con.execute("DELETE FROM positions WHERE user_id=? AND ca=?", (uid, ca))
            new_balance = adjust_user_balance(con, uid, -fee_sol)
            symbols = ", ".join(str(locked[c]["symbol"] or "?") for c in cas)[:480]
            con.execute("""INSERT INTO trades(user_id,ca,symbol,image,side,tokens,price_usd,sol,sol_price,
                           pnl_sol,pnl_pct,ts,note,fee_usd,fee_sol) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (uid, "cleanup:%d" % batch_id, "CLEANUP", None, "cleanup", float(len(cas)), 0.0,
                         float(fee_sol), float(quote), None, None, now, symbols,
                         float(CLEANUP_FEE_USD), float(fee_sol)))
            batch_row = con.execute("SELECT * FROM cleanup_batches WHERE id=?", (batch_id,)).fetchone()
            payload = _cleanup_batch_payload(con, batch_row,
                                             {"sol": float(new_balance), "sol_exact": format(new_balance, "f")})
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            con.close()
        invalidate_public_cache()
        payload["already_processed"] = False
        return jsonify(payload)
    finally:
        with _cleanup_inflight_lock:
            _cleanup_inflight.discard(uid)


@app.get("/api/cleanup/history")
def api_cleanup_history():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    try:
        limit = min(50, max(1, int(request.args.get("limit", "20"))))
    except ValueError:
        return jsonify(error="Invalid page"), 400
    con = db()
    try:
        batches = con.execute("SELECT * FROM cleanup_batches WHERE user_id=? ORDER BY id DESC LIMIT ?",
                              (uid, limit)).fetchall()
        out = []
        for b in batches:
            payload = _cleanup_batch_payload(con, b)
            payload.pop("balance_sol", None)
            payload.pop("balance_sol_exact", None)
            out.append(payload)
    finally:
        con.close()
    response = jsonify(batches=out)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.get("/api/tips/incoming")
def api_incoming_tips():
    """Return unacknowledged incoming demo-SOL tips for the signed-in recipient."""
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        rows = con.execute(
            """SELECT id, sender_username, amount_sol, created_at, note, sol_price
               FROM tip_notifications
               WHERE user_id=? AND seen_at IS NULL
               ORDER BY id ASC LIMIT 20""", (uid,)).fetchall()
        user = con.execute("SELECT sol FROM users WHERE id=?", (uid,)).fetchone()
        notifications = [{
            "id": int(row["id"]),
            "sender_username": row["sender_username"],
            "amount_sol": float(row["amount_sol"] or 0),
            "sol_price": float(row["sol_price"] or 0),
            "amount_usd": (round(float(row["amount_sol"] or 0) * float(row["sol_price"] or 0), 2)
                           if float(row["sol_price"] or 0) > 0 else None),
            "note": row["note"] or "",
            "created_at": int(row["created_at"] or 0),
        } for row in rows]
        balance_sol = float(user["sol"] or 0) if user else None
    finally:
        con.close()
    return jsonify(notifications=notifications, balance_sol=balance_sol)


@app.post("/api/tips/incoming/<int:notification_id>/ack")
def api_ack_incoming_tip(notification_id):
    """Mark an incoming-tip popup as acknowledged only after the recipient closes it."""
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    now = int(time.time())
    con = db()
    try:
        con.execute("UPDATE tip_notifications SET seen_at=? WHERE id=? AND user_id=? AND seen_at IS NULL",
                    (now, notification_id, uid))
    finally:
        con.close()
    return jsonify(ok=True)


@app.get("/api/px/<ca>")
def api_px(ca):
    """Small quote endpoint; shares the exact DexPaprika pool snapshot used by token details."""
    if not CA_RE.match(ca):
        return jsonify(error="Invalid contract address"), 400
    try:
        t = cached("tok:" + ca, 2.2, lambda: get_token(ca))
    except Exception:
        return jsonify(error="Price feed unavailable"), 503
    if not t:
        return jsonify(error="Token not found"), 404
    payload = {"price": t["price"], "mcap": t.get("mcap"),
               "mcap_type": t.get("mcap_type", "Unavailable"), "fdv": t.get("fdv"),
               "liq": t["liq"], "pair": t["pair"], "ts": t.get("quote_ts") or _cache["tok:" + ca][0],
               "source": "DexPaprika", "quote_source": "DexPaprika",
               "market_cap_source": t.get("mcap_source") or "Unavailable",
               "market_source": t.get("market_source"), "market_checked_at": t.get("market_checked_at"),
               "liquidity_source": t.get("liq_source") or "Unavailable"}
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


# ---------- Pro chart data ----------
GT_TF = {"1": ("minute", 1), "5": ("minute", 5), "15": ("minute", 15), "60": ("hour", 1), "240": ("hour", 4)}


def fetch_candles(pair, tf):
    unit, agg = GT_TF[tf]
    r = http_session().get(
        f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pair}/ohlcv/{unit}",
        params={"aggregate": agg, "limit": 300, "currency": "usd"},
        headers={"Accept": "application/json", "User-Agent": "sol-demo/1.0"}, timeout=6)
    r.raise_for_status()
    rows = r.json()["data"]["attributes"]["ohlcv_list"]
    return sorted(({"t": int(x[0]), "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])}
                   for x in rows), key=lambda b: b["t"])


@app.get("/api/candles/<ca>")
def api_candles(ca):
    tf = request.args.get("tf", "1")
    if not CA_RE.match(ca) or tf not in GT_TF:
        return jsonify(error="Invalid request"), 400
    try:
        t = cached("tok:" + ca, 1.5, lambda: get_token(ca))
    except Exception:
        return jsonify(bars=[])
    if not t or not t.get("pair"):
        return jsonify(bars=[])
    try:
        bars = cached("ohlc:%s:%s" % (t["pair"], tf), 15, lambda: fetch_candles(t["pair"], tf))
    except Exception:
        bars = []          # new / unindexed coin: the page builds candles live instead
    return jsonify(bars=bars)


@app.get("/api/mytrades/<ca>")
def api_mytrades(ca):
    uid = session.get("uid")
    if not uid or not CA_RE.match(ca):
        return jsonify(trades=[])
    con = db()
    try:
        rows = con.execute("SELECT side, price_usd, pnl_pct, ts FROM trades WHERE user_id=? AND ca=? "
                           "ORDER BY ts DESC LIMIT 100", (uid, ca)).fetchall()
    finally:
        con.close()
    return jsonify(trades=[dict(r) for r in rows])


# ---------- Presence, settings, reward claims, account reset ----------
RESET_MIN_USD = 5.0
RESET_MAX_USD = 10000.0
RESET_WINDOW = 7 * 24 * 60 * 60
RESET_LIMIT = 2                # at most two account resets in any rolling seven-day window
ONLINE_WINDOW = 75             # seconds without a heartbeat before the dot turns grey
_seen_written = {}


def is_online(ts):
    return bool(ts) and (time.time() - ts) < ONLINE_WINDOW


def touch_seen(uid):
    now = time.time()
    if now - _seen_written.get(uid, 0) < 20:
        return
    _seen_written[uid] = now
    con = db()
    try:
        con.execute("UPDATE users SET last_seen=? WHERE id=?", (int(now), uid))
    finally:
        con.close()


def pending_celebration(con, uid):
    """Return unseen reward events; the client acknowledges only after showing the celebration."""
    rows = con.execute("SELECT id,day,place,sol,profit_sol,claimed FROM rewards "
                       "WHERE user_id=? AND seen=0 ORDER BY id", (uid,)).fetchall()
    return [dict(r) for r in rows]


def user_payload(uid):
    con = db()
    try:
        refresh_achievements(con, uid)
        new_achievements = take_achievement_notices(con, uid)
        u = con.execute("SELECT username,sol,auto_claim,display_name,avatar,sound_prefs FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            return None
        cele = pending_celebration(con, uid)
        unc = con.execute("SELECT COALESCE(SUM(sol),0) AS s FROM rewards WHERE user_id=? AND claimed=0",
                          (uid,)).fetchone()["s"]
    finally:
        con.close()
    touch_seen(uid)
    return {"username": u["username"], "sol": u["sol"], "auto_claim": bool(u["auto_claim"]),
            "display_name": u["display_name"] or u["username"], "avatar": avatar_ref(u["username"],u["avatar"]),
            "unclaimed_sol": unc, "celebrate": cele, "new_achievements": new_achievements,
            "sounds": parse_sound_prefs(u["sound_prefs"])}


@app.get("/api/me")
def api_me():
    uid = session.get("uid")
    if not uid:
        response = jsonify(user=None)
    else:
        p = user_payload(uid)
        if not p:
            session.clear()
            response = jsonify(user=None)
        else:
            response = jsonify(user=p)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


@app.post("/api/ping")
def api_ping():
    uid = session.get("uid")
    if uid:
        touch_seen(uid)
    return jsonify(ok=True)


@app.get("/api/settings")
def api_settings_get():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        u = con.execute("SELECT username, created_at, sol, start_sol, auto_claim, last_reset, sound_prefs FROM users WHERE id=?",
                        (uid,)).fetchone()
        unc = con.execute("SELECT COALESCE(SUM(sol),0) AS s, COUNT(*) AS n FROM rewards "
                          "WHERE user_id=? AND claimed=0", (uid,)).fetchone()
        now = int(time.time())
        recent = con.execute("SELECT ts FROM account_resets WHERE user_id=? AND ts>? ORDER BY ts ASC",
                             (uid, now - RESET_WINDOW)).fetchall()
    finally:
        con.close()
    used = len(recent)
    wait = max(0, int(recent[0]["ts"] + RESET_WINDOW - now)) if used >= RESET_LIMIT else 0
    response = jsonify(username=u["username"], joined=u["created_at"], sol=u["sol"], start_sol=u["start_sol"],
                       auto_claim=bool(u["auto_claim"]), unclaimed_sol=unc["s"], unclaimed_n=unc["n"],
                       reset_wait=wait, resets_used=used, resets_remaining=max(0, RESET_LIMIT-used),
                       reset_limit=RESET_LIMIT, reset_window=RESET_WINDOW,
                       min_usd=RESET_MIN_USD, max_usd=RESET_MAX_USD, default_sol=START_SOL,
                       sounds=parse_sound_prefs(u["sound_prefs"]))
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.post("/api/settings")
def api_settings_set():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    d = request.get_json(silent=True) or {}
    has_claim, has_sounds = "auto_claim" in d, "sounds" in d
    if not has_claim and not has_sounds:
        return jsonify(error="Missing reward preference"), 400
    enabled = None
    if has_claim:
        raw = d["auto_claim"]
        if isinstance(raw, bool):
            enabled = raw
        elif raw in (0, 1):
            enabled = bool(raw)
        elif isinstance(raw, str) and raw.strip().lower() in ("true", "false", "on", "off", "1", "0"):
            enabled = raw.strip().lower() in ("true", "on", "1")
        else:
            return jsonify(error="Invalid reward preference"), 400
    sound_updates = None
    if has_sounds:
        sound_updates, sound_error = parse_sound_update(d["sounds"])
        if sound_error:
            return jsonify(error=sound_error), 400
    con = db()
    try:
        con.execute("BEGIN" if isinstance(con, PostgresConnection) else "BEGIN IMMEDIATE")
        lock_sql = "SELECT id,sound_prefs FROM users WHERE id=?"
        if isinstance(con, PostgresConnection):
            lock_sql += " FOR UPDATE"
        locked_user = con.execute(lock_sql, (uid,)).fetchone()
        if not locked_user:
            con.execute("ROLLBACK")
            session.clear()
            return jsonify(error="Account not found. Log in again."), 401
        sounds = None
        if has_sounds:
            # Merge into the stored map so switches that were not sent keep their values.
            sounds = parse_sound_prefs(locked_user["sound_prefs"])
            sounds.update(sound_updates)
            con.execute("UPDATE users SET sound_prefs=? WHERE id=?", (json.dumps(sounds, sort_keys=True), uid))
        claimed_sol, balance, claimed_rewards = 0.0, None, []
        if has_claim:
            con.execute("UPDATE users SET auto_claim=? WHERE id=?", (1 if enabled else 0, uid))
            claimed_sol, balance, claimed_rewards = claim_pending_rewards(con, uid) if enabled else (0.0, None, [])
        if balance is None:
            balance = con.execute("SELECT sol FROM users WHERE id=?", (uid,)).fetchone()["sol"]
        unc = con.execute("SELECT COALESCE(SUM(sol),0) AS s,COUNT(*) AS n FROM rewards "
                          "WHERE user_id=? AND claimed=0", (uid,)).fetchone()
        con.execute("COMMIT")
        if claimed_sol > 0:
            invalidate_public_cache()
    except Exception:
        try: con.execute("ROLLBACK")
        except Exception: pass
        raise
    finally:
        con.close()
    extra = {}
    if has_claim:
        extra["auto_claim"] = enabled
    if has_sounds:
        extra["sounds"] = sounds
    response = jsonify(ok=True, balance_sol=balance, claimed_sol=claimed_sol,
                       claimed_rewards=claimed_rewards, unclaimed_sol=unc["s"], unclaimed_n=unc["n"], **extra)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.post("/api/rewards/claim")
def api_rewards_claim():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        con.execute("BEGIN" if isinstance(con, PostgresConnection) else "BEGIN IMMEDIATE")
        amt, bal, claimed_rewards = claim_pending_rewards(con, uid)
        con.execute("COMMIT")
        if amt > 0:
            invalidate_public_cache()
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    return jsonify(ok=True, claimed_sol=amt, balance_sol=bal, claimed_rewards=claimed_rewards)


@app.post("/api/rewards/seen")
def api_rewards_seen():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        con.execute("UPDATE rewards SET seen=1 WHERE user_id=? AND seen=0", (uid,))
    finally:
        con.close()
    return jsonify(ok=True)


@app.get("/api/rewards/day/<day>")
def api_reward_celebration(day):
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return jsonify(error="Invalid reward date"), 400
    try:
        if time.strftime("%Y-%m-%d", time.strptime(day, "%Y-%m-%d")) != day:
            return jsonify(error="Invalid reward date"), 400
    except ValueError:
        return jsonify(error="Invalid reward date"), 400
    con = db()
    try:
        rewards = [dict(row) for row in con.execute(
            "SELECT id,day,place,sol,profit_sol,claimed FROM rewards "
            "WHERE user_id=? AND day=? ORDER BY place", (uid, day)).fetchall()]
    finally:
        con.close()
    response = jsonify(rewards=rewards)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.post("/api/account/reset")
def api_account_reset():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    data = request.get_json(silent=True) or {}
    if "usd" in data or "sol" in data or "balance" in data:
        return jsonify(error="Custom balance resets are disabled. An account reset always restores 1 demo SOL."), 400

    con = db()
    try:
        con.execute("BEGIN" if isinstance(con, PostgresConnection) else "BEGIN IMMEDIATE")
        lock_sql = "SELECT id FROM users WHERE id=?"
        if isinstance(con, PostgresConnection):
            lock_sql += " FOR UPDATE"
        if not con.execute(lock_sql, (uid,)).fetchone():
            con.execute("ROLLBACK")
            session.clear()
            return jsonify(error="Account not found. Log in again."), 401

        now = int(time.time())
        recent = con.execute("SELECT ts FROM account_resets WHERE user_id=? AND ts>? ORDER BY ts ASC",
                             (uid, now - RESET_WINDOW)).fetchall()
        if len(recent) >= RESET_LIMIT:
            wait = max(1, int(recent[0]["ts"] + RESET_WINDOW - now))
            con.execute("ROLLBACK")
            return jsonify(error="You've used both account resets for this 7-day period.",
                           resets_remaining=0, reset_wait=wait), 429

        # Remove the account's simulated activity ledger but preserve identity,
        # earned profile cosmetics, community task records and achievements.
        con.execute("DELETE FROM positions WHERE user_id=?", (uid,))
        con.execute("DELETE FROM trades WHERE user_id=?", (uid,))
        con.execute("DELETE FROM tip_notifications WHERE user_id=?", (uid,))
        con.execute("DELETE FROM cleanup_items WHERE user_id=?", (uid,))
        con.execute("DELETE FROM cleanup_batches WHERE user_id=?", (uid,))
        con.execute("DELETE FROM rewards WHERE user_id=?", (uid,))
        con.execute("UPDATE users SET sol=?, sol_exact=?, start_sol=?, last_reset=? WHERE id=?",
                    (START_SOL, format(Decimal(str(START_SOL)), "f"), START_SOL, now, uid))
        con.execute("INSERT INTO account_resets(user_id, ts) VALUES(?,?)", (uid, now))
        con.execute("COMMIT")
        invalidate_public_cache()
    except Exception:
        try: con.execute("ROLLBACK")
        except Exception: pass
        raise
    finally:
        con.close()
    return jsonify(ok=True, balance_sol=START_SOL, start_sol=START_SOL,
                   resets_remaining=max(0, RESET_LIMIT - len(recent) - 1),
                   resets_used=len(recent) + 1)


# ---------- Pages ----------
@app.get("/sw.js")
def service_worker():
    response = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/")
def home():
    return render_template("home.html", active="home")


@app.route("/discover")
def discover():
    return render_template("discover.html", active="discover")


@app.route("/token/<ca>")
def token_page(ca):
    if not CA_RE.match(ca):
        abort(404)
    return render_template("token.html", active="discover", ca=ca)


@app.route("/portfolio")
def portfolio():
    return render_template("portfolio.html", active="portfolio")


@app.route("/leaderboard")
def leaderboard():
    return render_template("leaderboard.html", active="leaderboard")


@app.route("/settings")
def settings_page():
    return render_template("settings.html", active="settings")


@app.route("/profile/edit")
def profile_edit_page():
    onboarding = bool(session.pop("signup_onboarding", False))
    return render_template("profile_edit.html", active="settings", onboarding=onboarding)


@app.route("/profile/<username>")
def public_profile(username):
    if not USER_RE.match(username):
        abort(404)
    return render_template("profile.html", active="profile", username=username)


@app.route("/replay/<int:trade_id>")
def trade_replay_page(trade_id):
    return render_template("replay.html", active="portfolio", trade_id=trade_id)


@app.route("/about")
def about():
    return render_template("about.html", active="about")


@app.get("/api/activity")
def api_activity():
    con = db()
    try:
        rows = con.execute("""SELECT t.id, u.username, u.display_name, u.avatar IS NOT NULL AS has_avatar, t.side, t.symbol, t.ca, t.sol, t.pnl_sol, t.ts
                              FROM trades t JOIN users u ON u.id = t.user_id
                              WHERE t.side IN ('buy','sell','reward')
                              ORDER BY t.id DESC LIMIT 15""").fetchall()
    finally:
        con.close()
    return jsonify([{**dict(r), "avatar": avatar_ref(r["username"],r["has_avatar"])} for r in rows])


@app.get("/api/stats")
def api_stats(_refresh=False):
    hit = _cache.get("stats:api")
    if not _refresh and hit and time.time() - hit[0] < 15:
        response = jsonify(hit[1])
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response
    con = db()
    try:
        traders = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        trades = con.execute("SELECT COUNT(*) AS c FROM trades WHERE side IN ('buy','sell')").fetchone()["c"]
        rewarded = con.execute("SELECT COALESCE(SUM(sol),0) AS s FROM rewards WHERE claimed=1").fetchone()["s"]
        online_users = con.execute("SELECT COUNT(*) AS c FROM users WHERE last_seen>?", (int(time.time())-ONLINE_WINDOW,)).fetchone()["c"]
    finally:
        con.close()
    payload = dict(traders=traders, trades=trades, rewarded=rewarded, online_users=online_users)
    _cache_set("stats:api", payload)
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


def _tracked_position_pools():
    """Load tracked pools and gently backfill one legacy position per cycle."""
    con = db()
    try:
        rows = con.execute("SELECT DISTINCT ca,pair_address FROM positions WHERE tokens>0 ORDER BY ca").fetchall()
    finally:
        con.close()
    owners = {}
    now = time.time()
    attempted_legacy_lookup = False
    for row in rows:
        ca, pair = str(row["ca"]), str(row["pair_address"] or "")
        if not pair:
            if attempted_legacy_lookup or _legacy_pool_retry_at.get(ca, 0) > now:
                continue
            attempted_legacy_lookup = True
            try:
                # Legacy positions have no previously selected pool identity. Use
                # the cached DEX Screener pool list and choose its deepest pool;
                # calling get_token() here fans out into several DexPaprika calls
                # for every old position during startup.
                pairs = dexscreener_pairs_for_token(ca)
                eligible = [p for p in pairs if CA_RE.match(str(p.get("pairAddress") or ""))
                            and ca in ((p.get("baseToken") or {}).get("address"),
                                       (p.get("quoteToken") or {}).get("address"))]
                selected = max(eligible, key=lambda p: (liq(p) or 0.0, pair_volume(p)), default=None)
                pair = str((selected or {}).get("pairAddress") or "")
                if pair and CA_RE.match(pair):
                    con = db()
                    try:
                        con.execute("UPDATE positions SET pair_address=? WHERE ca=? AND pair_address IS NULL", (pair, ca))
                    finally:
                        con.close()
                    _legacy_pool_retry_at.pop(ca, None)
                    _legacy_pool_attempts.pop(ca, None)
                else:
                    # Newly discovered tokens may not be indexed yet. Recheck
                    # later without blocking the remaining legacy positions.
                    _legacy_pool_retry_at[ca] = now + 900
            except Exception as exc:
                attempts = _legacy_pool_attempts.get(ca, 0) + 1
                _legacy_pool_attempts[ca] = attempts
                delay = min(1800, 60 * (2 ** min(attempts - 1, 4)))
                _legacy_pool_retry_at[ca] = now + delay
                app.logger.warning("Legacy pool lookup deferred for %s (%s); retry in %ss",
                                   ca, type(exc).__name__, delay)
                # Avoid multiplying load while an upstream provider is failing.
                break
        if pair and CA_RE.match(pair):
            owners.setdefault(pair, set()).add(ca)
    return owners


def _persist_position_mark(ca, pair, price, source, status, block=None,
                           source_updated_at=None, liquidity=None, market=None):
    """Persist a validated exact-pool mark and fan it out to users holding it."""
    price = _number(price)
    if not CA_RE.match(str(ca or "")) or not CA_RE.match(str(pair or "")) or not price or price <= 0:
        return False
    now = time.time()
    liquidity = _number(liquidity)
    mcap = _number((market or {}).get("marketCap"))
    fdv = _number((market or {}).get("fdv"))
    mcap_type = "MC" if mcap and mcap > 0 else ("FDV (est.)" if fdv and fdv > 0 else "Unavailable")
    shown_cap = mcap if mcap and mcap > 0 else (fdv if fdv and fdv > 0 else None)
    vol = _number((((market or {}).get("volume") or {}).get("h24")))
    old = None
    con = db()
    try:
        con.execute("BEGIN IMMEDIATE" if not isinstance(con, PostgresConnection) else "BEGIN")
        old = con.execute("SELECT block,price_usd FROM market_marks WHERE ca=? AND pair_address=?", (ca, pair)).fetchone()
        if block is not None and old and old["block"] is not None:
            try:
                if int(str(block)) <= int(str(old["block"])):
                    return False
            except (TypeError, ValueError, OverflowError):
                if str(block) == str(old["block"]):
                    return False
        con.execute("""INSERT INTO market_marks(ca,pair_address,price_usd,market_cap,market_cap_type,
                      liquidity_usd,volume_24h,source,market_source,source_updated_at,received_at,block,status)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(ca,pair_address) DO UPDATE SET
                      price_usd=excluded.price_usd,
                      market_cap=COALESCE(excluded.market_cap,market_marks.market_cap),
                      market_cap_type=CASE WHEN excluded.market_cap IS NOT NULL THEN 'MC'
                        WHEN excluded.market_cap_type='FDV (est.)' THEN 'FDV (est.)' ELSE market_marks.market_cap_type END,
                      liquidity_usd=COALESCE(excluded.liquidity_usd,market_marks.liquidity_usd),
                      volume_24h=COALESCE(excluded.volume_24h,market_marks.volume_24h),
                      source=excluded.source,market_source=COALESCE(excluded.market_source,market_marks.market_source),
                      source_updated_at=excluded.source_updated_at,received_at=excluded.received_at,
                      block=COALESCE(excluded.block,market_marks.block),status=excluded.status""",
                    (ca, pair, price, shown_cap, mcap_type, liquidity, vol, source,
                     "DexScreener" if market else None, source_updated_at, now,
                     str(block) if block is not None else None, status))
        con.execute("COMMIT")
    except Exception:
        try: con.execute("ROLLBACK")
        except Exception: pass
        app.logger.debug("Position market mark persistence failed for %s", ca, exc_info=True)
        return False
    finally:
        con.close()
    try:
        _ath_save(ca, price, pair)
    except Exception:
        app.logger.debug("Position ATH update failed for %s", ca, exc_info=True)
    mark = {"ca": ca, "pair": pair, "price": price, "mcap": mcap,
            "mcap_type": mcap_type, "liq": liquidity, "vol": {"h24": vol},
            "source": source, "market_source": "DexScreener" if market else None,
            "source_updated_at": source_updated_at, "received_at": now,
            "status": status, "block": str(block) if block is not None else None}
    if socketio:
        con = db()
        try:
            users = con.execute("SELECT DISTINCT user_id FROM positions WHERE ca=? AND pair_address=? AND tokens>0",
                                (ca, pair)).fetchall()
        finally:
            con.close()
        for owner in users:
            socketio.emit("position_tick", mark, to="user:%s" % owner["user_id"])
    return True


def _handle_reserve_event(event, owners):
    """Accept only the selected pool and mint in a DexPaprika reserve frame."""
    if not isinstance(event, dict) or str(event.get("chain") or "").lower() != "solana":
        return
    pair = str(event.get("pool_id") or "")
    cas = owners.get(pair, ())
    if not cas:
        return
    block = event.get("block")
    for ca in cas:
        item = next((row for row in event.get("tokens", [])
                     if isinstance(row, dict) and str(row.get("token_id") or "") == ca), None)
        if not item:
            continue
        price = _number(item.get("price_usd"))
        if not price or price <= 0:
            continue
        market = None
        try:
            market = exact_dexscreener_pool(ca, pair)
        except Exception:
            app.logger.debug("Exact-pool DEX Screener metrics unavailable for %s", ca)
        total_liquidity = _number(event.get("total_reserve_usd"))
        _persist_position_mark(ca, pair, price, "dexpaprika", "live", block=block,
                               liquidity=liq(market) if market else total_liquidity,
                               market=market)


def _position_stream_worker(generation, subscriptions, owners):
    headers = {"Accept": "text/event-stream", "Content-Type": "application/json",
               "User-Agent": "sol-demo-terminal/2.0"}
    api_key = os.environ.get("DEXPAPRIKA_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = api_key
    delay = 1
    while generation == _position_stream_generation:
        response = None
        try:
            try:
                response = http_session().post(DEXPAPRIKA_STREAM, json=subscriptions,
                                               headers=headers, stream=True, timeout=(8, 40))
            except requests.RequestException:
                _record_provider_request("DexPaprika Stream", "/sse/reserves", "network_error")
                raise
            _record_provider_request("DexPaprika Stream", "/sse/reserves", response.status_code)
            response.raise_for_status()
            with _position_stream_responses_lock:
                _position_stream_responses[id(threading.current_thread())] = response
            delay = 1
            lines = []
            for raw in response.iter_lines(decode_unicode=True):
                if generation != _position_stream_generation:
                    break
                if raw:
                    lines.append(raw)
                    continue
                event_type, payload = parse_sse_block("\n".join(lines))
                lines = []
                if event_type == "pool_reserves" and payload:
                    try:
                        _handle_reserve_event(payload, owners)
                    except Exception:
                        app.logger.debug("Ignoring malformed reserve event", exc_info=True)
        except Exception as exc:
            if generation == _position_stream_generation:
                app.logger.info("DexPaprika position stream disconnected; retrying: %s", exc)
        finally:
            if response is not None:
                try: response.close()
                except Exception: pass
            with _position_stream_responses_lock:
                _position_stream_responses.pop(id(threading.current_thread()), None)
        if generation == _position_stream_generation:
            time.sleep(delay)
            delay = min(delay * 2, 30)


def _refresh_position_fallback(ca, pair, market_rows=None, allow_paprika_fallback=True):
    """Refresh a selected-pool mark using shared DEX batches before REST fallback.

    market_rows=None means fetch the mint directly (legacy/manual caller).
    An explicit list, including [], means the tracker already made a batch call.
    """
    key = ca + ":" + pair
    if time.time() - _position_metrics_last.get(key, 0) < POSITION_FALLBACK_REFRESH_SECONDS:
        return

    market = None
    try:
        market = (exact_dexscreener_pool(ca, pair) if market_rows is None
                  else exact_dexscreener_pool(ca, pair, rows=market_rows))
    except Exception as exc:
        app.logger.debug("DEX Screener position fallback unavailable for %s: %s", ca, exc)
    if market:
        price = _number(market.get("priceUsd"))
        if price and price > 0:
            _position_metrics_last[key] = time.time()
            _persist_position_mark(ca, pair, price, "dexscreener", "fallback",
                                   liquidity=liq(market), market=market)
            return

    # Avoid turning one failed batch into one DexPaprika request per holding.
    # The tracker allows only a small number of independent REST fallbacks per cycle.
    if not allow_paprika_fallback:
        _position_metrics_last[key] = time.time()
        return

    try:
        quote = fresh_dexpaprika_quote(ca, pair, require_fresh=False)
    except Exception as exc:
        _position_metrics_last[key] = time.time()
        app.logger.debug("DexPaprika position fallback unavailable for %s: %s", ca, exc)
        return

    _position_metrics_last[key] = time.time()
    _persist_position_mark(ca, pair, quote.get("price"), "dexpaprika", "delayed",
                           source_updated_at=quote.get("price_ts"),
                           liquidity=quote.get("liq"), market=market)


def start_position_tracker():
    """Track open positions in the backend, regardless of the user's page state."""
    global _position_tracker_started, _position_stream_generation, _position_stream_signature
    with _position_tracker_start_lock:
        if _position_tracker_started:
            return
        _position_tracker_started = True

    def loop():
        global _position_stream_generation, _position_stream_signature
        while True:
            try:
                owners = _tracked_position_pools()
                keys = sorted(owners)
                signature = tuple((pair, tuple(sorted(owners[pair]))) for pair in keys)
                if signature != _position_stream_signature:
                    _position_stream_generation += 1
                    _position_stream_signature = signature
                    with _position_stream_responses_lock:
                        responses = list(_position_stream_responses.values())
                        _position_stream_responses.clear()
                    for response in responses:
                        try: response.close()
                        except Exception: pass
                    api_key = os.environ.get("DEXPAPRIKA_API_KEY", "").strip()
                    if PAPRIKA_STREAMS_ENABLED and api_key:
                        # Streaming is opt-in: delivered events consume monthly
                        # free credits, so REST batching is the default for this beta.
                        chunks = [keys[i:i + 25] for i in range(0, min(len(keys), 250), 25)]
                        for index, chunk in enumerate(chunks):
                            sub = [{"chain": "solana", "address": pair, "method": "pool_reserves"}
                                   for pair in chunk]
                            thread = threading.Thread(target=_position_stream_worker,
                                args=(_position_stream_generation, sub,
                                      {pair: owners[pair] for pair in chunk}),
                                name="position-sse-%d" % index, daemon=True)
                            thread.start()
                # Refresh selected-pool display marks with one DEX Screener batch
                # request per up-to-30 mints, instead of one request per position.
                subscribed = set(keys[:250]) if PAPRIKA_STREAMS_ENABLED and os.environ.get("DEXPAPRIKA_API_KEY", "").strip() else set()
                due = []
                now = time.time()
                for pair, cas in owners.items():
                    for ca in sorted(cas):
                        mark = stored_market_mark(ca, pair)
                        should_refresh = (pair not in subscribed or not mark
                                          or mark.get("quote_age_ms", 0) > POSITION_FALLBACK_REFRESH_SECONDS * 1000)
                        key = ca + ":" + pair
                        if should_refresh and now - _position_metrics_last.get(key, 0) >= POSITION_FALLBACK_REFRESH_SECONDS:
                            due.append((ca, pair))
                unique_cas = sorted({ca for ca, _ in due})
                paprika_fallbacks_left = PAPRIKA_TRACKER_FALLBACKS_PER_CYCLE
                for offset in range(0, len(unique_cas), 30):
                    ca_chunk = unique_cas[offset:offset + 30]
                    batch_cache_key = "dexscreener:batch-pools:" + ",".join(ca_chunk)
                    try:
                        market_rows = dexscreener_pairs_for_tokens(ca_chunk)
                        batch_cache_entry = _cache.get(batch_cache_key)
                        batch_age = (time.time() - batch_cache_entry[0]) if batch_cache_entry else float("inf")
                        if batch_age > DEXSCREENER_MARKET_TTL:
                            # cached() can return an old snapshot after an upstream
                            # error; never stamp that old observation as newly received.
                            market_rows = []
                    except Exception as exc:
                        app.logger.info("Batched DEX Screener position refresh unavailable: %s", exc)
                        market_rows = []
                    ca_set = set(ca_chunk)
                    for ca, pair in (item for item in due if item[0] in ca_set):
                        exact_market = exact_dexscreener_pool(ca, pair, rows=market_rows)
                        has_usable_market = bool(exact_market and _number(exact_market.get("priceUsd"))
                                                 and _number(exact_market.get("priceUsd")) > 0)
                        allow_paprika = has_usable_market or paprika_fallbacks_left > 0
                        _refresh_position_fallback(ca, pair, market_rows=market_rows,
                                                   allow_paprika_fallback=allow_paprika)
                        if not has_usable_market and allow_paprika:
                            paprika_fallbacks_left -= 1
                # Background risk thresholds are evaluated from accepted marks.
                _background_position_risk_check(owners)
            except Exception:
                app.logger.exception("Position tracker cycle failed; it will retry")
            time.sleep(POSITION_TRACKER_INTERVAL_SECONDS)

    threading.Thread(target=loop, name="position-tracker", daemon=True).start()


def _background_position_risk_check(owners):
    if not owners:
        return
    con = db()
    try:
        positions = con.execute("SELECT user_id,ca,pair_address,tokens,tokens_exact,cost_usd,cost_usd_exact,sl_pct,tp_pct FROM positions WHERE tokens>0 AND (sl_pct IS NOT NULL OR tp_pct IS NOT NULL)").fetchall()
    finally:
        con.close()
    for row in positions:
        pair = str(row["pair_address"] or "")
        ca = str(row["ca"])
        if pair not in owners or ca not in owners[pair]:
            continue
        mark = stored_market_mark(ca, pair)
        price = _number(mark.get("price")) if mark else None
        if not price:
            continue
        tokens = decimal_from_row(row, "tokens_exact", "tokens")
        cost = decimal_from_row(row, "cost_usd_exact", "cost_usd")
        if tokens <= 0 or cost <= 0:
            continue
        entry = cost / tokens
        sl = float(entry) * (1 - row["sl_pct"] / 100) if row["sl_pct"] is not None else None
        tp = float(entry) * (1 + row["tp_pct"] / 100) if row["tp_pct"] is not None else None
        candidate = (sl is not None and price <= sl) or (tp is not None and price >= tp)
        key = "%s:%s" % (row["user_id"], ca)
        if not candidate or time.time() - _position_risk_last.get(key, 0) < 20:
            continue
        _position_risk_last[key] = time.time()
        try:
            token = fresh_dexpaprika_quote(ca, pair, require_fresh=True)
            sol = fresh_sol_usd_price()
            _auto_close_position(row["user_id"], ca, token, sol)
        except Exception as exc:
            app.logger.info("Automatic demo risk exit paused for %s: %s", ca, exc)


def start_render_cache_warmer():
    """Warm public caches and settle daily rewards outside the request path."""
    def warm_loop():
        last_reward_settle = 0
        while True:
            try:
                if time.time() - last_reward_settle >= 60:
                    settle_rewards()
                    last_reward_settle = time.time()
                cached_background("sol", SOL_REFERENCE_REFRESH_SECONDS, lambda: sol_usd_reference(force_refresh=True))
                cached_background("trending", 90, build_trending, default=[], empty_ttl=30)
                cached_background("board:all", 15, alltime_board, default=[])
                board = _cache.get("leaderboard:api")
                if not board or time.time() - board[0] >= 8:
                    _start_leaderboard_refresh()
                with app.app_context():
                    api_stats()
            except Exception:
                app.logger.debug("Render cache warmer cycle failed", exc_info=True)
            time.sleep(10)

    threading.Thread(target=warm_loop, name="render-cache-warmer", daemon=True).start()


start_position_tracker()
start_render_cache_warmer()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    if socketio:
        socketio.run(app, host="0.0.0.0", port=port, debug=False,
                     use_reloader=False, allow_unsafe_werkzeug=True)
    else:
        app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
