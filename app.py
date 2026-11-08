import math
import base64
import binascii
import os
import queue
import re
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests
from requests.adapters import HTTPAdapter
from flask import Flask, jsonify, render_template, abort, request, session, send_from_directory, Response
from werkzeug.security import check_password_hash, generate_password_hash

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

DEX = "https://api.dexscreener.com"  # Discovery + embedded chart only; not the quote authority
PAPRIKA_API = os.environ.get("DEXPAPRIKA_API_BASE_URL", "https://api.dexpaprika.com").rstrip("/")
PAPRIKA_MAX_PRICE_AGE = 30  # Deliberately strict; the free tier may lag by up to 60s, so some quotes will be rejected.
WSOL = "So11111111111111111111111111111111111111112"
CA_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
PROFILE_THEME_IDS = ("theme_slate", "theme_ocean", "theme_ember", "theme_gold", "theme_legend", "theme_sunset", "theme_cyber", "theme_mint", "theme_violet", "theme_kryptoing", "theme_atlas")

_cache = {}  # key -> (timestamp, data)

# Reuse upstream HTTP connections and keep background refresh work on a small,
# persistent worker pool. This reduces repeated TLS handshakes/thread creation
# without increasing provider request frequency or relaxing quote validation.
_http_local = threading.local()
_cache_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="market-refresh")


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
_background_refreshes = set()
_background_refresh_errors = {}  # key -> (timestamp, safe message)
_background_refresh_lock = threading.Lock()
_leaderboard_refresh_lock = threading.Lock()
_leaderboard_refreshing = False


def invalidate_public_cache():
    # A completed trade can change holdings and portfolio values immediately.
    # Clear derived portfolio-price snapshots as well as leaderboard aggregates.
    for key in tuple(_cache):
        if (key in ("leaderboard:api", "board:all", "stats:api")
                or key.startswith("profile-prices:") or key.startswith("px:")
                or key.startswith("paprika:mark:")):
            _cache.pop(key, None)
            _backoff.pop(key, None)
_traction_scan_lock = threading.Lock()
_last_traction_scan = 0


def cached(key, ttl, fn):
    """Return cached data if fresh, otherwise call fn(). Falls back to stale data on error."""
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    if hit and now < _backoff.get(key, 0):      # the feed just failed: don't hammer it
        return hit[1]
    try:
        data = fn()
    except Exception:
        _backoff[key] = now + 3
        if hit:
            return hit[1]
        raise
    _cache[key] = (now, data)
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
                        _backoff[key] = failed_at + 3
                        safe_message = (str(exc) or type(exc).__name__)[:240]
                        _background_refresh_errors[key] = (failed_at, safe_message)
                        # Keep provider failures visible in Render and expose a
                        # bounded diagnostic to the token page instead of spinning
                        # on HTTP 202 forever when the first fetch never succeeds.
                        if key.startswith(("tok:", "paprika:token-meta:")) or key == "sol":
                            app.logger.exception("Background market-data refresh failed for %s (%s)",
                                                 key, type(exc).__name__)
                    else:
                        _cache[key] = (time.time(), value)
                        _backoff.pop(key, None)
                        _background_refresh_errors.pop(key, None)
                    finally:
                        with _background_refresh_lock:
                            _background_refreshes.discard(key)

                _cache_executor.submit(refresh)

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


def dex_get(path):
    """DexScreener is retained for token discovery/chart links, never for fills."""
    r = http_session().get(DEX + path, timeout=(2.5, 8), headers={"User-Agent": "sol-demo/1.0"})
    r.raise_for_status()
    return r.json()


def paprika_get(path, params=None):
    """Request market data from DexPaprika. API keys stay server-side."""
    headers = {"Accept": "application/json", "User-Agent": "sol-demo-terminal/2.0"}
    api_key = os.environ.get("DEXPAPRIKA_API_KEY", "").strip()
    if api_key:
        # DexPaprika expects the complete key value, without a Bearer prefix.
        headers["Authorization"] = api_key
    response = http_session().get(PAPRIKA_API + path, params=params or {}, headers=headers, timeout=(2.5, 7))
    if response.status_code == 402:
        raise RuntimeError("DexPaprika monthly request allowance is exhausted")
    if response.status_code == 429:
        raise RuntimeError("DexPaprika request rate limit reached; retry after its rate-limit window")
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
        return hit[1]["price"] if hit and hit[1] else None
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
        _cache[key] = (time.time(), rows)
        return rows
    return cached(key, 20, fetch)


def paprika_token_info(ca, force=False):
    """Token metadata/FDV and aggregate metrics; never used as a pool execution price."""
    key = "paprika:token:" + ca
    def fetch():
        return paprika_get("/networks/solana/tokens/" + ca)
    if force:
        data = fetch()
        _cache[key] = (time.time(), data)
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

    detail = paprika_get("/networks/solana/pools/" + pair_hint)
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
        raise RuntimeError("The selected pool's last indexed price is older than 30 seconds; paper orders are paused")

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


def _sol_usd_pool_quote(force_pools=False):
    pools = _paprika_pools_for_token(WSOL, force=force_pools)
    if not pools:
        raise RuntimeError("DexPaprika has no indexed SOL pool available for the USD reference")
    pool = max(pools, key=_pair_score)
    quote = _paprika_quote_from_pool(WSOL, str(pool.get("id") or ""),
                                     pool_rows=pools, require_fresh=True)
    return {"price": quote["price"], "quote_source": "DexPaprika",
            "price_ts": quote["price_ts"], "quote_ts": quote["quote_ts"],
            "pair": quote["pair"]}


def fresh_sol_usd_price():
    """Fetch SOL/USD from a current indexed Solana pool for demo accounting."""
    # Reuse a very recent SOL reference already checked by the app. This keeps
    # repeated paper orders inside the provider's modest free-tier RPM while
    # still requiring a fresh underlying pool observation.
    hit = _cache.get("sol")
    if hit and time.time() - hit[0] <= 3 and isinstance(hit[1], dict):
        current = hit[1]
        source_ts = _number(current.get("price_ts"))
        fetched_ts = _number(current.get("quote_ts")) or hit[0]
        if (source_ts is not None and time.time() - source_ts <= PAPRIKA_MAX_PRICE_AGE
                and time.time() - fetched_ts <= 5 and _number(current.get("price"))):
            return float(current["price"])
    snapshot = _sol_usd_pool_quote(force_pools=False)
    _cache["sol"] = (time.time(), snapshot)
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



def get_token(ca):
    """Use DexPaprika for token metrics and one stable exact-pool quote.

    When an open position has an established tracked pool, keep the token page
    aligned to that pool instead of reselecting a different pair on every poll.
    """
    pools = _paprika_pools_for_token(ca)
    if not pools:
        # Free-tier pool discovery may lag new pools; record this as a useful
        # diagnostic instead of silently leaving the token endpoint in loading state.
        app.logger.info("DexPaprika has no indexed Solana pools for mint %s", ca)
        return None
    selected = None
    # The pool lock is cached briefly; this avoids a database read on every
    # 2.5-second browser quote request while preserving the tracked pool.
    selected_cache = _cache.get("selected-pool:" + ca)
    preferred_pair = None
    if selected_cache and time.time() - selected_cache[0] < 30:
        preferred_pair = selected_cache[1]
    else:
        try:
            persisted = market_snapshot(ca)
            preferred_pair = (persisted or {}).get("pool_address")
        except Exception:
            preferred_pair = None
    if preferred_pair:
        selected = next((row for row in pools if str(row.get("id") or "") == str(preferred_pair)), None)
        if selected is None:
            # The tracked pool can temporarily disappear from search results.
            # Its persisted liquidity remains a selection hint, not a new quote.
            persisted = market_snapshot(ca) if not selected_cache else None
            if persisted and persisted.get("pool_address") == preferred_pair:
                selected = {"id": preferred_pair, "chain": "solana",
                            "liquidity_usd": persisted.get("liquidity_usd")}
    if selected is None:
        selected = max(pools, key=_pair_score)
    pair = str(selected.get("id") or "")
    _cache["selected-pool:" + ca] = (time.time(), pair)
    quote_pools = [selected]
    if not pair:
        return None
    quote_key = "paprika:display-pool:" + ca + ":" + pair
    quote = cached(quote_key, 4, lambda: _paprika_quote_from_pool(
        ca, pair, pool_rows=quote_pools, require_fresh=False))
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


