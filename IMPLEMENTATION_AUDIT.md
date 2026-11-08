# Solana Demo Trading Terminal — implementation audit and delivery notes

**Audit / update date:** 8 November 2026  
**Input archive:** `sol-demo-terminal-speed-stability-update(2).zip`

## 1. Existing application architecture

The supplied ZIP is an established **Python Flask monolith**, not a React/TypeScript + Node application. Its working structure is:

- `app.py`: Flask routes, provider requests, market-data selection, demo trade accounting, SQLite/PostgreSQL access, cache refreshers, rewards, profiles, discovery and business logic.
- `templates/`: Jinja-rendered pages for home, discovery, token, portfolio, leaderboard, profiles, replay, settings and about.
- `static/js/`: browser-side JavaScript modules, including `token.js`, `portfolio.js`, `discover.js` and shared UI logic. There is no React or TypeScript build pipeline.
- `static/css/`: versioned CSS layers, including the responsive/mobile refinements.
- `static/sw.js`: static-asset service worker. Dynamic pages, balances and API results are deliberately network-only.
- `requirements.txt` and `Procfile`: Python dependencies and a Gunicorn `gthread` deployment with **one worker and eight threads**.
- Database: SQLite for local development; PostgreSQL when `DATABASE_URL` is configured. Existing application startup creates/migrates tables additively.
- Market-data work is centralised in the Flask backend. Requests use reusable `requests.Session` objects, short in-memory caches and bounded background refresh workers. Redis is not present and is not needed for the configured single backend process.

The original archive has been preserved. This update was applied to a separate extracted working copy; the supplied ZIP was not modified in place.

## 2. Existing functionality retained

The supplied project already contains authentication, demo balances, simulated buy/sell accounting, positions, trade history, portfolios, public profiles, leaderboard and rewards, achievements, settings, themes, community/interest features, token discovery, watchlists, chart embedding, GeckoTerminal historical candles, pool ATH display, risk controls, replay pages, demo-SOL tips and mobile/PWA presentation. These paths were retained rather than replaced with a new framework.

The configured demo trading endpoint uses a server-side, uncached DexPaprika quote for the exact pool selected by the token page. It does not sign, submit or execute blockchain transactions. Existing account/position/trade table formats were not redesigned in this pass.

## 3. Changes in this update

### Persistent server-side open-position tracking

- Added a `market_snapshots` table in both SQLite and PostgreSQL initialisation, with additive PostgreSQL/SQLite column migrations for field-level source labels.
- Added a background tracker that queries distinct mints with open positions, so two users holding the same mint share one upstream observation cycle.
- The tracker is independent of mounted React/browser components (the app has no React components); it runs in the Flask backend process.
- It refreshes a bounded batch of four unique mint/pool observations per cycle, then sleeps 15 seconds; actual wall-clock cycle time also includes the provider request time. The batch is deliberately bounded; large position sets may therefore take multiple cycles to refresh. This is not an upstream freshness guarantee.
- It pins updates to an exact DexPaprika pool, validates the pool/network/mint identity and provider price timestamp, and refuses observations without a valid positive price and source timestamp.
- It writes snapshots persistently and prevents an older provider timestamp from overwriting a newer stored observation.
- DEX Screener market cap, liquidity and volume are accepted only when the returned Solana pair address is exactly the selected pool and the mint belongs to that pair. Missing volume remains `null`, rather than becoming a misleading zero.
- FDV is stored separately and never substituted into the market-cap field. When only FDV is known, its type is labelled `FDV (est.)` while `market_cap` remains `null`.
- A successful demo trade seeds/pins the snapshot with the exact pool and timestamp used for that simulated fill inside the same database transaction. The next tracker cycle enriches it with the exact-pool DEX Screener metrics.
- The selected-pool snapshot is retained after a position closes, so later token-page views and subsequent demo positions do not silently jump to a different pool. Open-position tracking itself only queries mints that still have active positions.
- `/api/holding/<mint>` and the portfolio API return the saved snapshot and recalculated freshness state. The token page reloads its holding snapshot when the tab becomes visible again; the portfolio continues its existing eight-second refresh cycle.
- Portfolio cards now show token name/ticker, token amount, average entry price, latest stored price, market cap or explicitly labelled FDV estimate, position value/P&L, price source, source age and source timestamp. The token position panel also displays average entry price and persisted source freshness.

### Selected-pool candle handling

- Added the 1-day timeframe to the existing GeckoTerminal historical-candle request path.
- Candle responses are checked for valid positive finite OHLC values and valid high/low envelopes, de-duplicated by timestamp (last valid duplicate wins) and sorted.
- The candle API includes source, selected pool address, and the `historical` candle type.
- The existing Lightweight Charts code keeps locally built candles visibly described as estimates, not verified trade history.

### Local reliability and setup

- Added `SOL_DEMO_DISABLE_BACKGROUND=1` as a test/import switch for disabling daemon workers.
- Versioned the changed JS/CSS and service-worker cache assets.
- Added `.env.example` with placeholders only; it contains no real credentials.
- Added focused automated regression tests for the snapshot tracker, exact-pool verification, source timestamp ordering, staleness and candle normalization.

## 4. Important conflicts and decisions

The requested target stack is not compatible with the current application as a drop-in change: the ZIP contains Flask + Jinja + vanilla JavaScript, and no React/TypeScript/Node/Socket.IO package or build system. A full rewrite or framework migration would put the existing account, trade, rewards and profile features at risk. This delivery therefore preserves Flask and uses the existing backend cache/refresh model rather than introducing Socket.IO, Node, Redis or a front-end migration as an untested replacement.

