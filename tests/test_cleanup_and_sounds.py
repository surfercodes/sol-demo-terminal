"""Token Cleanup + sound-preference tests (SQLite, no network).

Provider data is faked by patching the pool lookup and the SOL/USD reference, so
every rule is exercised against the real endpoints and the real database layer.
"""
import json
import os
import tempfile
import threading
import unittest
import uuid
from decimal import Decimal
from unittest import mock

_tmp = tempfile.mkdtemp(prefix="solcleanup-")
os.environ.pop("DATABASE_URL", None)
os.environ.pop("RENDER", None)
os.environ["APP_ENV"] = "development"
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ.setdefault("SOL_DEMO_DB", os.path.join(_tmp, "cleanup.db"))

import app as sol  # noqa: E402

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def mint(n):
    """Deterministic, valid-looking Solana mint (44 base58 chars)."""
    seed = "".join(B58[int(ch)] for ch in "%06d" % n)   # base58 has no digit 0
    return (seed + B58 * 2)[:44]


def pool(liquidity):
    return {"id": "P" + B58[:40], "chain": "solana", "liquidity_usd": liquidity}


class Base(unittest.TestCase):
    SOL_USD = 100.0

    def setUp(self):
        self.pools = {}
        self.price = self.SOL_USD
        self._patches = [
            mock.patch.object(sol, "_paprika_pools_for_token", side_effect=self._fake_pools),
            mock.patch.object(sol, "fresh_sol_usd_price", side_effect=self._fake_price),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = sol.app.test_client()
        self.name = "u" + uuid.uuid4().hex[:10]
        r = self.client.post("/api/signup", json={"username": self.name, "password": "secret123"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        con = sol.db()
        try:
            self.uid = con.execute("SELECT id FROM users WHERE username=?", (self.name,)).fetchone()["id"]
        finally:
            con.close()

    def _fake_pools(self, ca, force=False):
        value = self.pools.get(ca, "missing")
        if isinstance(value, Exception):
            raise value
        if value == "missing":
            return []
        return value

    def _fake_price(self):
        if self.price is None:
            raise RuntimeError("SOL/USD reference is stale")
        return self.price

    # --- helpers -------------------------------------------------------
    def give(self, n, symbol=None, tokens=1000.0, cost_sol=0.1, uid=None, state="dead"):
        ca = mint(n)
        if state == "dead":
            self.pools[ca] = []                       # provider answered: no pool
        elif state == "drained":
            self.pools[ca] = [pool(12.5)]
        elif state == "healthy":
            self.pools[ca] = [pool(250000.0)]
        elif state == "unverified":
            self.pools[ca] = RuntimeError("provider down")
        con = sol.db()
        try:
            con.execute("INSERT OR REPLACE INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd,"
                        "tokens_exact,cost_sol_exact,cost_usd_exact) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (uid or self.uid, ca, symbol or "T%d" % n, "Token %d" % n, None, tokens, cost_sol,
                         cost_sol * 100, str(tokens), str(cost_sol), str(cost_sol * 100)))
        finally:
            con.close()
        return ca

    def set_balance(self, value):
        con = sol.db()
        try:
            sol.update_user_balance(con, self.uid, Decimal(str(value)))
        finally:
            con.close()

    def balance(self):
        con = sol.db()
        try:
            row = con.execute("SELECT sol,sol_exact FROM users WHERE id=?", (self.uid,)).fetchone()
            return sol.decimal_from_row(row, "sol_exact", "sol")
        finally:
            con.close()

    def holdings(self, uid=None):
        con = sol.db()
        try:
            return {r["ca"] for r in con.execute("SELECT ca FROM positions WHERE user_id=?", (uid or self.uid,))}
        finally:
            con.close()

    def count(self, table, uid=None):
        con = sol.db()
        try:
            return con.execute("SELECT COUNT(*) AS n FROM %s WHERE user_id=?" % table, (uid or self.uid,)).fetchone()["n"]
        finally:
            con.close()

    def clean(self, cas, key=None, client=None, **extra):
        body = {"cas": cas, "idempotency_key": key or ("k" + uuid.uuid4().hex)}
        body.update(extra)
        return (client or self.client).post("/api/cleanup", json=body)


class EligibilityTests(Base):
    def test_only_verified_dead_tokens_are_listed(self):
        dead = self.give(1, "DEAD", state="dead")
        drained = self.give(2, "DRAIN", state="drained")
        self.give(3, "LIVE", state="healthy")
        self.give(4, "FLAKY", state="unverified")
        r = self.client.get("/api/cleanup/eligible")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual({e["ca"] for e in d["eligible"]}, {dead, drained})
        reasons = {e["ca"]: e["reason"] for e in d["eligible"]}
        self.assertEqual(reasons[dead], "no_pool")
        self.assertEqual(reasons[drained], "drained_liquidity")
        self.assertEqual((d["healthy"], d["unverified"], d["checked"]), (1, 1, 4))
        self.assertEqual(d["fee_usd"], 1.0)
        self.assertAlmostEqual(d["fee_sol"], 0.01, places=9)

    def test_zero_liquidity_reading_counts_as_drained_but_missing_reading_does_not(self):
        zero = self.give(5, "ZERO", state="healthy")
        self.pools[zero] = [pool(0)]
        missing = self.give(6, "MISSING", state="healthy")
        self.pools[missing] = [{"id": "P" + B58[:40]}]          # provider omitted liquidity
        d = self.client.get("/api/cleanup/eligible").get_json()
        self.assertEqual({e["ca"] for e in d["eligible"]}, {zero})
        self.assertEqual(d["unverified"], 1)

    def test_deepest_pool_decides(self):
        ca = self.give(7, "TWO", state="healthy")
        self.pools[ca] = [pool(5), pool(90000)]
        self.assertEqual(self.client.get("/api/cleanup/eligible").get_json()["eligible"], [])

    def test_empty_state_and_auth(self):
        self.assertEqual(self.client.get("/api/cleanup/eligible").get_json()["eligible"], [])
        anon = sol.app.test_client()
        self.assertEqual(anon.get("/api/cleanup/eligible").status_code, 401)
        self.assertEqual(self.clean([mint(1)], client=anon).status_code, 401)


class FeeAndExecutionTests(Base):
    def test_single_token_costs_exactly_one_dollar_in_sol(self):
        ca = self.give(10, "ONE")
        self.set_balance(1)
        r = self.clean([ca])
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        d = r.get_json()
        self.assertEqual((d["count"], d["fee_usd"], d["already_processed"]), (1, 1.0, False))
        self.assertAlmostEqual(d["fee_sol"], 0.01, places=9)          # $1 / $100 per SOL, not 1 SOL
        self.assertEqual(self.balance(), Decimal("1") - Decimal("0.010000000"))
        self.assertEqual(self.holdings(), set())

    def test_batches_of_5_20_50_each_cost_one_dollar(self):
        self.set_balance(5)
        n = 100
        for size in (5, 20, 50):
            cas = [self.give(n + i, "B%d_%d" % (size, i)) for i in range(size)]
            n += 100
            before = self.balance()
            r = self.clean(cas)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertEqual(r.get_json()["count"], size)
            self.assertEqual(before - self.balance(), Decimal("0.010000000"), "size %d" % size)
        self.assertEqual(self.count("cleanup_batches"), 3)
        self.assertEqual(self.count("cleanup_items"), 75)

    def test_separate_cleanups_each_pay_their_own_dollar(self):
        a, b = self.give(20, "A"), self.give(21, "B")
        self.set_balance(1)
        self.assertEqual(self.clean([a]).status_code, 200)
        self.assertEqual(self.clean([b]).status_code, 200)
        self.assertEqual(self.balance(), Decimal("1") - Decimal("0.02"))

    def test_more_than_fifty_is_rejected_before_any_charge(self):
        cas = [self.give(300 + i) for i in range(51)]
        self.set_balance(1)
        r = self.clean(cas)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.balance(), Decimal("1"))
        self.assertEqual(len(self.holdings()), 51)

    def test_fee_uses_server_quote_and_ignores_browser_values(self):
        self.price = 200.0
        ca = self.give(30)
        self.set_balance(1)
        r = self.clean([ca], sol_usd=1, fee_sol=99, fee_usd=0, price=0.0001)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.balance(), Decimal("1") - Decimal("0.005000000"))
        self.assertEqual(r.get_json()["sol_usd"], 200.0)

    def test_fee_rounds_up_to_a_lamport(self):
        self.price = 150.0          # 1/150 = 0.00666...
        ca = self.give(31)
        self.set_balance(1)
        d = self.clean([ca]).get_json()
        self.assertEqual(Decimal(str(d["fee_sol"])), Decimal("0.006666667"))

    def test_ledger_history_and_stats_are_accurate(self):
        a, b = self.give(40, "AAA", cost_sol=0.2), self.give(41, "BBB", cost_sol=0.3)
        keep = self.give(42, "KEEP", state="healthy")
        self.set_balance(2)
        d = self.clean([a, b]).get_json()
        self.assertEqual(self.holdings(), {keep})
        con = sol.db()
        try:
            t = con.execute("SELECT * FROM trades WHERE user_id=? AND side='cleanup'", (self.uid,)).fetchall()
        finally:
            con.close()
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["ca"], t[0]["fee_usd"], t[0]["note"]), ("cleanup:%d" % d["batch_id"], 1.0, "AAA, BBB"))
        self.assertAlmostEqual(t[0]["fee_sol"], 0.01, places=9)
        h = self.client.get("/api/cleanup/history").get_json()["batches"]
        self.assertEqual(len(h), 1)
        self.assertEqual({c["symbol"] for c in h[0]["cleaned"]}, {"AAA", "BBB"})
        self.assertEqual((h[0]["count"], h[0]["fee_usd"]), (2, 1.0))
        pf = self.client.get("/api/portfolio").get_json()
        self.assertEqual([p["ca"] for p in pf["positions"]], [keep])
        self.assertTrue(any(x["side"] == "cleanup" for x in pf["trades"]))
        # a cleanup must not appear as a buy/sell in the public activity feed or leaderboard counts
        act = self.client.get("/api/activity").get_json()
        self.assertFalse(any(x["side"] == "cleanup" for x in act))

    def test_other_users_holdings_of_the_same_token_survive(self):
        ca = self.give(50, "SHARED")
        other = sol.app.test_client()
        other_name = "o" + uuid.uuid4().hex[:10]
        other.post("/api/signup", json={"username": other_name, "password": "secret123"})
        con = sol.db()
        try:
            other_id = con.execute("SELECT id FROM users WHERE username=?", (other_name,)).fetchone()["id"]
        finally:
            con.close()
        self.give(50, "SHARED", uid=other_id)
        self.set_balance(1)
        self.assertEqual(self.clean([ca]).status_code, 200)
        self.assertEqual(self.holdings(), set())
        self.assertEqual(self.holdings(other_id), {ca})

    def test_cannot_clean_a_token_you_do_not_hold(self):
        ca = mint(60)
        self.pools[ca] = []
        self.set_balance(1)
        r = self.clean([ca])
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "not_owned"))
        self.assertEqual(self.balance(), Decimal("1"))
        self.assertEqual(self.count("cleanup_batches"), 0)

    def test_account_reset_clears_cleanup_history(self):
        ca = self.give(70)
        self.set_balance(1)
        self.clean([ca])
        self.assertEqual(self.client.post("/api/account/reset", json={}).status_code, 200)
        self.assertEqual((self.count("cleanup_batches"), self.count("cleanup_items")), (0, 0))