def collect_candidates():
    addrs = []
    paths = ("/token-boosts/top/v1", "/token-boosts/latest/v1", "/token-profiles/latest/v1")
    def fetch(path):
        try:
            return dex_get(path)
        except Exception:
            return []
    # These independent discovery feeds used to run one after another, multiplying
    # their network timeout on a cold start. Fetch them together instead.
    with ThreadPoolExecutor(max_workers=3) as pool:
        feeds = list(pool.map(fetch, paths))
    for feed in feeds:
        if not isinstance(feed, list):
            continue
        for item in feed:
            if not isinstance(item, dict):
                continue
            address = item.get("tokenAddress")
            if item.get("chainId") == "solana" and address and address not in addrs:
                addrs.append(address)
    return addrs[:30]  # DexScreener allows up to 30 addresses per request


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
    addrs = collect_candidates()
    if not addrs:
        return []
    data = dex_get("/tokens/v1/solana/" + ",".join(addrs))
    pairs = data.get("pairs") or [] if isinstance(data, dict) else (data or [])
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
    sp = _sp_cached()
    if sp is None:
        cached_background("sol", 3, lambda: get_token(WSOL))
    for t in tokens:
        t["grad"] = graduation(t["ca"], t, sp)   # pump.fun curve progress for the coin tiles
    return tokens


# ---------- API ----------
@app.route("/api/sol")
def api_sol():
    t, warming, has_cache, quote_ts = cached_background("sol", 4, lambda: get_token(WSOL))
    actual_quote_ts = _number((t or {}).get("quote_ts")) if t else None
    age_basis = actual_quote_ts or quote_ts
    age_ms = max(0, int((time.time() - float(age_basis or 0)) * 1000)) if age_basis else 10**9
    fresh = bool(t and _number(t.get("price")) and t.get("price") > 0 and age_ms <= 12000)
    response = jsonify({"price": t["price"] if fresh else None,
                        "quote_age_ms": age_ms, "quote_stale": not fresh,
                        "refreshing": bool(warming), "available": bool(fresh)})
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


@app.route("/api/trending")
def api_trending():
    tokens, warming, _, _ = cached_background("trending", 45, build_trending, default=[], empty_ttl=5)
    scan_traction_background(tokens)
    response = jsonify(tokens)
    response.headers["X-Feed-Warming"] = "1" if warming else "0"
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.get("/api/traction-alerts")
def api_traction_alerts():
    # The same cached discovery scan powers cards and alerts; this avoids an API call per user.
    tokens, warming, _, _ = cached_background("trending", 45, build_trending, default=[], empty_ttl=5)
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
    """Return explicit MC availability without making needless per-token API calls.

    DexPaprika exposes FDV but does not provide circulating market cap in this
    integration. Since cards display MC only, querying every pool here would
    waste provider quota and slow other live quote requests without changing the
    displayed result. Never label FDV as MC.
    """
    raw = request.args.get("ca", "")
    cas = list(dict.fromkeys(x.strip() for x in raw.split(",") if CA_RE.match(x.strip())))[:30]
    quotes = {
        address: {"mcap": None, "fdv": None, "price": None, "liq": None,
                  "pair": None, "source": "DexPaprika",
                  "status": "market_cap_not_provided"}
        for address in cas
    }
    response = jsonify(quotes=quotes, checked_at=int(time.time()), source="DexPaprika")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/api/mcap/<ca>/refresh")
def api_mcap_refresh(ca):
    """Refresh price/liquidity from DexPaprika for the exact chart pool."""
    if not CA_RE.match(ca):
        return jsonify(error="Invalid contract address"), 400
    selected_pair = (request.args.get("pair") or "").strip() or None
    if not selected_pair:
        return jsonify(error="The chart pool is not identified. Reload the token page before refreshing its quote."), 409
    try:
        quote = fresh_verified_dexpaprika_quote(ca, selected_pair)
    except Exception as exc:
        _cache.pop("tok:" + ca, None)
        _backoff.pop("tok:" + ca, None)
        app.logger.info("Manual DexPaprika quote refresh unavailable for %s: %s", ca, exc)
        return jsonify(error="DexPaprika could not confirm a fresh quote for the selected pool. Previous values are cleared and paper orders are paused."), 503
    stamp = quote["quote_ts"]
    _cache["tok:" + ca] = (stamp, quote)
    for key in tuple(_cache):
        if key.startswith("profile-prices:") and ca in key:
            _cache.pop(key, None)
        elif key.startswith("px:") and ca in key:
            _cache.pop(key, None)
    response = jsonify(
        price=quote.get("price"), mcap=None, mcap_source="Not provided by DexPaprika",
        liq=quote.get("liq"), liq_source="DexPaprika", fdv=quote.get("fdv"),
        fdv_source=quote.get("fdv_source"), pair=quote.get("pair"),
        source="DexPaprika", quote_source="DexPaprika", chart_source="DexScreener",
        quote_stale=False, quote_executable=True, ts=stamp, price_ts=quote.get("price_ts"),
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
        if quote_age_ms <= 10000 and source_age_ms is not None and source_age_ms <= 10000:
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
                         and current_age is not None and current_age <= 10000)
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
    t, warming, has_cache, quote_ts = cached_background(key, 2.2, lambda: get_token(ca))
    if not has_cache:
        failure = _background_refresh_errors.get(key)
        if failure and time.time() - failure[0] <= 10:
            response = jsonify({
                "error": "The market-data provider did not return a usable quote. The app is retrying; no old price will be used.",
                "provider_detail": failure[1],
                "retry_after_ms": 3000,
            })
            response.status_code = 503
        else:
            response = jsonify({"loading": True, "retry_after_ms": 1200})
            response.status_code = 202
        response.headers["Cache-Control"] = "no-store, no-cache, max-age=0"
        response.headers["Retry-After"] = "3"
        return response
    if not t and warming:
        response = jsonify({"loading": True, "retry_after_ms": 1500})
        response.status_code = 202
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response
    if not t:
        return jsonify({"error": "Token not found on Solana"}), 404
    t = dict(t)
    t["ts"] = quote_ts if quote_ts is not None else time.time()
    fetch_age = max(0.0, time.time() - t["ts"])
    source_age = max(0.0, time.time() - float(t.get("price_ts") or 0)) if t.get("price_ts") else 10**9
    t["quote_age_ms"] = int(fetch_age * 1000)
    t["provider_price_age_ms"] = int(source_age * 1000)
    t["quote_stale"] = bool(fetch_age > 10 or source_age > PAPRIKA_MAX_PRICE_AGE)
    t["refreshing"] = warming
    t["data_source"] = t.get("quote_source") or "DexPaprika"
    t["quote_executable"] = bool(
        not t["quote_stale"] and _number(t.get("price")) and t["price"] > 0
        and _number(t.get("liq")) and t["liq"] > 0
    )
    t["mcap_source"] = t.get("mcap_source") or "Not provided by DexPaprika"
    t["max_buy_usd"] = (t["liq"] * MAX_BUY_LIQ_PCT) if t.get("liq") else None
    try:
        add_extras(t, ca)
    except Exception:
        app.logger.exception("Could not add token history for %s", ca)
    response = jsonify(t)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


