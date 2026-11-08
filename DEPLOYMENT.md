# GitHub and Render deployment

This repository remains the existing Flask/Jinja/vanilla JavaScript application. Render serves the frontend and API from the same origin. PostgreSQL stores account and demo-trading records; the local SQLite file is for development only.

## 1. Upload to a new GitHub repository

1. Extract the delivered project ZIP into a new folder and review the files.
2. Create an empty GitHub repository. Do not add a generated README if you want to push this project's files as-is.
3. In a terminal at the project root, run:

   ```sh
   git init
   git add .
   git status --short
   git commit -m "Prepare SOL demo terminal for Render"
   git branch -M main
   git remote add origin https://github.com/YOUR_ACCOUNT/YOUR_REPOSITORY.git
   git push -u origin main
   ```

Before `git add`, confirm `.env`, `secret.key`, database files, backups, and local build output are ignored. `.gitignore` excludes them, but check `git status` before committing. If a secret was ever committed, remove it from the repository history and rotate it; deleting the file in a later commit does not revoke it.

## 2. Files that must never be uploaded

Never commit `.env`, `.env.*` except `.env.example`, `secret.key`, API keys, passwords, provider tokens, database URLs, local `*.db`/`*.sqlite*` files, database backups, logs, `.venv`, `venv`, `node_modules`, `dist`, `build`, `work`, or generated `outputs`. Do not put production credentials in JavaScript, HTML, `render.yaml`, or this documentation. Keep only placeholder values in `.env.example`.

## 3. Create the Render Web Service

The repository root is the service root; leave **Root Directory** blank (or use `.`). The included `render.yaml` can be used as a Blueprint, or enter the same values manually:

| Render setting | Value |
|---|---|
| Runtime | Python 3 (`.python-version` pins `3.13.18`) |
| Build command | `pip install -r requirements.txt` |
| Start command | `gunicorn --worker-class gthread --workers 1 --threads 32 --timeout 120 --graceful-timeout 30 --bind 0.0.0.0:$PORT app:app` |
| Health check path | `/health` |
| Instance | Starter or higher for an always-on production service |
| Auto deploy | On, for the selected GitHub branch |

`render.yaml` also sets `PYTHON_VERSION=3.13.18` to match `.python-version`. If your existing service has its own `PYTHON_VERSION` environment variable, update it to `3.13.18`; an environment variable takes precedence over `.python-version`. If installation logs show wheel tags such as `cp314`, the build is running Python 3.14, so check the service root and that override before redeploying.

Render supplies `PORT`; do not hardcode it in the dashboard. The app binds to `0.0.0.0`. Flask-SocketIO is configured for its threaded mode and the Gunicorn command uses one worker plus `simple-websocket` support. It is capped at 32 threads to reduce memory pressure on a small instance; scale the instance before increasing that cap. Keep one worker: in-process tracker subscriptions and Socket.IO rooms are shared within that process. Multi-worker/multi-instance deployment needs sticky sessions and a shared message queue, which this single-instance version intentionally does not add.

## 4. Create and connect PostgreSQL

1. In Render, select **New → PostgreSQL** and create a database in the same region as the web service.
2. Choose a production-capable plan with backups appropriate for your use. Do not rely on a free database tier's expiry or backup policy for user records.
3. Copy the database's **Internal Database URL** into the web service's `DATABASE_URL` secret. Use the internal URL when service and database share a Render region.
4. Confirm the database and web service are in the same Render region. Avoid the External Database URL for the running web service; it adds a public network hop and is intended for clients outside Render.
5. The app checks the database during `/health`. If `APP_ENV=production` or Render's `RENDER` environment flag is present and `DATABASE_URL` is missing, startup fails instead of silently using ephemeral SQLite.
6. `init_db()` runs additive, idempotent schema creation/migrations as the process imports, before Gunicorn accepts requests. Existing rows are not dropped. Review [migrations/README.md](migrations/README.md) and take a database snapshot before deploying schema changes. The PostgreSQL scripts are [migrations/0001_position_market_tracking.sql](migrations/0001_position_market_tracking.sql) and [migrations/0002_pool_scoped_ath.sql](migrations/0002_pool_scoped_ath.sql).