class RejectionTests(Base):
    def test_healthy_token_is_not_eligible_and_nothing_is_charged(self):
        live = self.give(80, "LIVE", state="healthy")
        self.set_balance(1)
        r = self.clean([live])
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "not_eligible"))
        self.assertEqual(self.balance(), Decimal("1"))
        self.assertEqual(self.holdings(), {live})

    def test_one_ineligible_token_blocks_the_whole_batch(self):
        dead, live = self.give(81, "DEAD"), self.give(82, "LIVE", state="healthy")
        self.set_balance(1)
        r = self.clean([dead, live])
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.holdings(), {dead, live})
        self.assertEqual((self.balance(), self.count("cleanup_batches")), (Decimal("1"), 0))

    def test_unverifiable_token_is_never_cleaned(self):
        flaky = self.give(83, "FLAKY", state="unverified")
        self.set_balance(1)
        r = self.clean([flaky])
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "unverified"))
        self.assertEqual(self.balance(), Decimal("1"))
        self.assertEqual(self.holdings(), {flaky})

    def test_insufficient_balance_charges_and_removes_nothing(self):
        ca = self.give(84)
        self.set_balance("0.005")           # needs 0.01 SOL
        r = self.clean([ca])
        self.assertEqual((r.status_code, r.get_json()["code"]), (402, "insufficient_balance"))
        self.assertEqual(self.balance(), Decimal("0.005"))
        self.assertEqual(self.holdings(), {ca})
        self.assertEqual(self.count("cleanup_batches"), 0)

    def test_exact_balance_is_enough(self):
        ca = self.give(85)
        self.set_balance("0.01")
        self.assertEqual(self.clean([ca]).status_code, 200)
        self.assertEqual(self.balance(), Decimal("0"))

    def test_missing_sol_quote_blocks_cleanup_without_charge(self):
        ca = self.give(86)
        self.set_balance(1)
        self.price = None
        r = self.clean([ca])
        self.assertEqual((r.status_code, r.get_json()["code"]), (503, "no_quote"))
        self.assertEqual((self.balance(), self.holdings()), (Decimal("1"), {ca}))

    def test_failure_inside_the_transaction_rolls_everything_back(self):
        a, b = self.give(87), self.give(88)
        self.set_balance(1)
        with mock.patch.object(sol, "adjust_user_balance", side_effect=RuntimeError("disk full")):
            sol.app.config["PROPAGATE_EXCEPTIONS"] = False
            r = self.clean([a, b])
        self.assertEqual(r.status_code, 500)
        self.assertEqual(self.balance(), Decimal("1"))
        self.assertEqual(self.holdings(), {a, b})
        self.assertEqual((self.count("cleanup_batches"), self.count("cleanup_items")), (0, 0))
        con = sol.db()
        try:
            n = con.execute("SELECT COUNT(*) AS n FROM trades WHERE user_id=? AND side='cleanup'", (self.uid,)).fetchone()["n"]
        finally:
            con.close()
        self.assertEqual(n, 0)
        # the same request succeeds afterwards: the failed attempt left no half-state behind
        self.assertEqual(self.clean([a, b]).status_code, 200)

    def test_bad_requests(self):
        self.assertEqual(self.client.post("/api/cleanup", json={"cas": [mint(1)]}).status_code, 400)
        self.assertEqual(self.client.post("/api/cleanup", json={"idempotency_key": "k" * 20, "cas": []}).status_code, 400)
        self.assertEqual(self.client.post("/api/cleanup", json={"idempotency_key": "k" * 20, "cas": ["nope"]}).status_code, 400)
        self.assertEqual(self.client.post("/api/cleanup", json={"idempotency_key": "short", "cas": [mint(1)]}).status_code, 400)