The current `Procfile` configures a single Gunicorn worker. The new in-memory cache and background tracker are process-local, matching that configuration. Running multiple Gunicorn workers or multiple backend instances without a distributed scheduler/lock would start duplicate trackers; do not increase the worker count without designing that coordination first.

## 5. Not implemented in this incremental pass

These items from the master specification remain outstanding and are **not** claimed as complete:

- DexPaprika SSE price streaming and reconnection management.
- DexPaprika historical OHLCV as the primary chart-history source, and historical confirmation/replacement of locally estimated candles. The current historical source remains GeckoTerminal.
- Jupiter Price V3 reference fallback.
- Jupiter Swap API V2 indicative demo quotes or quote-based buy/sell fills. Existing demo fills still use the established exact-pool DexPaprika pricing path and existing float/REAL/DOUBLE PRECISION accounting. No decimal-ledger migration or order idempotency key was added in this pass.
- GeckoTerminal as a complete market-metrics/pool-discovery fallback and provider-wide normalized models across all feeds.
- Full pool catalogue persistence: the application does **not** save every available pool for a mint. It scores the available DexPaprika pools when choosing a main pool, then persists the chosen pool in the market snapshot so the position tracker and token page stay aligned.
- Full discovery redesign: the existing discovery sections and candidate feeds are retained, but new-token discovery is not yet backed by PumpPortal, organic trending is not yet rebuilt from a dedicated recent-volume/transactions/liquidity score, and paid boosts are not yet isolated into a separate Boosted section.
- Market-cap/liquidity/volume snapshot enrichment is currently tied to mints with open demo positions (plus the retained selected-pool snapshot). It is not yet a universal market-information service for every token header, discovery row or unheld token.
- PumpPortal new-token/migration subscriptions and RugCheck. These remain optional/future integrations; risk information must remain unavailable rather than inferred when a verified endpoint is not configured.
- Three separately persisted ATH measures (pool ATH, tracked ATH and available-history ATH). Existing ATH behaviour is retained.
- Socket.IO push delivery. Clients continue to use the app's existing periodic HTTP refreshes.
- Server-side stop-loss/take-profit evaluation. Existing risk checks are still browser-driven while the user is online; this update does not turn them into guaranteed backend exits.
- A fully comprehensive provider circuit-breaker framework and provider health dashboard.
- Provider-level retry, rate-limit and failure handling has not been made uniform across every legacy route. Existing per-provider caches and error handling remain in place; this pass did not claim a complete Zod-equivalent response-validation layer.

Provider integration was intentionally not guessed where it could cause an unsafe quote implementation. In particular, current Jupiter documentation describes Swap API V2 and marks the older Metis Swap API V1 flow as deprecated; the old V1 quote endpoint must not be wired in as a pretend V2 indicative quote. PumpPortal documents free new-token/migration subscriptions separately from its metered trade-event stream. These integrations need their own isolated stages and tests before being enabled. citeturn842051search0turn586363search1turn842051search3turn842051search4

## 6. Database and configuration

No manual schema command is needed for the new market-snapshot table: the existing `init_db()` startup path creates it and applies the additive source-column migrations. Back up the production database before deployment as usual. Do not delete or recreate the database.

For local setup:

1. Use Python 3.10+ and create/activate a virtual environment.
2. Run `pip install -r requirements.txt` and `pip install -r requirements-dev.txt` for the test dependencies.
3. Copy `.env.example` to `.env` only if your shell/deployment platform loads environment files; this project does **not** currently load `.env` itself. Export the values or set them in the hosting dashboard.
4. Set a strong `SECRET_KEY`. Set `DATABASE_URL` for PostgreSQL, or leave it empty to use local SQLite. Add a server-side `DEXPAPRIKA_API_KEY` if one is available; never put provider keys in frontend JavaScript.
5. Run `python app.py` for local development, or use the included Gunicorn `Procfile` in deployment.
6. Run the focused suite using `pytest -q`.

## 7. Validation and environment limitations

The following checks were run successfully in the build environment after the edits:

- `python -m py_compile app.py`
- `node --check` on every `static/js/*.js` file
- Jinja template syntax parsing (see delivery validation)
- Python compilation of the new test module

The environment used to prepare this ZIP did not have Flask, Werkzeug or psycopg2 installed, and package installation/network access was unavailable. The nine new focused pytest cases were nevertheless executed successfully (9 passed) using a minimal Flask import shim; this exercises the tracker helpers, SQLite persistence/upsert behaviour, exact-pool checks, freshness logic and candle normalisation, but it does **not** exercise real Flask routing/session behaviour. The actual Flask test client, PostgreSQL integration and live provider requests could not be run here. A successful helper test suite is not evidence that the deployed application is bug-free.

## 8. Next safe implementation stage

Before expanding providers, deploy this incremental update to a staging instance using a database backup and verify the key acceptance flow: open a token with a valid selected pool, make a simulated buy, leave the app for at least five minutes while the backend remains awake, then revisit the portfolio/token page and inspect the displayed value, source and age. Confirm the tracker can reach that token's exact pool and that the market snapshot advances. Then implement provider integrations independently, beginning with validated GeckoTerminal/DexPaprika historical and stream contracts, followed by Jupiter V2 quote semantics and a precision-safe idempotent demo ledger.