# ---------- Database & accounts ----------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "sol_demo.db")
START_SOL = 1.0          # every new account starts with 1 demo SOL
MIN_BUY_SOL = 0.01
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


app.secret_key = os.environ.get("SECRET_KEY") or _load_secret()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "0") == "1",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))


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
                pnl DOUBLE PRECISION, pnl_pct DOUBLE PRECISION, ts BIGINT NOT NULL,
                mcap DOUBLE PRECISION, entry_mcap DOUBLE PRECISION,
                fee_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
                fee_sol DOUBLE PRECISION NOT NULL DEFAULT 0)""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user ON trades(user_id, ts)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user_ca_id ON trades(user_id, ca, id)")
            # Persistent latest market observations let open demo positions be
            # tracked by the backend even when no user's token page is mounted.
            con.execute("""CREATE TABLE IF NOT EXISTS market_snapshots(
                mint TEXT PRIMARY KEY, pool_address TEXT, price_usd DOUBLE PRECISION,
                market_cap DOUBLE PRECISION, market_cap_type TEXT NOT NULL DEFAULT 'Unavailable',
                fdv DOUBLE PRECISION, liquidity_usd DOUBLE PRECISION, volume_24h DOUBLE PRECISION,
                source TEXT NOT NULL, source_updated_at DOUBLE PRECISION,
                fetched_at DOUBLE PRECISION NOT NULL, status TEXT NOT NULL,
                last_error TEXT)""")
            con.execute("ALTER TABLE market_snapshots ADD COLUMN IF NOT EXISTS market_cap_source TEXT")
            con.execute("ALTER TABLE market_snapshots ADD COLUMN IF NOT EXISTS liquidity_source TEXT")
            con.execute("ALTER TABLE market_snapshots ADD COLUMN IF NOT EXISTS volume_source TEXT")
            con.execute("CREATE INDEX IF NOT EXISTS idx_market_snapshots_fetched ON market_snapshots(fetched_at)")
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
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS exit_reason TEXT")
            con.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_price_usd DOUBLE PRECISION")
            con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name TEXT")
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
    CREATE TABLE IF NOT EXISTS market_snapshots(
        mint TEXT PRIMARY KEY, pool_address TEXT, price_usd REAL,
        market_cap REAL, market_cap_type TEXT NOT NULL DEFAULT 'Unavailable',
        fdv REAL, liquidity_usd REAL, volume_24h REAL,
        source TEXT NOT NULL, source_updated_at REAL,
        market_cap_source TEXT, liquidity_source TEXT, volume_source TEXT,
        fetched_at REAL NOT NULL, status TEXT NOT NULL, last_error TEXT);
    CREATE INDEX IF NOT EXISTS idx_market_snapshots_fetched ON market_snapshots(fetched_at);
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
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS rewards(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        day TEXT NOT NULL, user_id INTEGER NOT NULL, place INTEGER NOT NULL,
        sol REAL NOT NULL, profit_sol REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS reward_settlements(
        day TEXT PRIMARY KEY, settled_at INTEGER NOT NULL, winner_count INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS token_ath(ca TEXT PRIMARY KEY, price REAL NOT NULL, ts INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS token_ath_v2(ca TEXT PRIMARY KEY, price REAL NOT NULL, ts INTEGER NOT NULL, pair_address TEXT);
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
                             ("trades", "exit_reason", "TEXT"),
                             ("trades", "entry_price_usd", "REAL"),
                             ("trades", "note", "TEXT NOT NULL DEFAULT ''"),
                             ("trades", "fee_usd", "REAL NOT NULL DEFAULT 0"),
                             ("trades", "fee_sol", "REAL NOT NULL DEFAULT 0"),
                             ("market_snapshots", "market_cap_source", "TEXT"),
                             ("market_snapshots", "liquidity_source", "TEXT"),
                             ("market_snapshots", "volume_source", "TEXT"),
                             ("tip_notifications", "note", "TEXT NOT NULL DEFAULT ''"),
                             ("tip_notifications", "sol_price", "REAL NOT NULL DEFAULT 0"),
                             ("users", "display_name", "TEXT"),
                             ("users", "bio", "TEXT"),
                             ("users", "avatar", "TEXT"),
                             ("users", "active_seconds", "INTEGER NOT NULL DEFAULT 0"),
                             ("users", "streak_days", "INTEGER NOT NULL DEFAULT 0"),
                             ("users", "last_active_day", "TEXT"),
                             ("users", "last_active_ping", "INTEGER NOT NULL DEFAULT 0"),
                             ("users", "profile_theme", "TEXT NOT NULL DEFAULT 'theme_slate'")):
        have = [r["name"] for r in con.execute("PRAGMA table_info(%s)" % table)]
        if col not in have:
            con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, decl))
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


# ---------- Persistent open-position market tracker ----------
# A single backend worker refreshes shared mint/pool observations regardless
# of whether any browser has the token page open. The persistent table is the
# reconnect/restart source of truth; per-user requests only read its snapshots.
POSITION_TRACK_INTERVAL = 15
POSITION_TRACK_BATCH = 4  # 4 pool detail reads per 15s ~= 16/minute before first-time discovery
_market_tracker_lock = threading.Lock()
_market_tracker_started = False


def _load_market_snapshots(con, mints):
    addresses = list(dict.fromkeys(str(x) for x in mints if CA_RE.match(str(x))))
    if not addresses:
        return {}
    marks = {}
    # Keep a bounded placeholder count. Positions are normally much smaller;
    # the chunking also avoids SQLite's older 999-parameter limit.
    for start in range(0, len(addresses), 400):
        chunk = addresses[start:start + 400]
        placeholders = ",".join("?" for _ in chunk)
        rows = con.execute(
            "SELECT * FROM market_snapshots WHERE mint IN (%s)" % placeholders,
            tuple(chunk)).fetchall()
        for row in rows:
            marks[str(row["mint"])] = dict(row)
    return marks


def market_snapshot(mint):
    """Read one persisted observation without causing an upstream request."""
    if not CA_RE.match(str(mint or "")):
        return None
    con = db()
    try:
        row = con.execute("SELECT * FROM market_snapshots WHERE mint=?", (mint,)).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def market_snapshot_view(record):
    """Serialize a stored mark with freshness recalculated at read time."""
    if not record:
        return None
    now = time.time()
    fetched_at = _number(record.get("fetched_at"))
    source_ts = _number(record.get("source_updated_at"))
    fetch_age = max(0.0, now - fetched_at) if fetched_at else None
    source_age = max(0.0, now - source_ts) if source_ts else None
    price = _number(record.get("price_usd"))
    if price is None or price <= 0:
        status = "unavailable"
    elif fetch_age is None or source_age is None or fetch_age > 60 or source_age > 60:
        status = "stale"
    elif fetch_age > 30 or source_age > PAPRIKA_MAX_PRICE_AGE:
        status = "delayed"
    else:
        status = "live"
    return {
        "mint": record.get("mint"), "pool_address": record.get("pool_address"),
        "price_usd": price, "market_cap": _number(record.get("market_cap")),
        "market_cap_type": record.get("market_cap_type") or "Unavailable",
        "market_cap_source": record.get("market_cap_source"),
        "fdv": _number(record.get("fdv")),
        "liquidity_usd": _number(record.get("liquidity_usd")),
        "liquidity_source": record.get("liquidity_source"),
        "volume_24h": _number(record.get("volume_24h")),
        "volume_source": record.get("volume_source"),
        "source": record.get("source"), "source_updated_at": source_ts,
        "last_updated_at": fetched_at, "data_age_seconds": fetch_age,
        "source_age_seconds": source_age, "status": status,
    }


