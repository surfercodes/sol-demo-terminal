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
        self.marks = {}
        self.price = self.SOL_USD
        self._patches = [
            mock.patch.object(sol, "_paprika_pools_for_token", side_effect=self._fake_pools),
            mock.patch.object(sol, "fresh_sol_usd_price", side_effect=self._fake_price),
            mock.patch.object(sol, "get_prices", side_effect=lambda cas: {c: self.marks[c] for c in cas if c in self.marks}),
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


class SellLockTests(Base):
    """A position whose price is 95%+ below its average entry can only leave through Clean Up."""
    ENTRY = 0.01          # give(): 1000 tokens for $10

    def mark(self, ca, price, stale=False):
        self.marks[ca] = {"price": price, "quote_stale": stale, "liq": 5000.0}

    def test_helper_boundaries(self):
        self.assertTrue(sol.loss_blocks_sell(0.0005, 10, 1000))        # exactly 95% down
        self.assertTrue(sol.loss_blocks_sell(0.0004, 10, 1000))
        self.assertFalse(sol.loss_blocks_sell(0.00051, 10, 1000))      # 94.9% down
        self.assertTrue(sol.loss_blocks_sell(0, 10, 1000))
        for bad in ((0.0001, 0, 1000), (0.0001, 10, 0), (None, 10, 1000), ("x", 10, 1000), (-1, 10, 1000)):
            self.assertFalse(sol.loss_blocks_sell(*bad), bad)

    def test_cleanup_lists_tokens_down_95_even_when_the_pool_is_healthy(self):
        down = self.give(1, "DOWN96", state="healthy"); self.mark(down, 0.0004)
        ok80 = self.give(2, "DOWN80", state="healthy"); self.mark(ok80, 0.002)
        nomark = self.give(3, "NOPRICE", state="healthy")
        stale = self.give(4, "STALE", state="healthy"); self.mark(stale, 0.0001, stale=True)
        d = self.client.get("/api/cleanup/eligible").get_json()
        self.assertEqual([e["ca"] for e in d["eligible"]], [down])
        self.assertEqual((d["eligible"][0]["reason"], d["eligible"][0]["reason_label"]), ("down_loss", "Down 95%+"))
        self.assertEqual((d["healthy"], d["loss_block_pct"]), (3, 95.0))

    def test_clean_up_removes_a_down_95_token_for_the_flat_fee(self):
        down = self.give(5, "DOWN97", state="healthy"); self.mark(down, 0.0003)
        self.set_balance(1)
        r = self.clean([down])
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.holdings(), set())
        self.assertEqual(self.balance(), Decimal("1") - Decimal("0.01"))

    def test_clean_up_refuses_a_token_that_is_only_down_80(self):
        ok80 = self.give(6, "DOWN80", state="healthy"); self.mark(ok80, 0.002)
        self.set_balance(1)
        r = self.clean([ok80])
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "not_eligible"))
        self.assertEqual((self.balance(), self.holdings()), (Decimal("1"), {ok80}))

    # -- quote + trade endpoints ------------------------------------------------
    def _quote_mocks(self, fill_usd):
        out_lamports = int(fill_usd / self.SOL_USD * 1000 * 1e9)     # 1000 tokens sold
        return [
            mock.patch.object(sol, "cached_token_for_order", return_value={"symbol": "T", "name": "T", "price": fill_usd}),
            mock.patch.object(sol, "token_decimals_for_quote", return_value=6),
            mock.patch.object(sol, "jupiter_order_quote", return_value={"outAmount": str(out_lamports), "inAmount": "1000000000"}),
            mock.patch.object(sol, "validate_jupiter_quote", return_value=None),
            mock.patch.object(sol, "jupiter_price_impact_percent", return_value=0.1),
        ]

    def _sell_quote(self, ca, fill_usd):
        ps = self._quote_mocks(fill_usd)
        [p.start() for p in ps]
        try:
            return self.client.post("/api/demo-quote", json={"ca": ca, "pair": mint(900), "side": "sell", "amount": 100, "unit": "SOL"})
        finally:
            [p.stop() for p in ps]

    def test_indicative_quote_is_refused_when_down_95(self):
        ca = self.give(7, "LOCK", state="healthy")
        r = self._sell_quote(ca, 0.0004)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Clean Up", r.get_json()["error"])
        self.assertIn("95%", r.get_json()["error"])

    def test_indicative_quote_still_works_when_down_80(self):
        ca = self.give(8, "OK80", state="healthy")
        r = self._sell_quote(ca, 0.002)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))

    def _plant_quote(self, ca, fill_usd, qid):
        now = __import__("time").time()
        rec = {"uid": self.uid, "ca": ca, "pair": mint(900), "side": "sell", "unit": "SOL", "requested_amount": "100",
               "input_raw": "1000000000", "output_raw": "1", "input_decimals": 6, "output_decimals": 9, "token_decimals": 6,
               "sol_usd": str(self.SOL_USD), "principal_sol": str(fill_usd * 1000 / self.SOL_USD), "tokens": "1000", "sell_tokens": "1000",
               "fill_price_usd": str(fill_usd), "fee_usd": "0.10", "fee_sol": str(0.10 / self.SOL_USD), "market_cap": None,
               "liquidity": None, "symbol": "T", "name": "T", "image": None, "price_impact_pct": 0.1,
               "sol_price_source": "test", "sol_price_status": "fresh", "sol_price_checked_at": now,
               "created_at": now, "expires_at": now + 30, "used": False}
        with sol._demo_quotes_lock:
            sol._demo_quotes[qid] = rec

    def _trade(self, ca, qid):
        return self.client.post("/api/trade", json={"quote_id": qid, "idempotency_key": "idem" + uuid.uuid4().hex,
                                                      "ca": ca, "pair": mint(900), "side": "sell"})

    def test_committed_sell_is_refused_when_down_95_and_nothing_changes(self):
        ca = self.give(9, "LOCK2", state="healthy")
        self.set_balance(1)
        self._plant_quote(ca, 0.0004, "q-lock-" + uuid.uuid4().hex)
        qid = [k for k in sol._demo_quotes if k.startswith("q-lock-")][-1]
        r = self._trade(ca, qid)
        self.assertEqual(r.status_code, 409, r.get_data(as_text=True))
        self.assertIn("Clean Up", r.get_json()["error"])
        self.assertEqual((self.balance(), self.holdings()), (Decimal("1"), {ca}))

    def test_committed_sell_still_works_when_down_80(self):
        ca = self.give(10, "OK80B", state="healthy")
        self.set_balance(1)
        qid = "q-ok-" + uuid.uuid4().hex
        self._plant_quote(ca, 0.002, qid)
        r = self._trade(ca, qid)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(self.holdings(), set())

    # -- stop loss may not be used to sneak past the lock -------------------------
    def test_stop_loss_is_capped_below_the_lock(self):
        ca = self.give(11, "SL", state="healthy")
        self.assertEqual(self.client.post("/api/risk", json={"ca": ca, "sl_pct": 99, "tp_pct": ""}).status_code, 400)
        self.assertEqual(self.client.post("/api/risk", json={"ca": ca, "sl_pct": 95, "tp_pct": ""}).status_code, 400)
        r = self.client.post("/api/risk", json={"ca": ca, "sl_pct": 94, "tp_pct": ""})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))

    def _auto_close(self, ca, price):
        token = {"pair": mint(900), "price": price, "mcap": None, "liq": 5000.0, "symbol": "T", "quote_ts": __import__("time").time()}
        with mock.patch.object(sol, "fresh_dexpaprika_quote", return_value=token), \
             mock.patch.object(sol, "cache_age", return_value=0):
            return sol._auto_close_position(self.uid, ca, token, self.SOL_USD)

    def test_automatic_stop_loss_exit_still_works_below_the_lock(self):
        ca = self.give(12, "AUTO70", state="healthy")
        con = sol.db()
        try:
            con.execute("UPDATE positions SET sl_pct=50 WHERE user_id=? AND ca=?", (self.uid, ca))
        finally:
            con.close()
        self.set_balance(1)
        result = self._auto_close(ca, 0.003)          # 70% down: a normal stop loss
        self.assertIsNotNone(result)
        self.assertEqual(result["reason"], "STOP LOSS")
        self.assertEqual(self.holdings(), set())

    def test_automatic_exit_never_sells_a_position_down_95(self):
        ca = self.give(13, "AUTO97", state="healthy")
        con = sol.db()
        try:
            con.execute("UPDATE positions SET sl_pct=99 WHERE user_id=? AND ca=?", (self.uid, ca))   # legacy value
        finally:
            con.close()
        self.set_balance(1)
        self.assertIsNone(self._auto_close(ca, 0.0003))
        self.assertEqual((self.holdings(), self.balance()), ({ca}, Decimal("1")))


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
