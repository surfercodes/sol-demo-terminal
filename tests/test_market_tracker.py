"""Focused regression tests for the persistent shared position-market tracker.

Install requirements.txt and pytest before running: pytest -q.
The tests replace all external HTTP calls with deterministic fixtures.
"""
import importlib
import os
import sys
import time
from datetime import datetime, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT)
os.environ["SOL_DEMO_DISABLE_BACKGROUND"] = "1"
pytest.importorskip("flask")
appmod = importlib.import_module("app")

MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
POOL = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
OTHER_POOL = "So11111111111111111111111111111111111111112"


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = str(tmp_path / "market-test.sqlite3")
    monkeypatch.setattr(appmod, "DB_PATH", path)
    appmod.init_db()
    con = appmod.db()
    try:
        con.execute("INSERT INTO users(username,pw_hash,sol,created_at) VALUES(?,?,?,?)",
                    ("tracker-test", "not-a-real-password-hash", 1.0, int(time.time())))
        uid = con.execute("SELECT id FROM users WHERE username=?", ("tracker-test",)).fetchone()["id"]
        con.execute("""INSERT INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (uid, MINT, "USDC", "Test Token", None, 1000.0, 0.1, 15.0))
    finally:
        con.close()
    yield path


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP %s" % self.status_code)

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload):
        self.payload = payload

    def get(self, *args, **kwargs):
        return FakeResponse(self.payload)


def test_tracker_refreshes_unique_mints_and_persists(database, monkeypatch):
    calls = []
    source_time = datetime.now(timezone.utc).isoformat()

    def fake_fetch(mint, existing=None):
        calls.append((mint, existing))
        return ({
            "mint": mint, "pool_address": POOL, "price_usd": 0.0125,
            "market_cap": 1250000.0, "market_cap_type": "MC",
            "market_cap_source": "DexScreener", "fdv": 1500000.0,
            "liquidity_usd": 90000.0, "liquidity_source": "DexScreener",
            "volume_24h": 30000.0, "volume_source": "DexScreener",
            "source": "dexpaprika", "source_updated_at": time.time(),
            "fetched_at": time.time(), "status": "live",
        }, {"ca": mint, "pair": POOL, "price": 0.0125, "price_ts": time.time()})

    con = appmod.db()
    try:
        con.execute("INSERT INTO users(username,pw_hash,sol,created_at) VALUES(?,?,?,?)",
                    ("tracker-test-2", "not-a-real-password-hash", 1.0, int(time.time())))
        uid2 = con.execute("SELECT id FROM users WHERE username=?", ("tracker-test-2",)).fetchone()["id"]
        con.execute("""INSERT INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (uid2, MINT, "USDC", "Test Token", None, 500.0, 0.05, 7.5))
    finally:
        con.close()
    monkeypatch.setattr(appmod, "_fetch_position_observation", fake_fetch)
    assert appmod.track_open_positions_once() == 1
    assert len(calls) == 1
    saved = appmod.market_snapshot(MINT)
    assert saved["pool_address"] == POOL
    assert saved["price_usd"] == pytest.approx(0.0125)
    assert saved["market_cap"] == pytest.approx(1250000.0)
    assert appmod.market_snapshot_view(saved)["status"] == "live"


def test_newer_provider_timestamp_cannot_be_overwritten(database):
    now = time.time()
    base = {
        "mint": MINT, "pool_address": POOL, "market_cap_type": "Unavailable",
        "source": "dexpaprika", "fetched_at": now, "status": "live",
    }
    appmod._persist_market_snapshot({**base, "price_usd": 0.02, "source_updated_at": now})
    appmod._persist_market_snapshot({**base, "price_usd": 0.01, "source_updated_at": now - 10})
    saved = appmod.market_snapshot(MINT)
    assert saved["price_usd"] == pytest.approx(0.02)


def test_dexscreener_metrics_require_exact_pool_identity(monkeypatch):
    pair = {
        "chainId": "solana", "pairAddress": OTHER_POOL,
        "baseToken": {"address": MINT}, "marketCap": 999999,
    }
    monkeypatch.setattr(appmod, "dex_get", lambda path: [pair])
    appmod._cache.pop("dexscreener:exact-pool:" + POOL, None)
    assert appmod._dexscreener_exact_pool_metrics(MINT, POOL) is None


def test_position_observation_uses_pool_matched_metrics(monkeypatch):
    source_time = datetime.now(timezone.utc).isoformat()
    detail = {
        "id": POOL, "chain": "solana", "base_token_id": MINT,
        "quote_token_id": appmod.WSOL, "last_price_usd": "0.01",
        "last_price": "0.0001", "price_time": source_time,
        "liquidity_usd": 80000,
        "tokens": [{"id": MINT, "symbol": "TEST", "name": "Test", "fdv": 1400000}],
        "24h": {"volume_usd": 25000},
    }
    metrics = {
        "chainId": "solana", "pairAddress": POOL,
        "baseToken": {"address": MINT}, "quoteToken": {"address": appmod.WSOL},
        "marketCap": 1200000, "fdv": 1400000,
        "liquidity": {"usd": 85000}, "volume": {"h24": 23000},
    }
    monkeypatch.setattr(appmod, "paprika_get", lambda path, params=None: detail)
    monkeypatch.setattr(appmod, "_dexscreener_exact_pool_metrics", lambda mint, pair: metrics)
    observation, mark = appmod._fetch_position_observation(MINT, {"pool_address": POOL})
    assert observation["pool_address"] == POOL
    assert observation["price_usd"] == pytest.approx(0.01)
    assert observation["market_cap"] == pytest.approx(1200000)
    assert observation["liquidity_usd"] == pytest.approx(85000)
    assert observation["volume_24h"] == pytest.approx(23000)
    assert mark["pair"] == POOL