def _upsert_market_snapshot(con, observation):
    """Upsert one source-stamped observation on an existing DB connection."""
    con.execute("""INSERT INTO market_snapshots
        (mint,pool_address,price_usd,market_cap,market_cap_type,market_cap_source,
         fdv,liquidity_usd,liquidity_source,volume_24h,volume_source,source,
         source_updated_at,fetched_at,status,last_error)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(mint) DO UPDATE SET
         pool_address=excluded.pool_address,
         price_usd=excluded.price_usd,
         market_cap=excluded.market_cap,
         market_cap_type=excluded.market_cap_type,
         market_cap_source=excluded.market_cap_source,
         fdv=excluded.fdv,
         liquidity_usd=excluded.liquidity_usd,
         liquidity_source=excluded.liquidity_source,
         volume_24h=excluded.volume_24h,
         volume_source=excluded.volume_source,
         source=excluded.source,
         source_updated_at=excluded.source_updated_at,
         fetched_at=excluded.fetched_at,
         status=excluded.status,
         last_error=NULL
        WHERE excluded.source_updated_at >= COALESCE(market_snapshots.source_updated_at,0)""",
        (observation["mint"], observation.get("pool_address"), observation.get("price_usd"),
         observation.get("market_cap"), observation.get("market_cap_type") or "Unavailable",
         observation.get("market_cap_source"), observation.get("fdv"),
         observation.get("liquidity_usd"), observation.get("liquidity_source"),
         observation.get("volume_24h"), observation.get("volume_source"),
         observation.get("source") or "dexpaprika", observation.get("source_updated_at"),
         observation.get("fetched_at") or time.time(), observation.get("status") or "stale", None))


def _persist_market_snapshot(observation):
    con = db()
    try:
        _upsert_market_snapshot(con, observation)
    finally:
        con.close()


def _dexscreener_exact_pool_metrics(mint, pair_address):
    """Return DexScreener metrics only when its pool address exactly matches."""
    if not pair_address:
        return None

    def fetch():
        payload = dex_get("/token-pairs/v1/solana/" + mint)
        rows = payload if isinstance(payload, list) else []
        match = next((row for row in rows
                      if str(row.get("chainId") or "").lower() == "solana"
                      and str(row.get("pairAddress") or "") == pair_address
                      and mint in (str((row.get("baseToken") or {}).get("address") or ""),
                                   str((row.get("quoteToken") or {}).get("address") or ""))), None)
        return match

    try:
        return cached("dexscreener:exact-pool:" + pair_address, 15, fetch)
    except Exception as exc:
        app.logger.debug("DexScreener exact-pool metrics unavailable for %s: %s", pair_address, exc)
        return None


def _fetch_position_observation(mint, existing=None):
    """Fetch one exact pool observation. Never average or silently switch pools."""
    existing = existing or {}
    pair = str(existing.get("pool_address") or "").strip()
    pool_summary = None
    if not pair:
        pools = _paprika_pools_for_token(mint)
        if not pools:
            raise RuntimeError("No indexed DexPaprika pool is available for this mint")
        pool_summary = max(pools, key=_pair_score)
        pair = str(pool_summary.get("id") or "")
    if not pair or not CA_RE.match(pair):
        raise RuntimeError("The tracked pool address is invalid")

    detail = paprika_get("/networks/solana/pools/" + pair)
    if str(detail.get("id") or "") != pair or str(detail.get("chain") or "").lower() != "solana":
        raise RuntimeError("DexPaprika returned a different pool or network")
    base_id = str(detail.get("base_token_id") or "")
    quote_id = str(detail.get("quote_token_id") or "")
    if mint not in (base_id, quote_id):
        raise RuntimeError("The tracked pool no longer contains this mint")
    token_meta = next((token for token in (detail.get("tokens") or [])
                       if str(token.get("id") or "") == mint), None)
    if not token_meta:
        raise RuntimeError("The tracked pool response omitted token metadata")

    base_usd = _number(detail.get("last_price_usd"))
    base_to_quote = _number(detail.get("last_price"))
    if base_id == mint:
        price = base_usd
    else:
        price = (base_usd / base_to_quote) if base_usd and base_to_quote and base_to_quote > 0 else None
    if not price or price <= 0:
        raise RuntimeError("The tracked pool has no positive USD price")

    price_ts = _parse_source_timestamp(detail.get("price_time"))
    if price_ts is None:
        raise RuntimeError("The tracked pool has no provider price timestamp")
    now = time.time()
    source_age = max(0.0, now - price_ts)
    status = "live" if source_age <= PAPRIKA_MAX_PRICE_AGE else (
        "delayed" if source_age <= 60 else "stale")

    h24 = detail.get("24h") if isinstance(detail.get("24h"), dict) else {}
    dex_pair = _dexscreener_exact_pool_metrics(mint, pair)
    ds_mcap = _number((dex_pair or {}).get("marketCap"))
    ds_liquidity = liq(dex_pair or {}) if dex_pair else None
    ds_volume_raw = ((dex_pair or {}).get("volume") or {}).get("h24") if dex_pair else None
    ds_volume = _number(ds_volume_raw) if ds_volume_raw is not None else None
    paprika_liquidity = liq(detail)
    if paprika_liquidity is None and pool_summary is not None:
        paprika_liquidity = liq(pool_summary)
    liquidity = ds_liquidity if ds_liquidity is not None else paprika_liquidity
    fdv = _number((dex_pair or {}).get("fdv")) or _number(token_meta.get("fdv"))
    volume_24h = ds_volume if ds_volume is not None else _number(h24.get("volume_usd"))
    observation = {
        "mint": mint,
        "pool_address": pair,
        "price_usd": price,
        # A market cap is accepted only from the exact same DEX Screener pool.
        # FDV remains separately labelled and is never substituted for MC.
        "market_cap": ds_mcap if ds_mcap and ds_mcap > 0 else None,
        "market_cap_type": ("MC" if ds_mcap and ds_mcap > 0 else
                            ("FDV (est.)" if fdv and fdv > 0 else "Unavailable")),
        "market_cap_source": "DexScreener" if ds_mcap and ds_mcap > 0 else None,
        "fdv": fdv,
        "liquidity_usd": liquidity,
        "liquidity_source": "DexScreener" if ds_liquidity is not None else (
            "DexPaprika" if paprika_liquidity is not None else None),
        "volume_24h": volume_24h,
        "volume_source": "DexScreener" if ds_volume is not None else (
            "DexPaprika" if volume_24h is not None else None),
        "source": "dexpaprika",
        "source_updated_at": price_ts,
        "fetched_at": now,
        "status": status,
    }
    mark = {
        "ca": mint, "pair": pair, "price": price, "mcap": None, "fdv": fdv,
        "liq": liquidity, "vol": {"h24": observation["volume_24h"]},
        "quote_ts": now, "price_ts": price_ts,
        "quote_age_ms": 0, "provider_price_age_ms": int(source_age * 1000),
        "quote_stale": status != "live", "quote_source": "DexPaprika",
        "data_source": "DexPaprika", "source_updated_at": detail.get("price_time"),
    }
    return observation, mark


def track_open_positions_once():
    """Refresh a bounded batch of unique mints, shared across all demo accounts."""
    con = db()
    try:
        rows = con.execute("SELECT DISTINCT ca FROM positions WHERE tokens>0 ORDER BY ca").fetchall()
        mints = [str(row["ca"]) for row in rows if CA_RE.match(str(row["ca"] or ""))]
        persisted = _load_market_snapshots(con, mints)
    finally:
        con.close()
    if not mints:
        return 0

    # Oldest observations are refreshed first, so a larger set is serviced in
    # a fair round-robin instead of repeatedly favouring the first token.
    mints.sort(key=lambda mint: float((persisted.get(mint) or {}).get("fetched_at") or 0))
    batch = mints[:POSITION_TRACK_BATCH]
    updated = 0
    for mint in batch:
        try:
            observation, mark = _fetch_position_observation(mint, persisted.get(mint))
            _persist_market_snapshot(observation)
            cache_key = "paprika:mark:" + mint
            previous = _cache.get(cache_key)
            previous_ts = _number((previous[1] or {}).get("price_ts")) if previous else None
            # Do not let an older provider observation overwrite a newer tick.
            if previous_ts is None or observation["source_updated_at"] >= previous_ts:
                _cache[cache_key] = (time.time(), mark)
            updated += 1
        except Exception as exc:
            app.logger.debug("Open-position market refresh skipped for %s: %s", mint, exc)
    return updated


