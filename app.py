import math
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import timedelta

import requests
from flask import Flask, jsonify, render_template, abort, request, session
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:  # SQLite remains available for local development
    psycopg2 = None
    RealDictCursor = None

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600

DEX = "https://api.dexscreener.com"
WSOL = "So11111111111111111111111111111111111111112"
CA_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

_cache = {}  # key -> (timestamp, data)


_backoff = {}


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


def dex_get(path):
    r = requests.get(DEX + path, timeout=8, headers={"User-Agent": "sol-demo/1.0"})
    r.raise_for_status()
    return r.json()


def liq(p):
    return (p.get("liquidity") or {}).get("usd") or 0


def _sp_cached():
    """SOL price from the cache only (never triggers a request)."""
    hit = _cache.get("sol")
    try:
        return hit[1]["price"] if hit and hit[1] else None
    except Exception:
        return None


def slim(p):
    """Keep only the fields our frontend needs."""
    liq_usd, liq_est = liq(p), False
    if not liq_usd:
        # DexScreener sends no liquidity for many brand-new / bonding-curve coins. Estimate it.
        mc = p.get("marketCap") or p.get("fdv") or 0
        dex = (p.get("dexId") or "").replace(".", "").replace("-", "").lower()
        sp0 = _sp_cached() or 150.0
        if mc and dex == "pumpfun":                       # pump.fun curve: reserves follow from the market cap
            liq_usd, liq_est = 2 * math.sqrt((mc / sp0) * 32.19) * sp0, True
        elif mc:
            liq_usd, liq_est = mc * 0.08, True            # otherwise assume the pool is ~8% of the market cap
    tx = p.get("txns") or {}
    h6 = tx.get("h6") or {}
    info = p.get("info") or {}
    return {
        "ca": p["baseToken"]["address"],
        "pair": p.get("pairAddress"),
        "symbol": p["baseToken"].get("symbol", "?"),
        "name": p["baseToken"].get("name", ""),
        "image": info.get("imageUrl"),
        "price": float(p["priceUsd"]) if p.get("priceUsd") else None,
        "mcap": p.get("marketCap") or p.get("fdv"),
        "fdv": p.get("fdv"),
        "liq": liq_usd,
        "liq_est": liq_est,
        "vol6": (p.get("volume") or {}).get("h6") or 0,
        "chg6": (p.get("priceChange") or {}).get("h6"),
        "buys6": h6.get("buys", 0),
        "sells6": h6.get("sells", 0),
        "chg": p.get("priceChange") or {},
        "vol": p.get("volume") or {},
        "txns": {k: {"buys": (v or {}).get("buys", 0), "sells": (v or {}).get("sells", 0)}
                 for k, v in tx.items()},
        "created": p.get("pairCreatedAt"),
        "dex": p.get("dexId"),
        "websites": [w.get("url") for w in (info.get("websites") or []) if w.get("url")],
        "socials": [{"type": s.get("type"), "url": s.get("url")}
                    for s in (info.get("socials") or []) if s.get("url")],
    }


def get_token(ca):
    """Best Solana pair (highest liquidity) for a token address, or None."""
    data = dex_get(f"/latest/dex/tokens/{ca}")
    pairs = [
        p for p in (data.get("pairs") or [])
        if p.get("chainId") == "solana" and p["baseToken"]["address"] == ca
    ]
    if not pairs:
        return None
    return slim(max(pairs, key=lambda p: (liq(p), p.get("marketCap") or p.get("fdv") or 0)))


def collect_candidates():
    addrs = []
    for path in ("/token-boosts/top/v1", "/token-boosts/latest/v1", "/token-profiles/latest/v1"):
        try:
            for item in dex_get(path):
                if item.get("chainId") == "solana" and item["tokenAddress"] not in addrs:
                    addrs.append(item["tokenAddress"])
        except Exception:
            pass
    return addrs[:30]  # DexScreener allows up to 30 addresses per request


def build_trending():
    addrs = collect_candidates()
    if not addrs:
        return []
    data = dex_get("/latest/dex/tokens/" + ",".join(addrs))
    best = {}
    for p in data.get("pairs") or []:
        if p.get("chainId") != "solana":
            continue
        ca = p["baseToken"]["address"]
        if ca not in best or liq(p) > liq(best[ca]):
            best[ca] = p
    tokens = [slim(p) for p in best.values()]
    tokens = [t for t in tokens if t["vol6"] > 0]
    tokens.sort(key=lambda t: t["vol6"], reverse=True)
    tokens = tokens[:24]
    try:
        sp = sol_price()
    except Exception:
        sp = None
    for t in tokens:
        t["grad"] = graduation(t["ca"], t, sp)   # pump.fun curve progress for the coin tiles
    return tokens