## 5. Environment variables

Set these in **Render → Web Service → Environment**. Render's `DATABASE_URL` and `SECRET_KEY` entries should be private secrets.

| Variable | Required? | Purpose / value |
|---|---|---|
| `APP_ENV` | Yes on Render | Set to `production`; requires PostgreSQL and `SECRET_KEY`. |
| `PYTHON_VERSION` | Set by `render.yaml` | Pins Render to Python `3.13.18`, matching `.python-version`. For an existing service, check that its Environment value does not override this with another version. |
| `SECRET_KEY` | Yes | Long random cookie-signing secret. Generate with `openssl rand -hex 32` or a password manager. Never reuse a source-control value. |
| `DATABASE_URL` | Yes | Internal PostgreSQL connection URL from Render's database dashboard. |
| `SESSION_COOKIE_SECURE` | Yes on HTTPS | Set to `1` for Render HTTPS. |
| `SOCKETIO_ALLOWED_ORIGINS` | Recommended | Comma-separated exact origins, such as `https://your-service.onrender.com,https://your-domain.example`; no trailing paths. Same-origin is enforced when blank. |
| `DEXPAPRIKA_API_KEY` | Recommended for live position tracking | Free developer key from the [DexPaprika console](https://console.dexpaprika.com/). Backend uses the key for shared reserve SSE. Without it, the tracker uses exact-pool snapshot fallback and marks it as fallback/delayed. |
| `JUPITER_API_KEY` | Required for demo order quotes; optional for SOL/USD fallback | Create a key in the [Jupiter Developer Portal](https://developers.jup.ag/). The backend sends it only in the `x-api-key` header. Swap API V2 `/order` is called without a `taker`, so it returns a quote without an assembled transaction. Price API V3 can also be used as a checked, clearly labeled SOL/USD fallback. |
| `PORT` | Render supplies it | Local fallback is `5000`; do not set a fixed production port. |
| `LOG_LEVEL` | Optional | Defaults to `INFO`; application logs are emitted as JSON to standard output. |
| `FLASK_DEBUG` | Optional | Leave unset/false in production. |

DEX Screener is used without a key. GeckoTerminal's public API is also used for new-pool discovery and display-only token fallback when DEX Screener is unavailable; its data is cached and marked as fallback/stale by age. SOL/USD prefers a fresh exact DexPaprika pool observation, then uses Jupiter Price API V3 as a reference fallback with its block ID and receive time; it is labeled fallback and is not treated as a continuous stream. A stale selected-pool price does not hide a separately timestamped recent market cap, and it does not by itself prevent requesting a valid Jupiter indicative demo quote. The quote still requires matching mints/amounts, known decimals, a fresh SOL/USD reference, an open balance/position, and a Jupiter route. This version does not require a RugCheck account. PumpPortal discovery is not currently implemented. No provider key belongs in the browser bundle.

For local development, copy `.env.example` to `.env`, replace the placeholder `SECRET_KEY`, leave `DATABASE_URL` empty to use the ignored local SQLite file, and use `SESSION_COOKIE_SECURE=0`. `python-dotenv` loads `.env`; never copy production credentials into the local example file.

## 6. Exact commands

At the repository root:

```sh
# Render build command
pip install -r requirements.txt

# Render start command
gunicorn --worker-class gthread --workers 1 --threads 32 --timeout 120 --graceful-timeout 30 --bind 0.0.0.0:$PORT app:app
```

Local Windows development:

```powershell
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python app.py
```

Then open `http://127.0.0.1:5000`. The local development runner reads `PORT` too. Render production uses Gunicorn and its injected port.

## 7. Deploy and inspect logs

Push the selected branch to GitHub. Render automatically builds and deploys it when auto deploy is enabled. Open the service's **Events** page to follow build/deploy progress and **Logs** to inspect startup, database migrations, Socket.IO, and provider errors. `/health` returns `200` only when the configured database can answer `SELECT 1`.

For an existing Render service, check **Settings → Build & Deploy → Start Command** after connecting the repository. A dashboard-level command overrides the command in `render.yaml`; use the exact command below. In particular, `gunicorn app:app` starts Gunicorn's synchronous worker and does not select the threaded Socket.IO configuration used by this app.

```sh
gunicorn --worker-class gthread --workers 1 --threads 32 --timeout 120 --graceful-timeout 30 --bind 0.0.0.0:$PORT app:app
```

## 8. Test the live application

After deploy:

1. Open `https://YOUR_SERVICE.onrender.com/health`; expect `{"status":"ok","database":"ok"}`.
2. Create a demo account, note its starting demo SOL, and confirm that a token page loads or gracefully shows unavailable market data.
3. Request an indicative demo quote. Check that the UI says **Simulated Fill Price**, displays quote source/impact/expiry, and requires a second confirmation. No wallet prompt or chain transaction should appear.
4. Confirm a demo buy, then check demo balance, position, and trade history. Sell a portion and confirm only demo records/balance change.
5. Open browser developer tools → Network. Confirm a same-origin `/socket.io/` connection reaches `connected`, upgrades to WebSocket when available, and reconnects after a brief network interruption. Check that a position tick causes a portfolio refresh.
6. While holding a position, leave the site open in another tab or close it for several minutes, then return. Check the latest stored price, market cap, simulated position value and P&L alongside the actual source/status/age. This verifies the available provider feed for that token; it is not a guarantee that an upstream provider emitted a new tick during the interval.
7. Restart the Render service or deploy a no-op change; log back in and confirm the balance, positions and trade history remain. Render PostgreSQL stores this data; local SQLite is not used in production.

## 9. Updating the live service

Commit and push changes to the connected branch. Render builds the new commit and swaps it in only after a successful build/deploy. Review **Events** and **Logs** after each deploy; if a database migration or health check fails, fix the cause and push a new commit. Take a PostgreSQL backup before a release that changes schema or trade accounting.

## 10. Common errors

| Symptom | Fix |
|---|---|
| Startup says `DATABASE_URL must point to persistent PostgreSQL` | Set the web service's `DATABASE_URL` to the Render PostgreSQL Internal Database URL; confirm service and database use the same region. |
| Startup says `SECRET_KEY must be configured` | Set a long random `SECRET_KEY` in Render's private environment settings, then redeploy. |
| `/health` returns `503` | Check DB status, URL/credentials, network region and logs. A bad DB is a failed readiness check, not a reason to switch to local SQLite. |
| `ModuleNotFoundError` during build/start | Check that `requirements.txt` is at the repository root and the build command completed successfully. |
| Render reports port/bind failure | Keep the supplied start command; it binds `0.0.0.0:$PORT`. Do not set a constant port in production. |
| Logs show `Using worker: sync` or Render is running `gunicorn app:app` | Update the service's dashboard Start Command to the exact `gthread` command in section 2, then redeploy. The repository's `render.yaml` does not override a command manually configured in the service dashboard. |
| Discover is blank on first load, or the token list takes a while to appear | The first discovery scan runs in the background. Check `/api/trending` headers `X-Feed-Warming`, `X-Feed-Source`, `X-Feed-Data-Age`, and `Retry-After`. If DEX Screener is rate-limited, the backend tries GeckoTerminal's cached new-pools feed. The browser keeps the last usable list while refresh runs and follows `Retry-After` instead of repeatedly asking during the provider cooldown. |
| DexPaprika reports `monthly request allowance is exhausted` or HTTP 402 | This is a spent credit allowance, not a short rate-limit window. Check usage for the configured key at the [DexPaprika console](https://console.dexpaprika.com/). Do not repeatedly retry or assume a second key on the same account restores credits. The app now uses a labeled DEX Screener snapshot for display and disables demo orders that lack a valid indicative quote. |
| Build log shows `cp314` wheels despite `.python-version` | `cp314` means the build is running Python 3.14. Set the service's `PYTHON_VERSION` environment variable to `3.13.18`, confirm the repository root contains `.python-version`, and check Render's Root Directory. The environment variable takes precedence over `.python-version`. |
| `DexPaprika request rate limit reached` / HTTP 429 | The app reached DexPaprika's upstream request limit. The updated code pauses requests after a 429 and backs off background refreshes; old positions without a saved pool are backfilled one at a time using the cached DEX Screener pool list. Confirm the server-side `DEXPAPRIKA_API_KEY` is the intended key, avoid multiple service instances, and let the provider's rate window reset. Market values may temporarily use a labeled fallback or show stale/unavailable. |
| PostgreSQL logs show `SSL SYSCALL error`, `bad record mac`, or `/api/me`/`api/portfolio` 503 | These indicate a dropped or unhealthy database connection; the app retries a connection and returns a temporary 503 if both attempts fail. Check the Render Postgres Events page and database metrics at the same timestamp. Confirm `DATABASE_URL` is the database's **Internal Database URL** and the web service and database share a region. If the internal URL is already in use, check whether Postgres restarted, reached its connection limit, or was otherwise unhealthy. The account UI retries briefly; records remain in PostgreSQL. |
| Gunicorn worker is killed / logs say `SIGKILL` | Check the web service's **Metrics** memory and CPU graphs and its Events page at the exact timestamp. Keep the supplied one-worker, 32-thread command. If memory was at the plan limit, reduce traffic or move to a larger instance; `SIGKILL` alone does not prove an application bug. |
| `Legacy pool lookup deferred` | A persisted position from an older version had no pool address. The app now retries pool resolution gradually; it may be deferred while a pool is not indexed or a provider is throttling. That position remains persisted, but price tracking may be unavailable until a pool resolves. |
| Socket.IO returns a CORS/400 error | Set `SOCKETIO_ALLOWED_ORIGINS` to the exact HTTPS origin(s), with comma separators and no paths, then redeploy. Do not use `*` for authenticated sessions. |
| Socket connects but no live position ticks arrive | Confirm `DEXPAPRIKA_API_KEY` is set, the token's selected pool is indexed, and the browser and service are connected. Provider reserve events arrive only when that pool has activity; fallback snapshots are labeled separately. |
| A demo quote is unavailable or rate-limited | Wait and retry, check Jupiter status/key, and confirm the token has decimals and an available route. Confirmation stays disabled when there is no valid quote. |
| DEX Screener returns HTTP 429 and a token page shows delayed data | The upstream service throttled the backend. The app retains a recent exact-pool market snapshot with its fetch age, then labels it stale when old; the pool-price status is tracked separately. Jupiter may still return an independent indicative demo quote, which must pass its own validations. A display fallback is never treated as a demo fill quote. |
| Demo quote says `Jupiter Swap API key is missing` or `Jupiter rejected JUPITER_API_KEY` | Add or correct `JUPITER_API_KEY` under Render → Web Service → Environment, then redeploy. The `/swap/v2/order` endpoint requires the key. The app never puts it in browser code. |
| Jupiter says there is no usable route for this token or amount | Jupiter may not quote that token/size, or the order may be below its current minimum. Try a supported token or a larger amount. The app displays the provider's quote failure and does not invent output or execute a transaction. |
| SOL/USD says unavailable | The service needs DexPaprika or Jupiter Price V3 to return a valid reference. Check the Render provider logs and `JUPITER_API_KEY`; Price V3 omits tokens when it cannot establish a reliable price. A DexPaprika observation older than 30 seconds is rejected for accounting. |
| ATH shows `N/A` or `Pool-history ATH unavailable` | The ATH card displays GeckoTerminal daily OHLC history only when valid candles for the selected pool are available. It separately lists the highest price this app has observed for that pool and when tracking began. Partial history is marked and is not called lifetime ATH. |
| ATH card still says `Indexed pool ATH` after deploying an update | The browser may have cached an older token script. Hard-refresh the page (Ctrl+F5) once. New builds also change the token script and service-worker cache versions to invalidate old copies. |
| New deploy signs users out | Confirm `SECRET_KEY` is persistent and unchanged between deploys. |
| Old local user data is missing in Render | Local SQLite is ignored and never uploaded. Render uses a separate PostgreSQL database; import data only through a deliberately reviewed migration. |

This project remains a real-token market-data simulator. Demo trades update simulated records only; it does not sign, submit, or execute Solana transactions.