def start_market_position_tracker():
    """Start exactly one in-process tracker for this single-worker deployment."""
    global _market_tracker_started
    with _market_tracker_lock:
        if _market_tracker_started:
            return
        _market_tracker_started = True

    def run():
        while True:
            try:
                track_open_positions_once()
            except Exception:
                app.logger.exception("Open-position market tracker cycle failed")
            time.sleep(POSITION_TRACK_INTERVAL)

    threading.Thread(target=run, name="open-position-market-tracker", daemon=True).start()


class TradeError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.msg = msg
        self.code = code


def cache_age(key):
    hit = _cache.get(key)
    return time.time() - hit[0] if hit else 1e9


def sol_price():
    """Cached SOL/USD reference from an indexed Solana pool; reject old observations."""
    try:
        snapshot = cached("sol", 4, lambda: _sol_usd_pool_quote(force_pools=False))
        if not snapshot or not _number(snapshot.get("price")):
            return None
        price_ts = _number(snapshot.get("price_ts"))
        if price_ts is None or time.time() - price_ts > PAPRIKA_MAX_PRICE_AGE:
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

            mark = cached(key, 6, fetch_mark)
            if not isinstance(mark, dict) or not mark:
                return ca, None
            mark = dict(mark)
            age = max(0.0, time.time() - (_cache.get(key) or (0,))[0])
            source_ts = _number(mark.get("price_ts"))
            source_age = max(0.0, time.time() - source_ts) if source_ts else 10**9
            mark["quote_age_ms"] = int(age * 1000)
            mark["provider_price_age_ms"] = int(source_age * 1000)
            mark["quote_ts"] = time.time() - age
            mark["quote_stale"] = age > 10 or source_age > PAPRIKA_MAX_PRICE_AGE
            return ca, mark
        except Exception as exc:
            app.logger.debug("Portfolio mark unavailable for %s: %s", ca, exc)
            _cache.pop(key, None)
            _cache.pop("paprika:pools:" + ca, None)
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
        mark and not mark.get("quote_stale") and token_age is not None and token_age <= 10000
        and _number(mark.get("price")) and _number(mark.get("price")) > 0
        and _number(mark.get("liq")) and _number(mark.get("liq")) > 0
        and _number(mark.get("provider_price_age_ms")) is not None
        and _number(mark.get("provider_price_age_ms")) <= PAPRIKA_MAX_PRICE_AGE * 1000
        and sol_usd and sol_usd > 0 and cache_age("sol") <= 10
    )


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
    """Return persistent backend-tracked marks, including explicit stale states."""
    user = con.execute("SELECT sol,start_sol FROM users WHERE id=?", (uid,)).fetchone()
    rows = con.execute("SELECT * FROM positions WHERE user_id=? AND tokens>0", (uid,)).fetchall()
    cas = sorted({r["ca"] for r in rows})
    if not cas:
        return {"sol": user["sol"], "total_sol": user["sol"], "positions": [],
                "start_sol": user["start_sol"], "valuation_pending": False,
                "unpriced_positions": 0, "valuation_complete": True}

    persisted = _load_market_snapshots(con, cas)
    sol_cache = _cache.get("sol")
    sp = _sp_cached()
    sol_cache_age = max(0.0, time.time() - float(sol_cache[0])) if sol_cache else 10**9
    sol_source_ts = _number((sol_cache[1] or {}).get("price_ts")) if sol_cache else None
    sol_source_age = max(0.0, time.time() - sol_source_ts) if sol_source_ts else 10**9
    sol_is_current = bool(sp and sp > 0 and sol_cache_age <= 10 and sol_source_age <= PAPRIKA_MAX_PRICE_AGE)

    positions, total, unpriced = [], float(user["sol"] or 0), 0
    now = time.time()
    for row in rows:
        raw = persisted.get(row["ca"])
        fetched_at = _number(raw.get("fetched_at")) if raw else None
        source_ts = _number(raw.get("source_updated_at")) if raw else None
        fetch_age = max(0.0, now - fetched_at) if fetched_at else None
        source_age = max(0.0, now - source_ts) if source_ts else None
        price = _number(raw.get("price_usd")) if raw else None
        liquidity = _number(raw.get("liquidity_usd")) if raw else None
        if price is None or price <= 0:
            status = "unavailable"
        elif fetch_age is None or source_age is None or fetch_age > 60 or source_age > 60:
            status = "stale"
        elif fetch_age > 30 or source_age > PAPRIKA_MAX_PRICE_AGE:
            status = "delayed"
        else:
            status = "live"

        # Preserve the last observed value on the card, but only include it in
        # the portfolio total while both token and SOL references are current.
        value_usd = float(row["tokens"]) * price if price and price > 0 else None
        pnl_usd = value_usd - float(row["cost_usd"] or 0) if value_usd is not None else None
        value = (value_usd / sp) if value_usd is not None and sp and sp > 0 else None
        pnl = value - float(row["cost_sol"] or 0) if value is not None else None
        # Portfolio valuation needs a fresh token price and a fresh SOL/USD
        # conversion reference. Liquidity is a trading constraint, not a
        # prerequisite for marking an already-open position to market.
        valuation_status = status
        if status != "unavailable" and not sol_is_current:
            valuation_status = "stale"
        current_for_total = bool(status == "live" and price and price > 0 and sol_is_current and value is not None)
        if current_for_total:
            total += value
        else:
            unpriced += 1

        positions.append({
            "ca": row["ca"], "symbol": row["symbol"], "name": row["name"], "image": row["image"],
            "tokens": row["tokens"], "cost_sol": row["cost_sol"], "cost_usd": row["cost_usd"],
            "price": price, "price_usd": price,
            "market_cap": _number(raw.get("market_cap")) if raw else None,
            "market_cap_type": (raw.get("market_cap_type") if raw else None) or "Unavailable",
            "fdv": _number(raw.get("fdv")) if raw else None,
            "liquidity_usd": liquidity,
            "liquidity_source": raw.get("liquidity_source") if raw else None,
            "market_cap_source": raw.get("market_cap_source") if raw else None,
            "pool_address": raw.get("pool_address") if raw else None,
            "source": raw.get("source") if raw else None,
            "source_updated_at": source_ts,
            "last_updated_at": fetched_at,
            "data_age_seconds": fetch_age,
            "source_age_seconds": source_age,
            "price_status": status,
            "sol_reference_status": "live" if sol_is_current else "stale",
            "sol_source_age_seconds": sol_source_age,
            "value_usd": value_usd, "pnl_usd": pnl_usd,
            "value_sol": value, "pnl_sol": pnl,
            "pnl_pct": (pnl_usd / float(row["cost_usd"]) * 100)
                if pnl_usd is not None and float(row["cost_usd"] or 0) > 0 else (
                    (pnl / float(row["cost_sol"]) * 100)
                    if pnl is not None and float(row["cost_sol"] or 0) > 0 else None),
            "valuation_status": valuation_status,
        })

    positions.sort(key=lambda position: position["value_sol"] if position["value_sol"] is not None else -1,
                   reverse=True)
    return {"sol": user["sol"], "total_sol": total, "positions": positions,
            "start_sol": user["start_sol"], "valuation_pending": any(p["valuation_status"] == "unavailable" for p in positions),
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
            "INSERT INTO users(username, pw_hash, sol, created_at) VALUES(?,?,?,?) RETURNING id",
            (name, generate_password_hash(pw), START_SOL, int(time.time())))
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
    saved = market_snapshot(ca)
    market = market_snapshot_view(saved) if saved else None
    return jsonify(tokens=r["tokens"], cost_sol=r["cost_sol"], cost_usd=r["cost_usd"],
                   sl_pct=r["sl_pct"], tp_pct=r["tp_pct"], market_snapshot=market)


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

    sl_pct, err = parse_level("sl_pct", 0.5, 99.0)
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
        con.execute("UPDATE users SET sol=sol+? WHERE id=?", (net_sol, uid))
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
        con.execute("UPDATE users SET sol=sol+? WHERE id=?", (amount, uid))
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
                        con.execute("UPDATE users SET sol=sol+? WHERE id=?", (prize, w["user_id"]))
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


