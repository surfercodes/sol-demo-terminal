"""Integration tests for trade, tip, rate-limit and header hardening.

Runs against a throwaway SQLite database; no network access is needed.
"""
import os
import tempfile
import time
import unittest
from decimal import Decimal

_tmp = tempfile.mkdtemp(prefix="soltest-")
os.environ.pop("DATABASE_URL", None)
os.environ.pop("RENDER", None)
os.environ["APP_ENV"] = "development"
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ["RATE_LIMITS_ENABLED"] = "0"
os.environ["TRUSTED_PROXY_HOPS"] = "0"
os.environ["SOL_DEMO_DB"] = os.path.join(_tmp, "test.db")

import app as sol  # noqa: E402


def _signup(client, name, password="secret123"):
    return client.post("/api/signup", json={"username": name, "password": password})


def _balance(name):
    con = sol.db()
    try:
        row = con.execute("SELECT sol,sol_exact FROM users WHERE username=?", (name,)).fetchone()
        return sol.decimal_from_row(row, "sol_exact", "sol")
    finally:
        con.close()


def _fresh_sol_ref(price=100.0):
    sol._cache_set("sol_ref", {"price": price, "price_ts": time.time(), "quote_ts": time.time(), "pair": "x"})
    sol.fresh_sol_usd_price = lambda: price


class HeaderAndOriginTests(unittest.TestCase):
    def setUp(self):
        self.client = sol.app.test_client()

    def test_security_headers_present(self):
        response = self.client.get("/health")
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertTrue(response.headers.get("Content-Security-Policy-Report-Only")
                        or response.headers.get("Content-Security-Policy"))

    def test_cross_site_post_is_blocked(self):
        response = self.client.post("/api/login", json={"username": "a", "password": "b"},
                                    headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)

    def test_same_origin_post_is_allowed(self):
        response = self.client.post("/api/login", json={"username": "nobody", "password": "wrongpw"},
                                    headers={"Origin": "http://localhost"})
        self.assertEqual(response.status_code, 401)