# ---------- API ----------
@app.route("/api/sol")
def api_sol():
    t = cached("sol", 3, lambda: get_token(WSOL))
    return jsonify({"price": t["price"] if t else None})


@app.route("/api/trending")
def api_trending():
    return jsonify(cached("trending", 60, build_trending))


@app.route("/api/token/<ca>")
def api_token(ca):
    if not CA_RE.match(ca):
        return jsonify({"error": "Invalid contract address"}), 400
    t = cached("tok:" + ca, 1.5, lambda: get_token(ca))
    if not t:
        return jsonify({"error": "Token not found on Solana"}), 404
    t = dict(t)
    t["ts"] = _cache["tok:" + ca][0] if ("tok:" + ca) in _cache else time.time()
    t["max_buy_usd"] = (t.get("liq") or 0) * MAX_BUY_LIQ_PCT
    try:
        add_extras(t, ca)
    except Exception:
        pass
    return jsonify(t)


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


class PostgresConnection:
    """Small compatibility layer so the existing app can use PostgreSQL or local SQLite."""
    def __init__(self, url):
        self.raw = psycopg2.connect(url, cursor_factory=RealDictCursor, sslmode="require")
        self.raw.autocommit = True

    def execute(self, sql, params=()):
        # App SQL uses SQLite-style positional ? placeholders; psycopg2 uses %s.
        sql = sql.replace("?", "%s")
        cur = self.raw.cursor()
        cur.execute(sql, params)
        return cur

    def close(self):
        self.raw.close()


def db():
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if database_url:
        if psycopg2 is None:
            raise RuntimeError("Install psycopg2-binary to use DATABASE_URL")
        # Supabase pooler connection strings may use postgres://; psycopg2 accepts it.
        return PostgresConnection(database_url)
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
                cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0, PRIMARY KEY(user_id, ca))""")
            con.execute("""CREATE TABLE IF NOT EXISTS trades(
                id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, ca TEXT NOT NULL, symbol TEXT, image TEXT,
                side TEXT NOT NULL, tokens DOUBLE PRECISION NOT NULL, price_usd DOUBLE PRECISION NOT NULL,
                sol DOUBLE PRECISION NOT NULL, sol_price DOUBLE PRECISION NOT NULL,
                pnl_sol DOUBLE PRECISION, pnl_pct DOUBLE PRECISION, ts BIGINT NOT NULL,
                mcap DOUBLE PRECISION, entry_mcap DOUBLE PRECISION)""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trades_user ON trades(user_id, ts)")
            con.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            con.execute("""CREATE TABLE IF NOT EXISTS rewards(
                id BIGSERIAL PRIMARY KEY, day TEXT NOT NULL, user_id BIGINT NOT NULL, place INTEGER NOT NULL,
                sol DOUBLE PRECISION NOT NULL, profit_sol DOUBLE PRECISION NOT NULL,
                claimed INTEGER NOT NULL DEFAULT 1, seen INTEGER NOT NULL DEFAULT 1)""")
            con.execute("CREATE TABLE IF NOT EXISTS token_ath(ca TEXT PRIMARY KEY, price DOUBLE PRECISION NOT NULL, ts BIGINT NOT NULL)")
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
        tokens REAL NOT NULL, cost_sol REAL NOT NULL,
        PRIMARY KEY(user_id, ca));
    CREATE TABLE IF NOT EXISTS trades(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL, ca TEXT NOT NULL, symbol TEXT, image TEXT,
        side TEXT NOT NULL, tokens REAL NOT NULL, price_usd REAL NOT NULL,
        sol REAL NOT NULL, sol_price REAL NOT NULL,
        pnl_sol REAL, pnl_pct REAL, ts INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_trades_user ON trades(user_id, ts);
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS rewards(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        day TEXT NOT NULL, user_id INTEGER NOT NULL, place INTEGER NOT NULL,
        sol REAL NOT NULL, profit_sol REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS token_ath(ca TEXT PRIMARY KEY, price REAL NOT NULL, ts INTEGER NOT NULL);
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
                             ("rewards", "seen", "INTEGER NOT NULL DEFAULT 1")):
        have = [r["name"] for r in con.execute("PRAGMA table_info(%s)" % table)]
        if col not in have:
            con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, decl))
    # old positions: estimate what they cost in USD from the buy trades
    for r in con.execute("SELECT user_id, ca, tokens FROM positions WHERE cost_usd=0 AND tokens>0").fetchall():
        b = con.execute("SELECT SUM(tokens*price_usd) AS v, SUM(tokens) AS q FROM trades "
                        "WHERE user_id=? AND ca=? AND side='buy'", (r["user_id"], r["ca"])).fetchone()
        if b and b["q"]:
            con.execute("UPDATE positions SET cost_usd=? WHERE user_id=? AND ca=?",
                        (r["tokens"] * b["v"] / b["q"], r["user_id"], r["ca"]))
    con.close()