# ---- Pool ATH from indexed daily history ----
# DexScreener exposes live snapshots, not a token ATH field. We use the selected pool's
# indexed OHLC history and separately retain prices observed by this app. The old
# token_ath table is intentionally not read: it was populated from one truncated page.
_ath_mem = {}
_ath_meta = {}
_ath_inflight = set()
_ath_lock = threading.Lock()


def _ath_stored(ca):
    if ca not in _ath_mem:
        con = db()
        try:
            r = con.execute("SELECT price, pair_address FROM token_ath_v2 WHERE ca=?", (ca,)).fetchone()
        finally:
            con.close()
        _ath_mem[ca] = (r["price"], r["pair_address"]) if r else (0.0, None)
    return _ath_mem[ca][0]


def _ath_save(ca, price, pair=None):
    """Persist the high for the currently selected pool, never carry another pool's ATH forward."""
    price = _number(price)
    if not price or price <= 0:
        return
    old_price = _ath_stored(ca)
    old_pair = _ath_mem.get(ca, (old_price, None))[1]
    pair_changed = bool(pair and old_pair and pair != old_pair)
    if price <= old_price and not pair_changed:
        # Attach the selected pair to a legacy/incomplete cache row without lowering its high.
        if pair and not old_pair:
            _ath_mem[ca] = (old_price, pair)
            con = db()
            try:
                con.execute("UPDATE token_ath_v2 SET pair_address=? WHERE ca=? AND pair_address IS NULL", (pair, ca))
            finally:
                con.close()
        return
    value = price if pair_changed or price > old_price else old_price
    _ath_mem[ca] = (value, pair or old_pair)
    con = db()
    try:
        if pair_changed:
            con.execute("""INSERT INTO token_ath_v2(ca, price, ts, pair_address) VALUES(?,?,?,?)
                           ON CONFLICT(ca) DO UPDATE SET price=excluded.price, ts=excluded.ts,
                           pair_address=excluded.pair_address""",
                        (ca, value, int(time.time()), pair))
        else:
            con.execute("""INSERT INTO token_ath_v2(ca, price, ts, pair_address) VALUES(?,?,?,?)
                           ON CONFLICT(ca) DO UPDATE SET price=excluded.price, ts=excluded.ts,
                           pair_address=COALESCE(excluded.pair_address, token_ath_v2.pair_address)
                           WHERE excluded.price > token_ath_v2.price""",
                        (ca, value, int(time.time()), pair))
    finally:
        con.close()


def _fetch_ohlcv_ath(ca, pair, created_ms=None):
    """Read the largest public daily-history page for the selected pool.

    GeckoTerminal's public API is cached and rate-limited. One 1,000-candle
    request is the best balance: it covers roughly 2.7 years of daily history
    without hammering the public endpoint. Older pools are explicitly marked
    partial rather than pretending the first page is a verified lifetime high.
    """
    highest = 0.0
    complete = False
    try:
        params = {"aggregate": 1, "limit": 1000, "currency": "usd"}
        r = http_session().get(
            f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pair}/ohlcv/day",
            params=params,
            headers={"Accept": "application/json;version=20230203", "User-Agent": "sol-demo/1.0"},
            timeout=7)
        r.raise_for_status()
        rows = r.json().get("data", {}).get("attributes", {}).get("ohlcv_list", [])
        for candle in rows:
            if len(candle) >= 3:
                highest = max(highest, _number(candle[2]) or 0.0)
        if rows:
            oldest = min(int(candle[0]) for candle in rows)
            created_sec = int(created_ms / 1000) if created_ms else 0
            complete = len(rows) < 1000 or (created_sec and oldest <= created_sec + 86400)
        else:
            # Empty history is not a successful lifetime-high scan.
            complete = False
        if highest > 0:
            _ath_save(ca, highest, pair)
        _ath_meta[ca] = {"pair": pair, "complete": bool(complete),
                         "checked_at": time.time(), "rows": len(rows)}
    except Exception:
        app.logger.debug("Pool ATH history temporarily unavailable for %s", ca, exc_info=True)
    finally:
        _ath_inflight.discard(ca)


def ath_value(ca, pair, price, created_ms=None):
    meta = _ath_meta.get(ca) or {}
    pair_changed = pair and meta.get("pair") and meta.get("pair") != pair
    if pair and ca not in _ath_inflight and (pair_changed or cache_age("athchk:" + ca) > 3600):
        _cache["athchk:" + ca] = (time.time(), True)
        _ath_inflight.add(ca)
        threading.Thread(target=_fetch_ohlcv_ath, args=(ca, pair, created_ms), daemon=True).start()
    _ath_save(ca, price, pair)
    return _ath_stored(ca)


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
        cached_background("sol", 3, lambda: get_token(WSOL))
    price = t["price"]
    supply = (t["mcap"] / price) if (t.get("mcap") and price) else None
    ath = ath_value(ca, t.get("pair"), price, t.get("created"))
    t["ath"] = ath or None
    t["ath_mcap"] = ath * supply if (ath and supply) else None
    ath_meta = _ath_meta.get(ca) or {}
    t["ath_history_ready"] = bool(ath_meta.get("checked_at"))
    t["ath_history_complete"] = bool(ath_meta.get("complete"))
    t["ath_history_rows"] = int(ath_meta.get("rows") or 0)
    t["ath_source"] = "GeckoTerminal pool OHLCV + prices observed by this app"
    t["from_ath"] = (price / ath - 1) * 100 if (ath and price) else None
    t["grad"] = graduation(ca, t, sp)