def test_absent_dexscreener_volume_is_not_fabricated_as_zero(monkeypatch):
    source_time = datetime.now(timezone.utc).isoformat()
    detail = {
        "id": POOL, "chain": "solana", "base_token_id": MINT,
        "quote_token_id": appmod.WSOL, "last_price_usd": "0.01",
        "last_price": "0.0001", "price_time": source_time,
        "liquidity_usd": 80000, "tokens": [{"id": MINT, "symbol": "TEST", "name": "Test"}],
        "24h": {},
    }
    metrics = {
        "chainId": "solana", "pairAddress": POOL,
        "baseToken": {"address": MINT}, "quoteToken": {"address": appmod.WSOL},
        "fdv": 1400000, "liquidity": {"usd": 85000},
    }
    monkeypatch.setattr(appmod, "paprika_get", lambda path, params=None: detail)
    monkeypatch.setattr(appmod, "_dexscreener_exact_pool_metrics", lambda mint, pair: metrics)
    observation, _ = appmod._fetch_position_observation(MINT, {"pool_address": POOL})
    assert observation["volume_24h"] is None
    assert observation["volume_source"] is None
    assert observation["market_cap"] is None
    assert observation["market_cap_type"] == "FDV (est.)"


def test_position_observation_rejects_pool_that_does_not_contain_mint(monkeypatch):
    wrong_pool = {
        "id": POOL, "chain": "solana", "base_token_id": OTHER_POOL,
        "quote_token_id": appmod.WSOL, "last_price_usd": "0.01",
        "last_price": "0.0001", "price_time": datetime.now(timezone.utc).isoformat(),
        "tokens": [{"id": OTHER_POOL, "symbol": "OTHER", "name": "Other"}],
    }
    monkeypatch.setattr(appmod, "paprika_get", lambda path, params=None: wrong_pool)
    with pytest.raises(RuntimeError, match="no longer contains"):
        appmod._fetch_position_observation(MINT, {"pool_address": POOL})


def test_market_snapshot_view_marks_expired_source_stale():
    old = time.time() - 120
    view = appmod.market_snapshot_view({
        "mint": MINT, "pool_address": POOL, "price_usd": 0.01,
        "market_cap_type": "Unavailable", "source": "dexpaprika",
        "source_updated_at": old, "fetched_at": old,
    })
    assert view["status"] == "stale"
    assert view["source_age_seconds"] >= 120


def test_candles_are_validated_deduplicated_and_sorted(monkeypatch):
    payload = {"data": {"attributes": {"ohlcv_list": [
        [120, 2, 3, 1, 2.5, 10],
        [60, 1, 2, 0.5, 1.5, 8],
        [120, 2.5, 3.5, 2, 3, 12],  # later duplicate wins
        [180, 1, 0.5, 0.8, 0.9, 1],  # impossible high/low range
        ["bad", 1, 2, 0.5, 1],
    ]}}}
    monkeypatch.setattr(appmod, "http_session", lambda: FakeSession(payload))
    rows = appmod.fetch_candles(POOL, "1")
    assert [row["t"] for row in rows] == [60, 120]
    assert rows[-1]["o"] == pytest.approx(2.5)
    assert rows[-1]["c"] == pytest.approx(3.0)


def test_portfolio_keeps_last_usd_mark_but_excludes_stale_sol_total(database, monkeypatch):
    now = time.time()
    appmod._cache["sol"] = (now, {"price": 50.0, "price_ts": now})
    appmod._persist_market_snapshot({
        "mint": MINT, "pool_address": POOL, "price_usd": 0.01,
        "market_cap": 1000000.0, "market_cap_type": "MC",
        "market_cap_source": "DexScreener", "fdv": 1200000.0,
        "liquidity_usd": 50000.0, "liquidity_source": "DexScreener",
        "volume_24h": 10000.0, "volume_source": "DexScreener",
        "source": "dexpaprika", "source_updated_at": now,
        "fetched_at": now, "status": "live",
    })
    con = appmod.db()
    try:
        uid = con.execute("SELECT id FROM users WHERE username=?", ("tracker-test",)).fetchone()["id"]
        current = appmod.public_profile_snapshot(con, uid)
        assert current["positions"][0]["value_usd"] == pytest.approx(10.0)
        assert current["positions"][0]["pnl_usd"] == pytest.approx(-5.0)
        assert current["positions"][0]["valuation_status"] == "live"
        assert current["total_sol"] == pytest.approx(1.2)

        appmod._cache["sol"] = (now - 20, {"price": 50.0, "price_ts": now - 20})
        stale = appmod.public_profile_snapshot(con, uid)
        assert stale["positions"][0]["value_usd"] == pytest.approx(10.0)
        assert stale["positions"][0]["valuation_status"] == "stale"
        assert stale["total_sol"] == pytest.approx(1.0)
        assert stale["unpriced_positions"] == 1
    finally:
        con.close()
        appmod._cache.pop("sol", None)
