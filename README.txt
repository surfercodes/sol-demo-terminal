SOL DEMO TERMINAL

LOCAL RUN (Windows / PyCharm)
  python -m venv .venv
  .venv\Scripts\activate
  pip install -r requirements.txt
  python app.py
Open http://127.0.0.1:5000

WHAT'S NEW IN STAGE 11
- Pro candlestick chart is now the default; Live DexScreener embed remains available as a fallback.
- Chart timeframe controls and trade markers remain available in Pro mode.
- Every successful sell creates a downloadable PNG PNL receipt. Every sell is permanently recorded and has a PNL card button in Portfolio trade history; use Load older trades to reach the full history.
- Header activity bell shows recent community buys and sells and updates automatically.
- Added subtle motion, button feedback, card hover states, and reduced-motion support.
- Reduced high-frequency polling and enabled browser caching for static assets.

CLOUD HOSTING / 24-7 NOTES
- Deploy this folder as a Python web service. The included Procfile runs Gunicorn.
- Install dependencies from requirements.txt. Set a long random SECRET_KEY environment variable in the host dashboard.
- IMPORTANT: SQLite stores accounts and trades in sol_demo.db beside app.py. Choose a host with a persistent disk/volume and mount it at the project directory, or migrate the database to managed PostgreSQL before using an ephemeral/serverless host. Without persistent storage, accounts and trades can disappear on redeploy/restart.
- Keep one Gunicorn worker while using the current in-process price cache and SQLite setup. Multiple workers have separate caches and can cause unnecessary external API calls. Set SESSION_COOKIE_SECURE=1 when the site is served over HTTPS; leave it unset for local HTTP development.
- Set the service start command to: gunicorn --workers 1 --threads 8 --timeout 120 app:app
- Add HTTPS at the host/proxy. Do not expose the Flask development server for production.
- The app depends on third-party market-data APIs and a browser chart CDN; 24/7 hosting does not guarantee those external services are always available.

This is a demo trading simulator. It does not execute real blockchain trades or hold real funds.


STAGE 11.1 NOTES
- Portfolio history is paginated; older trades remain available, and every SELL row has its own PNL card download.
- PNL receipts include realized SOL PNL, ROI, estimated USD PNL, sold token amount, exit value/price, and entry/exit market caps when available.
- SQLite uses WAL mode and a longer busy timeout for better reliability with concurrent requests.
- Static asset query versions are bumped so browsers fetch the updated CSS and JavaScript.

BEFORE GOING LIVE
- Set SECRET_KEY to a long random value in your cloud host environment variables.
- Set SESSION_COOKIE_SECURE=1 when HTTPS is enabled.
- Use a persistent disk for the project directory because the SQLite database is stored beside app.py.
- This is still a demo simulator: it does not send real Solana transactions and the displayed prices depend on third-party data providers.


STAGE 12 HOTFIX / TERMINAL REFRESH
- Fixed local SQLite trade execution: SQLite does not support PostgreSQL's FOR UPDATE clause. The row lock is now only used on PostgreSQL.
- Unexpected trade errors are logged server-side and returned as a clear JSON error instead of an opaque HTML 500 page.
- Bumped static asset versions so browsers fetch the new chart and trade UI code.
- Refreshed the trade panel and added a clear BUY FILLED / SELL FILLED chart animation with an amount, SOL value, and particle burst.
- Browser candle-history cache now lasts 60 seconds for faster repeat visits.

This remains a paper-trading simulator only.