# ---------- Trading ----------
@app.post("/api/trade")
def api_trade():
    """Execute a paper trade from an uncached exact-pool quote; charge a $0.10 demo fee."""
    d = request.get_json(silent=True) or {}
    ca = str(d.get("ca", ""))
    side = d.get("side")
    unit = "USD" if d.get("unit") == "USD" else "SOL"
    pair_hint = str(d.get("pair") or "").strip() or None
    try:
        amount = float(d.get("amount"))
    except (TypeError, ValueError):
        return jsonify(error="Enter a valid amount"), 400
    if not CA_RE.match(ca) or side not in ("buy", "sell") or not math.isfinite(amount) or amount <= 0:
        return jsonify(error="Invalid order"), 400
    if not session.get("uid"):
        return jsonify(error="Log in first"), 401
    if not pair_hint:
        return jsonify(error="The selected chart pool is missing. Reload the token page before placing an order."), 409

    # A simulated fill uses an uncached DexPaprika read for the exact selected pool.
    # DexScreener supplies the embedded chart only; no token-wide price fallback.
    try:
        t = fresh_verified_dexpaprika_quote(ca, pair_hint)
        sp = fresh_sol_usd_price()
        if not sp or cache_age("sol") > 5:
            raise RuntimeError("A fresh SOL/USD quote is unavailable")
        quote_ts = t["quote_ts"]
    except Exception as exc:
        app.logger.info("Trade quote rejected for %s: %s", ca, exc)
        return jsonify(error="No verifiable current quote is available for this pool. Trading is paused; refresh the quote and try again."), 503

    price = t["price"]
    mcap = t.get("mcap")
    supply = (mcap / price) if mcap and price else None
    fee_usd = 0.10
    fee_sol = fee_usd / sp
    con = db()
    _cache["tok:" + ca] = (quote_ts, t)
    try:
        con.execute("BEGIN")
        user_sql = "SELECT * FROM users WHERE id=?"
        if isinstance(con, PostgresConnection):
            user_sql += " FOR UPDATE"
        user = con.execute(user_sql, (session["uid"],)).fetchone()
        if not user:
            raise TradeError("Log in first", 401)
        # The source API has no upstream update timestamp. We can at least make
        # sure our own selected-pool response and SOL/USD reference did not age
        # while waiting for a database lock.
        price_ts = _number(t.get("price_ts"))
        if (time.time() - quote_ts > 5 or cache_age("sol") > 5 or price_ts is None
                or time.time() - price_ts > PAPRIKA_MAX_PRICE_AGE):
            raise TradeError("The selected-pool quote expired before the order could be recorded. Refresh and try again.", 503)

        if side == "buy":
            principal_sol = amount if unit == "SOL" else amount / sp
            if principal_sol < MIN_BUY_SOL:
                raise TradeError("Minimum buy is %.2f SOL" % MIN_BUY_SOL)
            total_debit = principal_sol + fee_sol
            if total_debit > float(user["sol"] or 0) + 1e-9:
                raise TradeError("Not enough demo SOL for this buy plus the $0.10 simulated fee")
            usd_principal = principal_sol * sp
            max_usd = t["liq"] * MAX_BUY_LIQ_PCT
            if usd_principal > max_usd:
                raise TradeError("Too big for this pool's liquidity. Max buy is about $%d" % int(max_usd))
            tokens = usd_principal / price
            cost_sol = principal_sol + fee_sol
            cost_usd = usd_principal + fee_usd
            pnl = pnl_pct = None
            entry_mc = mcap
            con.execute("UPDATE users SET sol=sol-? WHERE id=?", (total_debit, user["id"]))
            trade_values = (user["id"], ca, t["symbol"], t["name"], t["image"], tokens, cost_sol, cost_usd)
            if isinstance(con, PostgresConnection):
                con.execute("""
                    INSERT INTO positions AS p
                    (user_id, ca, symbol, name, image, tokens, cost_sol, cost_usd)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(user_id, ca) DO UPDATE SET
                        tokens=p.tokens+EXCLUDED.tokens, cost_sol=p.cost_sol+EXCLUDED.cost_sol,
                        cost_usd=p.cost_usd+EXCLUDED.cost_usd, symbol=EXCLUDED.symbol,
                        name=EXCLUDED.name, image=EXCLUDED.image
                """, trade_values)
            else:
                con.execute("""
                    INSERT INTO positions
                    (user_id, ca, symbol, name, image, tokens, cost_sol, cost_usd)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(user_id, ca) DO UPDATE SET
                        tokens=tokens+excluded.tokens, cost_sol=cost_sol+excluded.cost_sol,
                        cost_usd=cost_usd+excluded.cost_usd, symbol=excluded.symbol,
                        name=excluded.name, image=excluded.image
                """, trade_values)
            sol_amount = principal_sol
            usd = usd_principal
            net_sol = total_debit
        else:
            pos = con.execute("SELECT * FROM positions WHERE user_id=? AND ca=?",
                              (user["id"], ca)).fetchone()
            if not pos or pos["tokens"] <= 0:
                raise TradeError("You don't hold this token")
            pct = min(amount, 100.0)
            tokens = pos["tokens"] if pct >= 100 else pos["tokens"] * pct / 100
            frac = tokens / pos["tokens"]
            gross_usd = tokens * price
            gross_sol = gross_usd / sp
            net_sol = gross_sol - fee_sol
            if net_sol <= 0:
                raise TradeError("This sale is too small to cover the $0.10 simulated fee")
            sol_amount = net_sol
            usd = net_sol * sp
            cost_part = pos["cost_sol"] * frac
            pnl = net_sol - cost_part
            pnl_pct = (pnl / cost_part * 100) if cost_part > 0 else 0.0
            avg_entry = (pos["cost_usd"] / pos["tokens"]) if pos["cost_usd"] > 0 else None
            entry_mc = avg_entry * supply if (avg_entry and supply) else None
            if pct >= 100:
                con.execute("DELETE FROM positions WHERE user_id=? AND ca=?", (user["id"], ca))
            else:
                con.execute("UPDATE positions SET tokens=tokens-?, cost_sol=cost_sol-?, cost_usd=cost_usd-? WHERE user_id=? AND ca=?",
                            (tokens, cost_part, pos["cost_usd"] * frac, user["id"], ca))
            con.execute("UPDATE users SET sol=sol+? WHERE id=?", (net_sol, user["id"]))

        trade_ts = int(time.time())
        entry_price = (avg_entry if side == "sell" else price)
        con.execute("""INSERT INTO trades(user_id,ca,symbol,image,side,tokens,price_usd,
                       sol,sol_price,pnl_sol,pnl_pct,ts,mcap,entry_mcap,entry_price_usd,fee_usd,fee_sol)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (user["id"], ca, t["symbol"], t["image"], side, tokens, price,
                     sol_amount, sp, pnl, pnl_pct, trade_ts, mcap, entry_mc, entry_price, fee_usd, fee_sol))
        # Pin the shared market tracker to the exact pool used for this simulated
        # fill, in the same transaction as the balance/position/trade ledger.
        # The tracker enriches this seed with DEX Screener metrics on its next cycle.
        provider_age_ms = _number(t.get("provider_price_age_ms"))
        snapshot_status = "live" if provider_age_ms is not None and provider_age_ms <= 30000 else (
            "delayed" if provider_age_ms is not None and provider_age_ms <= 60000 else "stale")
        seed_volume = _number(((t.get("vol") or {}).get("h24")))
        _upsert_market_snapshot(con, {
            "mint": ca, "pool_address": pair_hint, "price_usd": price,
            "market_cap": None, "market_cap_type": "FDV (est.)" if t.get("fdv") else "Unavailable",
            "market_cap_source": None, "fdv": _number(t.get("fdv")),
            "liquidity_usd": _number(t.get("liq")), "liquidity_source": "DexPaprika" if t.get("liq") else None,
            "volume_24h": seed_volume, "volume_source": "DexPaprika" if seed_volume is not None else None,
            "source": "dexpaprika", "source_updated_at": price_ts,
            "fetched_at": quote_ts, "status": snapshot_status,
        })
        refresh_achievements(con, user["id"])
        new_achievements = take_achievement_notices(con, user["id"])
        bal = con.execute("SELECT sol FROM users WHERE id=?", (user["id"],)).fetchone()["sol"]
        left = con.execute("SELECT tokens,cost_sol,cost_usd,sl_pct,tp_pct FROM positions WHERE user_id=? AND ca=?",
                           (user["id"], ca)).fetchone()
        con.execute("COMMIT")
        invalidate_public_cache()
        return jsonify(ok=True, side=side, symbol=t["symbol"], tokens=tokens, price=price,
                       sol=sol_amount, usd=usd, gross_sol=(gross_sol if side == "sell" else None),
                       pnl_sol=pnl, pnl_pct=pnl_pct, mcap=mcap, balance_sol=bal,
                       holding=left["tokens"] if left else 0,
                       cost_sol=left["cost_sol"] if left else 0,
                       cost_usd=left["cost_usd"] if left else 0,
                       sl_pct=left["sl_pct"] if left else None, tp_pct=left["tp_pct"] if left else None,
                       liq=t.get("liq"), fdv=t.get("fdv"), pair=t.get("pair"), quote_ts=quote_ts,
                       price_ts=t.get("price_ts"), provider_price_age_ms=t.get("provider_price_age_ms"),
                       source_updated_at=t.get("source_updated_at"),
                       quote_source="DexPaprika", quote_executable=True,
                       fee_usd=fee_usd, fee_sol=fee_sol, net_sol=net_sol,
                       entry_mcap=entry_mc, sol_price=sp, trade_ts=trade_ts,
                       new_achievements=new_achievements)
    except TradeError as e:
        try: con.execute("ROLLBACK")
        except Exception: pass
        return jsonify(error=e.msg), e.code
    except Exception:
        try: con.execute("ROLLBACK")
        except Exception: pass
        app.logger.exception("Trade execution failed")
        return jsonify(error="Trade could not be completed. Check the server log and try again."), 500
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
                      COALESCE(u.streak_days,0) AS streak_days,COALESCE(u.active_seconds,0) AS active_seconds
               FROM users u LEFT JOIN achievement_unlocks a ON a.user_id=u.id
               LEFT JOIN community_tasks c ON c.user_id=u.id
               GROUP BY u.id,u.username,u.display_name,(u.avatar IS NOT NULL),u.last_seen,u.streak_days,u.active_seconds,u.created_at
               ORDER BY achievements DESC, streak_days DESC, active_seconds DESC, u.created_at ASC LIMIT ?""", (BOARD_SIZE,)).fetchall()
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
    _cache["leaderboard:api"] = (time.time(), payload)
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
    u = con.execute("SELECT created_at,active_seconds,streak_days FROM users WHERE id=?", (uid,)).fetchone()
    if not u: return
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
    if u["streak_days"] >= 3: candidates.append("streak_3")
    if u["streak_days"] >= 7: candidates.append("streak_7")
    if u["streak_days"] >= 14: candidates.append("streak_14")
    if u["streak_days"] >= 30: candidates.append("streak_30")
    if u["streak_days"] >= 100: candidates.append("streak_100")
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
        streak_row = con.execute("SELECT streak_days,active_seconds FROM users WHERE id=?", (u["id"],)).fetchone()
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
                   community_badges=task_data, streak_days=streak_row["streak_days"],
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
    if not math.isfinite(quote) or quote <= 0 or cache_age("sol") > 5:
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
        if cache_age("sol") > 5:
            con.execute("ROLLBACK")
            return jsonify(error="The SOL/USD quote expired before the tip could be recorded. Please try again."), 503
        balance = float(sender["sol"] or 0)
        total_debit = amount + fee_sol
        if total_debit > balance + 1e-9:
            con.execute("ROLLBACK")
            return jsonify(error="Not enough demo SOL for this tip plus the $0.10 simulated fee", balance_sol=balance), 400
        now = int(time.time())
        con.execute("UPDATE users SET sol=sol-? WHERE id=?", (total_debit, sender_id))
        con.execute("UPDATE users SET sol=sol+? WHERE id=?", (amount, recipient["id"]))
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
    payload = {"price": t["price"], "mcap": t.get("mcap"), "fdv": t.get("fdv"),
               "liq": t["liq"], "pair": t["pair"], "ts": t.get("quote_ts") or _cache["tok:" + ca][0],
               "source": "DexPaprika", "quote_source": "DexPaprika",
               "market_cap_source": t.get("mcap_source") or "Not provided by DexPaprika",
               "liquidity_source": t.get("liq_source") or "Unavailable"}
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