init_db()


class TradeError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.msg = msg
        self.code = code


def cache_age(key):
    hit = _cache.get(key)
    return time.time() - hit[0] if hit else 1e9


def sol_price():
    t = cached("sol", 3, lambda: get_token(WSOL))
    return t["price"] if t and t["price"] else None


def get_prices(cas):
    """Prices for many tokens at once (30 per request)."""
    out = {}
    cas = list(cas)
    for i in range(0, len(cas), 30):
        chunk = cas[i:i + 30]

        def fetch(chunk=chunk):
            data = dex_get("/latest/dex/tokens/" + ",".join(chunk))
            best = {}
            for p in data.get("pairs") or []:
                if p.get("chainId") != "solana":
                    continue
                a = p["baseToken"]["address"]
                if a in chunk and (a not in best or liq(p) > liq(best[a])):
                    best[a] = p
            return {a: slim(p) for a, p in best.items()}

        try:
            out.update(cached("px:" + ",".join(sorted(chunk)), 3, fetch))
        except Exception:
            pass
    return out


def snapshot(con, uid):
    """Cash + every position valued at the current price (all in SOL)."""
    user = con.execute("SELECT sol, start_sol FROM users WHERE id=?", (uid,)).fetchone()
    rows = con.execute("SELECT * FROM positions WHERE user_id=? AND tokens>0", (uid,)).fetchall()
    sp = sol_price()
    prices = get_prices([r["ca"] for r in rows]) if rows and sp else {}
    positions, total = [], user["sol"]
    for r in rows:
        t = prices.get(r["ca"])
        price = t["price"] if t else None
        # if we can't get a price right now, value the position at what it cost
        value = (r["tokens"] * price / sp) if (price and sp) else r["cost_sol"]
        total += value
        positions.append({
            "ca": r["ca"], "symbol": r["symbol"], "name": r["name"], "image": r["image"],
            "tokens": r["tokens"], "cost_sol": r["cost_sol"], "cost_usd": r["cost_usd"], "price": price,
            "value_sol": value, "pnl_sol": value - r["cost_sol"],
            "pnl_pct": (value / r["cost_sol"] - 1) * 100 if r["cost_sol"] > 0 else 0.0,
        })
    positions.sort(key=lambda p: p["value_sol"], reverse=True)
    return {"sol": user["sol"], "total_sol": total, "positions": positions, "start_sol": user["start_sol"]}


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
    login_session(uid)
    return jsonify(user={"username": name, "sol": START_SOL})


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
    return jsonify(ok=True)


@app.get("/api/holding/<ca>")
def api_holding(ca):
    uid = session.get("uid")
    if not uid or not CA_RE.match(ca):
        return jsonify(tokens=0)
    con = db()
    try:
        r = con.execute("SELECT tokens, cost_sol, cost_usd FROM positions WHERE user_id=? AND ca=?",
                        (uid, ca)).fetchone()
    finally:
        con.close()
    if not r:
        return jsonify(tokens=0)
    return jsonify(tokens=r["tokens"], cost_sol=r["cost_sol"], cost_usd=r["cost_usd"])


@app.get("/api/portfolio")
def api_portfolio():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        snap = snapshot(con, uid)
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
REWARD_SOL = 1.0          # paid to each of the top 10 at every UTC reset
MIN_REWARD_PROFIT = 0.01  # you need at least this much realized profit (in SOL) to win
BOARD_SIZE = 50
_last_settle_check = {"day": None}