class RateLimitTests(unittest.TestCase):
    def setUp(self):
        sol.RATE_LIMITS_ENABLED = True
        sol._rate_buckets.clear()
        self.client = sol.app.test_client()

    def tearDown(self):
        sol.RATE_LIMITS_ENABLED = False
        sol._rate_buckets.clear()

    def test_limiter_blocks_after_limit_then_reports_wait(self):
        for _ in range(3):
            self.assertEqual(sol.rate_limited("unit", "k", 3, 60), 0)
        self.assertGreater(sol.rate_limited("unit", "k", 3, 60), 0)
        self.assertEqual(sol.rate_limited("unit", "other", 3, 60), 0)

    def test_login_is_throttled_per_user(self):
        codes = [self.client.post("/api/login", json={"username": "ghost", "password": "badpass"}).status_code
                 for _ in range(10)]
        self.assertEqual(codes[:8], [401] * 8)
        self.assertEqual(codes[8], 429)

    def test_signup_is_throttled_per_ip(self):
        codes = [_signup(self.client, "rl_user%d" % i).status_code for i in range(7)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(codes[5], 429)


class TipTests(unittest.TestCase):
    def setUp(self):
        _fresh_sol_ref(100.0)
        self.a = sol.app.test_client()
        self.b = sol.app.test_client()
        self.na, self.nb = "tipa%d" % (time.time_ns() % 10**8), "tipb%d" % (time.time_ns() % 10**8)
        self.assertEqual(_signup(self.a, self.na).status_code, 200)
        self.assertEqual(_signup(self.b, self.nb).status_code, 200)

    def _tip(self, amount, rid, **extra):
        body = {"recipient": self.nb, "amount": amount, "request_id": rid}
        body.update(extra)
        return self.a.post("/api/tip", json=body)

    def test_tip_moves_exact_decimal_amounts_and_charges_fee(self):
        start_a, start_b = _balance(self.na), _balance(self.nb)
        response = self._tip("0.1", "tip-request-0000001")
        self.assertEqual(response.status_code, 200, response.get_json())
        fee = Decimal("0.10") / Decimal("100.0")
        self.assertEqual(_balance(self.nb), start_b + Decimal("0.1"))
        self.assertEqual(_balance(self.na), start_a - Decimal("0.1") - fee)

    def test_tip_replay_is_idempotent(self):
        first = self._tip("0.05", "tip-request-0000002")
        before = _balance(self.na)
        second = self._tip("0.05", "tip-request-0000002")
        self.assertEqual(first.status_code, 200)
        self.assertTrue(second.get_json().get("already_processed"))
        self.assertEqual(_balance(self.na), before)

    def test_tip_rejects_overspend_and_bad_amounts(self):
        before = _balance(self.na)
        self.assertEqual(self._tip("5", "tip-request-0000003").status_code, 400)
        self.assertEqual(self._tip("-1", "tip-request-0000004").status_code, 400)
        self.assertEqual(self._tip("abc", "tip-request-0000005").status_code, 400)
        self.assertEqual(self._tip("0.0001", "tip-request-0000006").status_code, 400)
        self.assertEqual(_balance(self.na), before)

    def test_tip_without_a_current_sol_quote_is_unavailable(self):
        sol.fresh_sol_usd_price = lambda: (_ for _ in ()).throw(RuntimeError("no quote"))
        response = self._tip("0.05", "tip-request-0000007")
        self.assertEqual(response.status_code, 503)


class SolCacheKeyTests(unittest.TestCase):
    def test_display_cache_does_not_clobber_accounting_reference(self):
        sol._cache_set("sol_ref", {"price": 150.0, "price_ts": time.time(), "quote_ts": time.time()})
        sol._cache_set("sol", {"price": 149.0})  # what api_sol / get_token(WSOL) stores
        self.assertEqual(sol._cache["sol_ref"][1]["price"], 150.0)
        self.assertLess(sol.cache_age("sol_ref"), 2)


class QuoteReservationTests(unittest.TestCase):
    CA = "So11111111111111111111111111111111111111112"
    PAIR = "HjxaEDvdje644vhUmE3VpjpteWLBmWgSsgvYhf6LVw2L"

    def setUp(self):
        self.client = sol.app.test_client()
        self.name = "quser%d" % (time.time_ns() % 10**8)
        response = _signup(self.client, self.name)
        self.assertEqual(response.status_code, 200)
        con = sol.db()
        try:
            self.uid = con.execute("SELECT id FROM users WHERE username=?", (self.name,)).fetchone()["id"]
        finally:
            con.close()

    def _quote(self, principal):
        qid = "q%d" % time.time_ns()
        with sol._demo_quotes_lock:
            sol._demo_quotes[qid] = {
                "uid": self.uid, "ca": self.CA, "pair": self.PAIR, "side": "buy",
                "created_at": time.time(), "sol_usd": "100", "fee_usd": "0.10", "fee_sol": "0.001",
                "fill_price_usd": "0.5", "market_cap": None, "principal_sol": principal,
                "tokens": "10", "symbol": "TST", "name": "Test", "image": None, "liquidity": "50000",
            }
        return qid

    def _order(self, qid, key):
        return self.client.post("/api/trade", json={
            "quote_id": qid, "idempotency_key": key, "ca": self.CA, "pair": self.PAIR, "side": "buy"})

    def test_failed_order_does_not_burn_the_quote(self):
        qid = self._quote("5")  # more than the 1 SOL balance
        self.assertEqual(self._order(qid, "idem-key-fail-0001").status_code, 400)
        held = sol._demo_quotes.get(qid)
        self.assertIsNotNone(held)
        self.assertFalse(held.get("inflight"))
        self.assertFalse(held.get("used"))

    def test_successful_order_consumes_the_quote(self):
        qid = self._quote("0.2")
        self.assertEqual(self._order(qid, "idem-key-ok-00001").status_code, 200)
        self.assertNotIn(qid, sol._demo_quotes)
        again = self._order(qid, "idem-key-ok-00002")
        self.assertEqual(again.status_code, 409)

    def test_inflight_quote_cannot_be_reused(self):
        qid = self._quote("0.2")
        sol._demo_quotes[qid]["inflight"] = True
        self.assertEqual(self._order(qid, "idem-key-busy-0001").status_code, 409)


if __name__ == "__main__":
    unittest.main()


class StreakTests(unittest.TestCase):
    def test_missed_day_resets_streak(self):
        now = time.time()
        self.assertEqual(sol.effective_streak(4, sol.day_str(now), now), 4)
        self.assertEqual(sol.effective_streak(4, sol.day_str(now - 86400), now), 4)
        self.assertEqual(sol.effective_streak(4, sol.day_str(now - 2 * 86400), now), 0)
        self.assertEqual(sol.effective_streak(4, None, now), 0)

    def test_heartbeat_restarts_at_one_after_gap(self):
        client = sol.app.test_client()
        name = "streak%d" % (time.time_ns() % 10**8)
        _signup(client, name)
        real, base = sol.time.time, time.time()
        try:
            def beat(day):
                sol.time.time = lambda: base + day * 86400
                client.post("/api/activity/heartbeat", json={})
                con = sol.db()
                try:
                    return con.execute("SELECT streak_days FROM users WHERE username=?", (name,)).fetchone()["streak_days"]
                finally:
                    con.close()
            self.assertEqual([beat(0), beat(1), beat(2)], [1, 2, 3])
            self.assertEqual(beat(5), 1)
        finally:
            sol.time.time = real