# ---------- Pro chart data ----------
GT_TF = {"1": ("minute", 1), "5": ("minute", 5), "15": ("minute", 15),
         "60": ("hour", 1), "240": ("hour", 4), "D": ("day", 1)}


def fetch_candles(pair, tf):
    """Fetch and validate historical candles for one exact pool.

    GeckoTerminal is the currently integrated historical source. Malformed
    rows, impossible OHLC ranges and duplicate timestamps are rejected rather
    than passed into Lightweight Charts.
    """
    unit, agg = GT_TF[tf]
    response = http_session().get(
        f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pair}/ohlcv/{unit}",
        params={"aggregate": agg, "limit": 300, "currency": "usd"},
        headers={"Accept": "application/json;version=20230203", "User-Agent": "sol-demo/1.0"}, timeout=(2.5, 7))
    response.raise_for_status()
    payload = response.json()
    rows = (((payload or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list")
    if not isinstance(rows, list):
        raise ValueError("GeckoTerminal returned an invalid OHLCV payload")
    by_time = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        try:
            ts = int(row[0])
            o, h, low, c = (float(row[i]) for i in range(1, 5))
        except (TypeError, ValueError, OverflowError):
            continue
        values = (o, h, low, c)
        if ts <= 0 or not all(math.isfinite(v) and v > 0 for v in values):
            continue
        if h < max(o, low, c) or low > min(o, h, c):
            continue
        by_time[ts] = {"t": ts, "o": o, "h": h, "l": low, "c": c}
    return [by_time[ts] for ts in sorted(by_time)]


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
        source = "GeckoTerminal"
    except Exception:
        bars = []          # new / unindexed coin: the page builds clearly-labelled estimates instead
        source = "unavailable"
    response = jsonify(bars=bars, source=source, pool_address=t["pair"],
                       candle_type="historical", status="available" if bars else "unavailable")
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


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
        u = con.execute("SELECT username,sol,auto_claim,display_name,avatar FROM users WHERE id=?", (uid,)).fetchone()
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
            "unclaimed_sol": unc, "celebrate": cele, "new_achievements": new_achievements}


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
        u = con.execute("SELECT username, created_at, sol, start_sol, auto_claim, last_reset FROM users WHERE id=?",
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
                       min_usd=RESET_MIN_USD, max_usd=RESET_MAX_USD, default_sol=START_SOL)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.post("/api/settings")
def api_settings_set():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    d = request.get_json(silent=True) or {}
    if "auto_claim" not in d:
        return jsonify(error="Missing reward preference"), 400
    raw = d["auto_claim"]
    if isinstance(raw, bool):
        enabled = raw
    elif raw in (0, 1):
        enabled = bool(raw)
    elif isinstance(raw, str) and raw.strip().lower() in ("true", "false", "on", "off", "1", "0"):
        enabled = raw.strip().lower() in ("true", "on", "1")
    else:
        return jsonify(error="Invalid reward preference"), 400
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
    response = jsonify(ok=True, auto_claim=enabled, balance_sol=balance, claimed_sol=claimed_sol,
                       claimed_rewards=claimed_rewards, unclaimed_sol=unc["s"], unclaimed_n=unc["n"])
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
        con.execute("DELETE FROM rewards WHERE user_id=?", (uid,))
        con.execute("UPDATE users SET sol=?, start_sol=?, last_reset=? WHERE id=?",
                    (START_SOL, START_SOL, now, uid))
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
    _cache["stats:api"] = (time.time(), payload)
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


def start_render_cache_warmer():
    """Warm public caches and settle daily rewards outside the request path."""
    def warm_loop():
        last_reward_settle = 0
        while True:
            try:
                if time.time() - last_reward_settle >= 60:
                    settle_rewards()
                    last_reward_settle = time.time()
                cached_background("sol", 3, lambda: get_token(WSOL))
                cached_background("trending", 45, build_trending, default=[], empty_ttl=5)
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


# Allow deterministic test/import workflows to disable daemon workers. Production
# keeps the existing cache warmer and the shared open-position tracker enabled.
if os.environ.get("SOL_DEMO_DISABLE_BACKGROUND", "").strip().lower() not in ("1", "true", "yes"):
    start_render_cache_warmer()
    start_market_position_tracker()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)