def day_str(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def settle_rewards(now=None):
    """Pay the top 10 of every finished UTC day (runs once per day, on the first request)."""
    now = now or time.time()
    today = day_str(now)
    if _last_settle_check["day"] == today:
        return
    today_start = int(now // 86400 * 86400)
    con = db()
    try:
        con.execute("BEGIN")
        row = con.execute("SELECT value FROM meta WHERE key='last_settled'").fetchone()
        if row is None:   # first run ever: start counting from yesterday, pay nothing back
            con.execute("INSERT INTO meta(key, value) VALUES('last_settled', ?)",
                        (str(today_start - 86400),))
            con.execute("COMMIT")
            _last_settle_check["day"] = today
            return
        last = int(row["value"])
        d, guard = last + 86400, 0
        while d < today_start and guard < 400:
            winners = con.execute(
                """SELECT t.user_id, SUM(t.pnl_sol) AS p, SUM(t.pnl_sol) / u.start_sol AS roi, u.auto_claim AS ac
                   FROM trades t JOIN users u ON u.id = t.user_id
                   WHERE t.side='sell' AND t.ts>=? AND t.ts<?
                   GROUP BY t.user_id HAVING SUM(t.pnl_sol) >= ?
                   ORDER BY roi DESC LIMIT 10""", (d, d + 86400, MIN_REWARD_PROFIT)).fetchall()
            for place, w in enumerate(winners, 1):
                claimed = 1 if w["ac"] else 0          # auto-claim ON: the SOL lands in the balance now
                if claimed:
                    con.execute("UPDATE users SET sol = sol + ? WHERE id=?", (REWARD_SOL, w["user_id"]))
                con.execute("INSERT INTO rewards(day, user_id, place, sol, profit_sol, claimed, seen) "
                            "VALUES(?,?,?,?,?,?,0)",
                            (day_str(d), w["user_id"], place, REWARD_SOL, w["p"], claimed))
            last = d
            d += 86400
            guard += 1
        con.execute("UPDATE meta SET value=? WHERE key='last_settled'", (str(last),))
        con.execute("COMMIT")
        _last_settle_check["day"] = today
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
    finally:
        con.close()


@app.before_request
def _settle_hook():
    if request.path.startswith("/api/"):
        settle_rewards()


# ---- ATH (all-time high) ----
_ath_mem = {}
_ath_inflight = set()


def _ath_stored(ca):
    if ca not in _ath_mem:
        con = db()
        try:
            r = con.execute("SELECT price FROM token_ath WHERE ca=?", (ca,)).fetchone()
        finally:
            con.close()
        _ath_mem[ca] = r["price"] if r else 0.0
    return _ath_mem[ca]


def _ath_save(ca, price):
    if not price or price <= _ath_stored(ca):
        return
    _ath_mem[ca] = price
    con = db()
    try:
        con.execute("""INSERT INTO token_ath(ca, price, ts) VALUES(?,?,?)
                       ON CONFLICT(ca) DO UPDATE SET price=excluded.price, ts=excluded.ts
                       WHERE excluded.price > token_ath.price""", (ca, price, int(time.time())))
    finally:
        con.close()


def _fetch_ohlcv_ath(ca, pair):
    """Look at the token's full daily candle history (GeckoTerminal) for its highest price."""
    try:
        r = requests.get(
            f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pair}/ohlcv/day",
            params={"aggregate": 1, "limit": 1000, "currency": "usd"},
            headers={"Accept": "application/json", "User-Agent": "sol-demo/1.0"}, timeout=6)
        r.raise_for_status()
        rows = r.json()["data"]["attributes"]["ohlcv_list"]
        hi = max((float(x[2]) for x in rows), default=0)
        if hi > 0:
            _ath_save(ca, hi)
    except Exception:
        pass
    finally:
        _ath_inflight.discard(ca)


def ath_value(ca, pair, price):
    # history lookup runs in the background (at most once per 10 min per token)
    if pair and ca not in _ath_inflight and cache_age("athchk:" + ca) > 600:
        _cache["athchk:" + ca] = (time.time(), True)
        _ath_inflight.add(ca)
        threading.Thread(target=_fetch_ohlcv_ath, args=(ca, pair), daemon=True).start()
    _ath_save(ca, price)   # we also remember every price we ever see
    return max(_ath_stored(ca), price or 0)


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
    sp = sol_price()
    price = t["price"]
    supply = (t["mcap"] / price) if (t.get("mcap") and price) else None
    ath = ath_value(ca, t.get("pair"), price)
    t["ath"] = ath
    t["ath_mcap"] = ath * supply if (ath and supply) else None
    t["from_ath"] = (price / ath - 1) * 100 if (ath and price) else None
    t["grad"] = graduation(ca, t, sp)


# ---------- Trading ----------
@app.post("/api/trade")
def api_trade():
    d = request.get_json(silent=True) or {}
    ca = str(d.get("ca", ""))
    side = d.get("side")
    unit = "USD" if d.get("unit") == "USD" else "SOL"
    try:
        amount = float(d.get("amount"))
    except (TypeError, ValueError):
        return jsonify(error="Enter a valid amount"), 400
    if not CA_RE.match(ca) or side not in ("buy", "sell") or not math.isfinite(amount) or amount <= 0:
        return jsonify(error="Invalid order"), 400
    if not session.get("uid"):
        return jsonify(error="Log in first"), 401

    # The SERVER decides the price. Never trust a price sent from the browser.
    try:
        sp = sol_price()
        t = cached("tok:" + ca, 1.5, lambda: get_token(ca))
    except Exception:
        return jsonify(error="Price feed unavailable, try again"), 503
    if not sp or not t or not t["price"]:
        return jsonify(error="Couldn't get a price for this token"), 503
    if cache_age("sol") > 20 or cache_age("tok:" + ca) > 10:
        return jsonify(error="Price feed is lagging, try again in a moment"), 503
    price = t["price"]
    mcap = t.get("mcap")
    supply = (mcap / price) if mcap else None

    con = db()
    try:
        con.execute("BEGIN")
        # PostgreSQL can lock the account row; SQLite does not support FOR UPDATE.
        user_sql = "SELECT * FROM users WHERE id=?"
        if isinstance(con, PostgresConnection):
            user_sql += " FOR UPDATE"
        user = con.execute(user_sql, (session["uid"],)).fetchone()
        if not user:
            raise TradeError("Log in first", 401)

        if side == "buy":
            sol_amount = amount if unit == "SOL" else amount / sp
            if sol_amount < MIN_BUY_SOL:
                raise TradeError("Minimum buy is %.2f SOL" % MIN_BUY_SOL)
            if sol_amount > user["sol"] + 1e-9:
                raise TradeError("Not enough demo SOL")
            sol_amount = min(sol_amount, user["sol"])
            usd = sol_amount * sp
            max_usd = (t["liq"] or 0) * MAX_BUY_LIQ_PCT
            if usd > max_usd:
                raise TradeError("Too big for this pool's liquidity. Max buy is about $%d" % int(max_usd))
            tokens = usd / price
            pnl = pnl_pct = None
            entry_mc = mcap
            con.execute("UPDATE users SET sol = sol - ? WHERE id=?", (sol_amount, user["id"]))
            trade_values = (
                user["id"], ca, t["symbol"], t["name"],
                t["image"], tokens, sol_amount, usd
            )

            if isinstance(con, PostgresConnection):
                # Give the target table an alias so PostgreSQL can distinguish
                # existing position values from the incoming EXCLUDED values.
                con.execute("""
                    INSERT INTO positions AS p
                    (user_id, ca, symbol, name, image, tokens, cost_sol, cost_usd)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(user_id, ca) DO UPDATE SET
                        tokens = p.tokens + EXCLUDED.tokens,
                        cost_sol = p.cost_sol + EXCLUDED.cost_sol,
                        cost_usd = p.cost_usd + EXCLUDED.cost_usd,
                        symbol = EXCLUDED.symbol,
                        name = EXCLUDED.name,
                        image = EXCLUDED.image
                """, trade_values)
            else:
                # SQLite uses the same upsert structure, with its own target
                # table column references.
                con.execute("""
                    INSERT INTO positions
                    (user_id, ca, symbol, name, image, tokens, cost_sol, cost_usd)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(user_id, ca) DO UPDATE SET
                        tokens = tokens + excluded.tokens,
                        cost_sol = cost_sol + excluded.cost_sol,
                        cost_usd = cost_usd + excluded.cost_usd,
                        symbol = excluded.symbol,
                        name = excluded.name,
                        image = excluded.image
                """, trade_values)
        else:
            pos = con.execute("SELECT * FROM positions WHERE user_id=? AND ca=?",
                              (user["id"], ca)).fetchone()
            if not pos or pos["tokens"] <= 0:
                raise TradeError("You don't hold this token")
            pct = min(amount, 100.0)
            tokens = pos["tokens"] if pct >= 100 else pos["tokens"] * pct / 100
            frac = tokens / pos["tokens"]
            usd = tokens * price
            sol_amount = usd / sp
            cost_part = pos["cost_sol"] * frac
            pnl = sol_amount - cost_part
            pnl_pct = (pnl / cost_part * 100) if cost_part > 0 else 0.0
            avg_entry = (pos["cost_usd"] / pos["tokens"]) if pos["cost_usd"] > 0 else None
            entry_mc = avg_entry * supply if (avg_entry and supply) else None
            if pct >= 100:
                con.execute("DELETE FROM positions WHERE user_id=? AND ca=?", (user["id"], ca))
            else:
                con.execute("UPDATE positions SET tokens = tokens - ?, cost_sol = cost_sol - ?, "
                            "cost_usd = cost_usd - ? WHERE user_id=? AND ca=?",
                            (tokens, cost_part, pos["cost_usd"] * frac, user["id"], ca))
            con.execute("UPDATE users SET sol = sol + ? WHERE id=?", (sol_amount, user["id"]))

        trade_ts = int(time.time())
        con.execute("""INSERT INTO trades(user_id, ca, symbol, image, side, tokens, price_usd,
                       sol, sol_price, pnl_sol, pnl_pct, ts, mcap, entry_mcap)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (user["id"], ca, t["symbol"], t["image"], side, tokens, price,
                     sol_amount, sp, pnl, pnl_pct, trade_ts, mcap, entry_mc))
        bal = con.execute("SELECT sol FROM users WHERE id=?", (user["id"],)).fetchone()["sol"]
        left = con.execute("SELECT tokens, cost_sol, cost_usd FROM positions WHERE user_id=? AND ca=?",
                           (user["id"], ca)).fetchone()
        con.execute("COMMIT")
        return jsonify(ok=True, side=side, symbol=t["symbol"], tokens=tokens, price=price,
                       sol=sol_amount, usd=usd, pnl_sol=pnl, pnl_pct=pnl_pct, mcap=mcap,
                       balance_sol=bal,
                       holding=left["tokens"] if left else 0,
                       cost_sol=left["cost_sol"] if left else 0,
                       cost_usd=left["cost_usd"] if left else 0,
                       entry_mcap=entry_mc, sol_price=sp, trade_ts=trade_ts)
    except TradeError as e:
        con.execute("ROLLBACK")
        return jsonify(error=e.msg), e.code
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        app.logger.exception("Trade execution failed")
        return jsonify(error="Trade could not be completed. Check the server log for details and try again."), 500
    finally:
        con.close()


# ---------- Leaderboard ----------
def win_rate(w, l):
    n = (w or 0) + (l or 0)
    return (w / n * 100.0) if n else None


def alltime_board():
    con = db()
    try:
        users = con.execute("SELECT id, username, sol, start_sol, last_seen FROM users").fetchall()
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
    for p in pos:
        t = prices.get(p["ca"])
        price = t["price"] if t else None
        total[p["user_id"]] += (p["tokens"] * price / sp) if (price and sp) else p["cost_sol"]
    # ranked by RETURN on the starting balance, so a $20 start can beat a $1,000 start
    # reward SOL is NOT counted as trading return (otherwise a tiny account + 1 SOL reward would look like +1000%)
    ret = {u["id"]: ((total[u["id"]] - paid.get(u["id"], 0)) / u["start_sol"] - 1) * 100 for u in users}
    ranked = sorted(users, key=lambda u: ret[u["id"]], reverse=True)[:BOARD_SIZE]
    out = []
    for i, u in enumerate(ranked):
        s = st.get(u["id"])
        w = (s["w"] or 0) if s else 0
        l = (s["l"] or 0) if s else 0
        out.append({"rank": i + 1, "username": u["username"], "total_sol": total[u["id"]],
                    "start_sol": u["start_sol"], "return_pct": ret[u["id"]],
                    "wins": w, "losses": l, "win_rate": win_rate(w, l),
                    "realized_sol": (s["net"] or 0) if s else 0, "online": is_online(u["last_seen"])})
    return out


@app.get("/api/leaderboard")
def api_leaderboard():
    now = time.time()
    ts0 = int(now // 86400 * 86400)
    con = db()
    try:
        rows = con.execute(
            """SELECT u.username, u.last_seen AS seen, u.start_sol AS st, SUM(t.pnl_sol) AS p, COUNT(*) AS n,
                      SUM(CASE WHEN t.pnl_sol>0 THEN 1 ELSE 0 END) AS w,
                      SUM(CASE WHEN t.pnl_sol<0 THEN 1 ELSE 0 END) AS l,
                      COALESCE(SUM(CASE WHEN t.pnl_sol>0 THEN t.pnl_sol END),0) AS g,
                      COALESCE(SUM(CASE WHEN t.pnl_sol<0 THEN t.pnl_sol END),0) AS ls
               FROM trades t JOIN users u ON u.id = t.user_id
               WHERE t.side='sell' AND t.ts >= ?
               GROUP BY t.user_id, u.username, u.last_seen, u.start_sol ORDER BY (SUM(t.pnl_sol) / u.start_sol) DESC LIMIT ?""", (ts0, BOARD_SIZE)).fetchall()
        today = [{"rank": i + 1, "username": r["username"], "profit_sol": r["p"], "roi": r["p"] / r["st"] * 100,
                  "gain_sol": r["g"], "loss_sol": r["ls"], "wins": r["w"] or 0, "losses": r["l"] or 0,
                  "win_rate": win_rate(r["w"], r["l"]), "sells": r["n"], "online": is_online(r["seen"])}
                 for i, r in enumerate(rows)]
        wday = con.execute("SELECT MAX(day) AS d FROM rewards").fetchone()["d"]
        winners = []
        if wday:
            winners = [dict(x) for x in con.execute(
                """SELECT r.place AS rank, u.username, u.last_seen AS seen, r.sol, r.profit_sol
                   FROM rewards r JOIN users u ON u.id = r.user_id
                   WHERE r.day=? ORDER BY r.place""", (wday,)).fetchall()]
    finally:
        con.close()
    for x in winners:
        x["online"] = is_online(x.pop("seen", 0))
    return jsonify(today=today, alltime=cached("board:all", 15, alltime_board),
                   winners=winners, winners_day=wday, reset_in=int(ts0 + 86400 - now),
                   reward_sol=REWARD_SOL, min_profit=MIN_REWARD_PROFIT)


@app.get("/api/trader/<username>")
def api_trader(username):
    if not USER_RE.match(username):
        return jsonify(error="Trader not found"), 404
    ts0 = int(time.time() // 86400 * 86400)
    cols = "symbol, image, ca, pnl_sol, pnl_pct, entry_mcap, mcap, ts"
    con = db()
    try:
        u = con.execute("SELECT id, username, created_at, last_seen, start_sol FROM users WHERE username=?",
                        (username,)).fetchone()
        if not u:
            return jsonify(error="Trader not found"), 404
        snap = snapshot(con, u["id"])
        s = con.execute(
            """SELECT SUM(CASE WHEN pnl_sol>0 THEN 1 ELSE 0 END) AS w,
                      SUM(CASE WHEN pnl_sol<0 THEN 1 ELSE 0 END) AS l,
                      COALESCE(SUM(pnl_sol),0) AS net
               FROM trades WHERE user_id=? AND side='sell' AND pnl_sol IS NOT NULL""", (u["id"],)).fetchone()
        wins = [dict(r) for r in con.execute(
            "SELECT %s FROM trades WHERE user_id=? AND side='sell' AND pnl_sol>0 "
            "ORDER BY pnl_sol DESC LIMIT 5" % cols, (u["id"],)).fetchall()]
        losses = [dict(r) for r in con.execute(
            "SELECT %s FROM trades WHERE user_id=? AND side='sell' AND pnl_sol<0 "
            "ORDER BY pnl_sol ASC LIMIT 5" % cols, (u["id"],)).fetchall()]
        n = con.execute("SELECT COUNT(*) AS c FROM trades WHERE user_id=?", (u["id"],)).fetchone()["c"]
        day = con.execute("SELECT COALESCE(SUM(pnl_sol),0) AS p FROM trades "
                          "WHERE user_id=? AND side='sell' AND ts>=?", (u["id"], ts0)).fetchone()["p"]
        won = con.execute("SELECT COUNT(*) AS c FROM rewards WHERE user_id=?", (u["id"],)).fetchone()["c"]
    finally:
        con.close()
    w, l = (s["w"] or 0), (s["l"] or 0)
    return jsonify(username=u["username"], joined=u["created_at"], total_sol=snap["total_sol"],
                   cash_sol=snap["sol"], today_profit_sol=day, trades=n, rewards=won,
                   wins=w, losses=l, win_rate=win_rate(w, l), net_sol=s["net"] or 0,
                   top_wins=wins, top_losses=losses,
                   online=is_online(u["last_seen"]), last_seen=u["last_seen"], start_sol=u["start_sol"])


@app.get("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    users = []
    if re.match(r"^[A-Za-z0-9_]{1,16}$", q):
        like = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")   # _ is a wildcard in LIKE
        con = db()
        try:
            rows = con.execute(
                "SELECT username, last_seen FROM users WHERE username LIKE ? ESCAPE '\\' "
                "ORDER BY (LOWER(username)=LOWER(?)) DESC, LENGTH(username) LIMIT 6",
                (like + "%", q)).fetchall()
        finally:
            con.close()
        users = [{"username": r["username"], "online": is_online(r["last_seen"])} for r in rows]
    return jsonify(users=users, is_ca=bool(CA_RE.match(q)))


@app.get("/api/px/<ca>")
def api_px(ca):
    """Tiny, fast price endpoint for the live position card."""
    if not CA_RE.match(ca):
        return jsonify(error="Invalid contract address"), 400
    try:
        t = cached("tok:" + ca, 1.0, lambda: get_token(ca))
    except Exception:
        return jsonify(error="Price feed unavailable"), 503
    if not t:
        return jsonify(error="Token not found"), 404
    return jsonify(price=t["price"], mcap=t["mcap"], liq=t["liq"], ts=_cache["tok:" + ca][0])


# ---------- Pro chart data ----------
GT_TF = {"1": ("minute", 1), "5": ("minute", 5), "15": ("minute", 15), "60": ("hour", 1), "240": ("hour", 4)}


def fetch_candles(pair, tf):
    unit, agg = GT_TF[tf]
    r = requests.get(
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
RESET_COOLDOWN = 3600          # one fresh start per hour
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
    """Rewards the user hasn't been shown yet. Returned ONCE, then marked as seen."""
    rows = con.execute("SELECT day, place, sol, profit_sol, claimed FROM rewards "
                       "WHERE user_id=? AND seen=0 ORDER BY id", (uid,)).fetchall()
    if rows:
        con.execute("UPDATE rewards SET seen=1 WHERE user_id=? AND seen=0", (uid,))
    return [dict(r) for r in rows]


def user_payload(uid):
    con = db()
    try:
        u = con.execute("SELECT username, sol, auto_claim FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            return None
        cele = pending_celebration(con, uid)
        unc = con.execute("SELECT COALESCE(SUM(sol),0) AS s FROM rewards WHERE user_id=? AND claimed=0",
                          (uid,)).fetchone()["s"]
    finally:
        con.close()
    touch_seen(uid)
    return {"username": u["username"], "sol": u["sol"], "auto_claim": bool(u["auto_claim"]),
            "unclaimed_sol": unc, "celebrate": cele}


@app.get("/api/me")
def api_me():
    uid = session.get("uid")
    if not uid:
        return jsonify(user=None)
    p = user_payload(uid)
    if not p:
        session.clear()
        return jsonify(user=None)
    return jsonify(user=p)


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
    finally:
        con.close()
    wait = max(0, int(u["last_reset"] + RESET_COOLDOWN - time.time()))
    return jsonify(username=u["username"], joined=u["created_at"], sol=u["sol"], start_sol=u["start_sol"],
                   auto_claim=bool(u["auto_claim"]), unclaimed_sol=unc["s"], unclaimed_n=unc["n"],
                   reset_wait=wait, min_usd=RESET_MIN_USD, max_usd=RESET_MAX_USD, default_sol=START_SOL)


@app.post("/api/settings")
def api_settings_set():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    d = request.get_json(silent=True) or {}
    if "auto_claim" in d:
        con = db()
        try:
            con.execute("UPDATE users SET auto_claim=? WHERE id=?", (1 if d["auto_claim"] else 0, uid))
        finally:
            con.close()
    return jsonify(ok=True)


@app.post("/api/rewards/claim")
def api_rewards_claim():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    con = db()
    try:
        con.execute("BEGIN")
        amt = con.execute("SELECT COALESCE(SUM(sol),0) AS s FROM rewards WHERE user_id=? AND claimed=0",
                          (uid,)).fetchone()["s"]
        if amt > 0:
            con.execute("UPDATE rewards SET claimed=1 WHERE user_id=? AND claimed=0", (uid,))
            con.execute("UPDATE users SET sol = sol + ? WHERE id=?", (amt, uid))
        bal = con.execute("SELECT sol FROM users WHERE id=?", (uid,)).fetchone()["sol"]
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    return jsonify(ok=True, claimed_sol=amt, balance_sol=bal)


@app.post("/api/account/reset")
def api_account_reset():
    uid = session.get("uid")
    if not uid:
        return jsonify(error="Log in first"), 401
    d = request.get_json(silent=True) or {}
    usd = d.get("usd")
    if usd is None:
        new_sol = START_SOL
    else:
        try:
            usd = float(usd)
        except (TypeError, ValueError):
            return jsonify(error="Enter a valid amount"), 400
        if not math.isfinite(usd) or usd < RESET_MIN_USD or usd > RESET_MAX_USD:
            return jsonify(error="Pick between $%d and $%d" % (RESET_MIN_USD, RESET_MAX_USD)), 400
        try:
            sp = sol_price()
        except Exception:
            sp = None
        if not sp:
            return jsonify(error="SOL price unavailable, try again in a moment"), 503
        new_sol = round(usd / sp, 6)
    con = db()
    try:
        con.execute("BEGIN")
        reset_sql = "SELECT last_reset FROM users WHERE id=?"
        if isinstance(con, PostgresConnection):
            reset_sql += " FOR UPDATE"
        u = con.execute(reset_sql, (uid,)).fetchone()
        wait = int(u["last_reset"] + RESET_COOLDOWN - time.time())
        if wait > 0:
            con.execute("ROLLBACK")
            return jsonify(error="You can start over again in %d min" % (wait // 60 + 1)), 429
        con.execute("DELETE FROM positions WHERE user_id=?", (uid,))
        con.execute("DELETE FROM trades WHERE user_id=?", (uid,))
        con.execute("UPDATE users SET sol=?, start_sol=?, last_reset=? WHERE id=?",
                    (new_sol, new_sol, int(time.time()), uid))
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        con.close()
    return jsonify(ok=True, balance_sol=new_sol, start_sol=new_sol)


# ---------- Pages ----------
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


@app.route("/about")
def about():
    return render_template("about.html", active="about")


@app.get("/api/activity")
def api_activity():
    con = db()
    try:
        rows = con.execute("""SELECT t.id, u.username, t.side, t.symbol, t.ca, t.sol, t.pnl_sol, t.ts
                              FROM trades t JOIN users u ON u.id = t.user_id
                              ORDER BY t.id DESC LIMIT 15""").fetchall()
    finally:
        con.close()
    return jsonify([dict(r) for r in rows])


@app.get("/api/stats")
def api_stats():
    con = db()
    try:
        traders = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        trades = con.execute("SELECT COUNT(*) AS c FROM trades").fetchone()["c"]
        rewarded = con.execute("SELECT COALESCE(SUM(sol),0) AS s FROM rewards").fetchone()["s"]
    finally:
        con.close()
    return jsonify(traders=traders, trades=trades, rewarded=rewarded)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=True)