class DuplicateAndConcurrencyTests(Base):
    def test_same_key_twice_charges_once(self):
        ca = self.give(90)
        self.set_balance(1)
        key = "dupkey" + uuid.uuid4().hex
        first, second = self.clean([ca], key=key), self.clean([ca], key=key)
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertFalse(first.get_json()["already_processed"])
        self.assertTrue(second.get_json()["already_processed"])
        self.assertEqual(first.get_json()["batch_id"], second.get_json()["batch_id"])
        self.assertEqual(self.balance(), Decimal("1") - Decimal("0.01"))
        self.assertEqual(self.count("cleanup_batches"), 1)

    def test_parallel_requests_never_double_charge(self):
        cas = [self.give(95 + i) for i in range(3)]
        self.set_balance(1)
        key = "race" + uuid.uuid4().hex
        results = []

        def fire(use_key):
            c = sol.app.test_client()
            c.post("/api/login", json={"username": self.name, "password": "secret123"})
            results.append(self.clean(cas, key=use_key, client=c).status_code)

        threads = [threading.Thread(target=fire, args=(key,)) for _ in range(4)]
        threads += [threading.Thread(target=fire, args=("other" + uuid.uuid4().hex,)) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(self.balance(), Decimal("1") - Decimal("0.01"), results)
        self.assertEqual(self.count("cleanup_batches"), 1, results)
        self.assertEqual(self.holdings(), set())
        self.assertIn(200, results)


class SoundPreferenceTests(Base):
    KEYS = ("master", "buy", "sell", "tip", "cleanup", "notification", "leaderboard")

    def test_new_users_default_to_everything_on(self):
        s = self.client.get("/api/settings").get_json()["sounds"]
        self.assertEqual(set(s), set(self.KEYS))
        self.assertTrue(all(s.values()))
        me = self.client.get("/api/me").get_json()["user"]
        self.assertEqual(me["sounds"], s)

    def test_existing_user_with_no_saved_value_gets_enabled_defaults(self):
        con = sol.db()
        try:
            con.execute("UPDATE users SET sound_prefs=NULL WHERE id=?", (self.uid,))
        finally:
            con.close()
        self.assertTrue(all(self.client.get("/api/settings").get_json()["sounds"].values()))

    def test_each_switch_is_independent(self):
        for key in ("buy", "sell", "tip", "cleanup", "notification", "leaderboard"):
            r = self.client.post("/api/settings", json={"sounds": {key: False}})
            self.assertEqual(r.status_code, 200)
            s = r.get_json()["sounds"]
            self.assertFalse(s[key])
            self.assertTrue(all(v for k, v in s.items() if k != key), (key, s))
            self.client.post("/api/settings", json={"sounds": {key: True}})

    def test_master_off_keeps_individual_choices_for_when_it_returns(self):
        self.client.post("/api/settings", json={"sounds": {"sell": False, "tip": False}})
        self.client.post("/api/settings", json={"sounds": {"master": False}})
        s = self.client.get("/api/settings").get_json()["sounds"]
        self.assertFalse(s["master"])
        self.assertEqual((s["sell"], s["tip"], s["buy"]), (False, False, True))
        self.client.post("/api/settings", json={"sounds": {"master": True}})
        s = self.client.get("/api/settings").get_json()["sounds"]
        self.assertEqual((s["master"], s["sell"], s["tip"], s["buy"]), (True, False, False, True))

    def test_persists_across_logout_and_login(self):
        self.client.post("/api/settings", json={"sounds": {"notification": False, "cleanup": False}})
        self.client.post("/api/logout", json={})
        fresh = sol.app.test_client()
        self.assertEqual(fresh.post("/api/login", json={"username": self.name, "password": "secret123"}).status_code, 200)
        s = fresh.get("/api/me").get_json()["user"]["sounds"]
        self.assertEqual((s["notification"], s["cleanup"], s["buy"]), (False, False, True))

    def test_does_not_touch_other_settings(self):
        self.client.post("/api/settings", json={"auto_claim": False})
        self.client.post("/api/settings", json={"sounds": {"buy": False}})
        d = self.client.get("/api/settings").get_json()
        self.assertFalse(d["auto_claim"])
        self.assertFalse(d["sounds"]["buy"])
        self.client.post("/api/settings", json={"auto_claim": True})
        self.assertFalse(self.client.get("/api/settings").get_json()["sounds"]["buy"])

    def test_validation(self):
        self.assertEqual(self.client.post("/api/settings", json={}).status_code, 400)
        self.assertEqual(self.client.post("/api/settings", json={"sounds": {"bogus": True}}).status_code, 400)
        self.assertEqual(self.client.post("/api/settings", json={"sounds": {"buy": "maybe"}}).status_code, 400)
        self.assertEqual(self.client.post("/api/settings", json={"sounds": {}}).status_code, 400)
        self.assertEqual(sol.app.test_client().post("/api/settings", json={"sounds": {"buy": False}}).status_code, 401)


class SchemaTests(Base):
    def test_trades_table_uses_pnl_sol_and_new_tables_exist(self):
        con = sol.db()
        try:
            cols = {r["name"] for r in con.execute("PRAGMA table_info(trades)")}
            ucols = {r["name"] for r in con.execute("PRAGMA table_info(users)")}
            tables = {r["name"] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
        self.assertIn("pnl_sol", cols)
        self.assertIn("sound_prefs", ucols)
        self.assertTrue({"cleanup_batches", "cleanup_items"} <= tables)


if __name__ == "__main__":
    unittest.main()
