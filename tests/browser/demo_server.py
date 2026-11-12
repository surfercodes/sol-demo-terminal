"""Offline demo server used by the browser checks.

Runs the real Flask app against a throw-away SQLite database. Only the two
network-dependent lookups are replaced (pool search and the SOL/USD quote), so
the cleanup, settings and notification endpoints are the genuine implementations.

    python tests/browser/demo_server.py [port]
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ["SOL_DEMO_DB"] = os.path.join(tempfile.mkdtemp(prefix="solbrowser-"), "browser.db")
os.environ["APP_ENV"] = "development"
os.environ["SECRET_KEY"] = "browser-test-secret"
os.environ.pop("DATABASE_URL", None)

import app as sol  # noqa: E402

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def mint(n):
    return ("".join(B58[int(c)] for c in "%06d" % n) + B58 * 2)[:44]


POOLS = {}
SOL_USD = [100.0]


def fake_pools(ca, force=False):
    value = POOLS.get(ca, [])
    if isinstance(value, Exception):
        raise value
    return value


sol._paprika_pools_for_token = fake_pools
sol.fresh_sol_usd_price = lambda: SOL_USD[0]

DEAD = [("RUGGED", "Rugged Cat"), ("MOONDOG", "Moon Dog"), ("PEPEX", "Pepe Extra"), ("GHOST", "Ghost Coin"),
        ("DRAIN", "Drained Pool"), ("ZEROLP", "Zero LP Token"), ("BONKER", "Bonker"), ("VANISH", "Vanishing Act")]
LIVE = [("LIVE1", "Healthy One"), ("LIVE2", "Healthy Two")]


def seed():
    con = sol.db()
    try:
        users = {}
        for name in ("demo", "tipper", "empty", "broke", "rich"):
            con.execute("INSERT INTO users(username,pw_hash,created_at,sol,sol_exact,start_sol,last_reset,auto_claim) "
                        "VALUES(?,?,?,?,?,?,?,1)", (name, sol.generate_password_hash("secret123"), int(time.time()), 1.0, "1", 1.0, 0))
            users[name] = con.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()["id"]
        con.execute("UPDATE users SET sol=0.004, sol_exact='0.004' WHERE id=?", (users["broke"],))
        n = 1
        for uname, count in (("demo", len(DEAD)), ("broke", 2), ("rich", 60)):
            for i in range(count):
                if uname == "rich":
                    sym, nm = "R%02d" % i, "Rich Dead %d" % i
                else:
                    sym, nm = DEAD[i]
                ca = mint(uname == "broke" and 900 + i or uname == "rich" and 1000 + i or n + i)
                POOLS[ca] = [] if i % 2 == 0 else [{"id": "P" + B58[:40], "liquidity_usd": 12.0 * (i % 3)}]
                con.execute("INSERT INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd,tokens_exact,cost_sol_exact,cost_usd_exact) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (users[uname], ca, sym, nm, None, 1234567.0 + i * 1000, 0.05, 5.0, "1234567", "0.05", "5"))
        for i, (sym, nm) in enumerate(LIVE):
            ca = mint(500 + i)
            POOLS[ca] = [{"id": "P" + B58[:40], "liquidity_usd": 250000.0}]
            con.execute("INSERT INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd,tokens_exact,cost_sol_exact,cost_usd_exact) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (users["demo"], ca, sym, nm, None, 5000.0, 0.1, 10.0, "5000", "0.1", "10"))
        ca = mint(777)
        POOLS[ca] = RuntimeError("provider down")
        con.execute("INSERT INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd,tokens_exact,cost_sol_exact,cost_usd_exact) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (users["demo"], ca, "FLAKY", "Flaky Provider", None, 10.0, 0.1, 10.0, "10", "0.1", "10"))
        con.commit() if hasattr(con, "commit") else None
    finally:
        con.close()


@sol.app.post("/__test__/reward")
def _reward():
    """Test helper: queue an unseen leaderboard reward for ?user=."""
    from flask import request, jsonify
    name = request.args.get("user", "demo")
    con = sol.db()
    try:
        uid = con.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()["id"]
        con.execute("INSERT INTO rewards(day,user_id,place,sol,profit_sol,claimed,seen) VALUES(?,?,?,?,?,1,0)",
                    ("2026-11-%02d" % (int(time.time()) % 28 + 1), uid, 1, 0.5, 0.9))
    finally:
        con.close()
    return jsonify(ok=True)


@sol.app.post("/__test__/activity")
def _activity():
    """Test helper: another trader makes a public buy (bell activity)."""
    from flask import jsonify
    con = sol.db()
    try:
        uid = con.execute("SELECT id FROM users WHERE username='tipper'").fetchone()["id"]
        con.execute("INSERT INTO trades(user_id,ca,symbol,side,tokens,price_usd,sol,sol_price,ts,fee_usd,fee_sol) "
                    "VALUES(?,?,?,?,?,?,?,?,?,0,0)", (uid, mint(321), "NEWBUY", "buy", 100.0, 0.001, 0.2, 100.0, int(time.time())))
    finally:
        con.close()
    return jsonify(ok=True)


@sol.app.post("/__test__/price")
def _price():
    from flask import request, jsonify
    v = request.args.get("v")
    SOL_USD[0] = None if v == "none" else float(v)
    return jsonify(ok=True)


DELAY = [0.0]


@sol.app.before_request
def _slow_cleanup():
    from flask import request
    if DELAY[0] and request.method == "POST" and request.path == "/api/cleanup":
        time.sleep(DELAY[0])


@sol.app.post("/__test__/delay")
def _delay():
    from flask import request, jsonify
    DELAY[0] = float(request.args.get("ms", "0")) / 1000.0
    return jsonify(ok=True)


_counter = [5000]


@sol.app.post("/__test__/seed")
def _seed_user():
    """Test helper: create ?user= with ?n= dead holdings and ?live= healthy ones (idempotent per name)."""
    from flask import request, jsonify
    name = request.args.get("user")
    n = int(request.args.get("n", "3"))
    live = int(request.args.get("live", "1"))
    con = sol.db()
    try:
        row = con.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()
        if not row:
            con.execute("INSERT INTO users(username,pw_hash,created_at,sol,sol_exact,start_sol,last_reset,auto_claim) "
                        "VALUES(?,?,?,?,?,?,?,1)", (name, sol.generate_password_hash("secret123"), int(time.time()), 1.0, "1", 1.0, 0))
            row = con.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()
        uid = row["id"]
        for i in range(n + live):
            _counter[0] += 1
            ca = mint(_counter[0])
            dead = i < n
            POOLS[ca] = [] if dead else [{"id": "P" + B58[:40], "liquidity_usd": 250000.0}]
            sym = ("DEAD%d" if dead else "LIVE%d") % i
            con.execute("INSERT INTO positions(user_id,ca,symbol,name,image,tokens,cost_sol,cost_usd,tokens_exact,cost_sol_exact,cost_usd_exact) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (uid, ca, sym, sym.title() + " Coin", None, 4200.0, 0.05, 5.0, "4200", "0.05", "5"))
    finally:
        con.close()
    return jsonify(ok=True)


seed()

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5055
    sol.app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)
