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
- Set the service start command to: gunicorn --worker-class gthread --workers 1 --threads 8 --timeout 120 --graceful-timeout 30 app:app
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

STAGE 14 — MOBILE-FIRST TOKEN WORKSPACE & PNL PREVIEW
- Reworked the token page layout for a clearer desktop split: market/chart information on the left, dedicated trade controls on the right.
- Moved the open-position card under the chart/market column so it cannot crowd or cover the BUY/SELL controls.
- Added a compact live token snapshot row for market cap, liquidity, 24h volume, and 24h change.
- Refined the mobile token page with a responsive chart, tighter coin metrics, position summary, Stats/Info tabs, and a safe-area-aware fixed Buy/Sell/quick-buy bar with a slide-up trade sheet.
- Sell receipts now open a redesigned P&L preview. The user can close it or explicitly choose “Download PNG”; a sell no longer downloads a file automatically.
- Updated static asset versions to force browsers to load the new interface.
- Added entrance, modal, sheet, and feedback animations while respecting reduced-motion preferences.


STAGE 13 DEPLOYMENT NOTES
- The app supports SQLite for local testing and PostgreSQL when DATABASE_URL is present.
- For Render + Supabase, set DATABASE_URL to the Supabase Transaction Pooler URI, SECRET_KEY to a long random secret, and SESSION_COOKIE_SECURE=1. Do not commit credentials or .env files.
- The PostgreSQL tables are initialized by the app when it starts. Supabase is the persistent data store; Render's ephemeral filesystem is not used for production account/trade persistence when DATABASE_URL is configured.

STAGE 15 — SCROLL & FINISHING POLISH
- Added one-time reveal motion as content enters the viewport.
- Added a subtle scroll progress indicator and refined sticky header state.
- Smoothed touch scrolling and horizontal card rails.
- Added consistent keyboard focus feedback and restrained hover polish.
- Honors prefers-reduced-motion accessibility settings.


STAGE 16 — MOTION & NAVIGATION PEAK POLISH
- Expanded viewport reveal choreography with restrained staggered motion for sections, token metrics, cards, trade panels and list rows.
- Added scroll-aware header compaction and scroll direction state without hiding navigation.
- Enhanced the page progress indicator and added a floating, safe-area-aware Back to Top control.
- Added progressive same-origin cross-page view transitions where supported by the browser.
- Refined desktop and mobile navigation feedback, including tap response and active-state indicators.
- Added subtle hero-glow parallax, horizontal rail scroll polish, and more consistent interaction transitions.
- All motion respects prefers-reduced-motion; the app remains fully usable without animation support.
- Bumped static asset versions to prevent stale CSS/JavaScript from being reused by browsers.


STAGE 17 — DEXSCREENER SYNC, RISK CONTROLS & PREMIUM MOTION
- Token quote data now comes from DexScreener's current Solana token-pairs endpoint. The token header, market-cap/liquidity snapshot, chart selection, and simulated trade fill all use the same selected pool. Every simulated order requests a fresh server-side quote; browser prices are never trusted for execution.
- Market cap uses DexScreener's reported marketCap field only. FDV is kept separate and is never substituted for market cap. Missing market cap or liquidity is shown as unavailable; the app no longer fabricates liquidity estimates. Buys are capped using reported pool liquidity.
- The DexScreener Live chart is now the default. Optional Pro candles show USD-per-token candles from indexed history and receive live quote ticks from DexScreener; the Pro chart no longer scales price into a locally inferred market-cap number.
- The quote value flashes green or red when DexScreener reports a price/market-cap move. Stale quotes are identified, and simulated trading is paused when the upstream quote is too old. A successful trade immediately paints the same quote used for its fill.
- ATH is explicitly labeled as an indexed selected-pool high. It combines indexed pool candle history with prices observed by this app; completeness is indicated in the UI. Estimated ATH market cap is labeled as an estimate because historical circulating supply is not provided by the quote endpoint. Old one-page ATH values are not reused.
- Open simulated positions now support percentage-based stop loss and take profit. When a level is crossed, the whole paper position is closed against the current DexScreener quote and recorded in the trade history with a STOP LOSS or TAKE PROFIT reason. The browser checks about every 10 seconds while the user is signed in and the app tab is visible; this is not a server-side background guarantee.
- Account resets are limited to two in any rolling seven-day period. The reset history is stored separately from positions/trades, so clearing a portfolio does not restore reset allowance. The settings page shows remaining resets and the next availability estimate.
- Token back buttons now return to the same-origin previous page when available. Search suggestions have loading, focus, and staggered entrance motion. A new visual layer adds restrained glass surfaces, spring-like interaction feedback, quote glow, and refined responsive controls while honoring reduced-motion preferences.
- Static asset versions are bumped to Stage 17. Existing account, trade, reward, and PostgreSQL/SQLite schemas are migrated additively; no database is intentionally wiped by this code update.

IMPORTANT LIMITATIONS
- This remains a simulated paper-trading site. No real wallet, blockchain transaction, or withdrawal is involved.
- Stop-loss/take-profit checks run only while a user is signed in with the app open and the tab visible. Browser suspension, network outages, Render sleep, or third-party API delays can delay a simulated exit; do not treat these as guaranteed broker orders.
- DexScreener can omit market cap or pool liquidity for some pairs. In those cases the app shows N/A and may block simulated buys rather than invent a number.
- Pool ATH data depends on GeckoTerminal's indexed history for the selected pool and may be incomplete for newly created or unindexed pools.


STAGE 18 — MARKET DATA PROVENANCE & ATH POLISH
- DexScreener remains the primary live quote, MC, FDV and liquidity feed. The app uses its documented Solana token-pairs endpoint and selects the deepest reported pool.
- If DexScreener has no liquidity value for that pool, GeckoTerminal pool reserve is queried as a cached fallback; missing values remain N/A rather than being fabricated.
- GeckoTerminal indexed daily OHLCV is used for selected-pool ATH. A 1,000-candle scan is used to respect the public API's caching/rate limits; older pools are marked partial, not falsely described as complete. Prices observed by the app are retained as a lower-bound high.
- ATH tile glows when a verified indexed high is within 1%, and pulses more strongly within 0.25%.
- Live quote, market cap and simulated buy fills continue to use the same DexScreener snapshot source. Pro candles remain a separate historical chart source only.

STAGE 19 — COMMUNITY, PROFILES & MOBILE APP EXPERIENCE
- Added editable public trader profiles with display name, bio and cropped/resized avatar upload. Profiles show public demo portfolio value, realised/unrealised P&L, win rate, open positions, recent closed trades and a 30-day realised performance curve. No follow/follower system is included.
- Added public trade replay pages for recorded closed demo trades. Replay visualises the recorded entry/exit fill and P&L; it is explicitly not presented as tick-by-tick historical market playback. Legacy trades without stored entry prices estimate entry from recorded P&L percentage and are labelled as estimated.
- Replaced the leaderboard experience with daily, rolling seven-day and all-time performance tabs, retaining the previous reward-history tab. Rankings link to public trader profiles through the shared profile experience.
- Added traction alert snapshots based on changes in DexScreener five-minute volume and buy/sell activity. Alerts require measured growth and a minimum activity threshold, are deduplicated for 15 minutes per token, and are surfaced in the in-app activity centre. These are heuristic signals, not recommendations or guarantees.
- Added the mobile installable PWA shell: manifest, app icons, standalone display mode, Android install prompt and iOS Add to Home Screen guidance. The service worker caches static assets only; account pages, API responses, balances, prices and trade actions remain network-only.
- Added a responsive mobile layout pass for the home/start hero, profile, profile editor, replay, navigation, notification panel and modal sizing, including safe-area spacing and reduced-motion support.
- Existing watchlist support is retained. The home page continues to render the user's saved watchlist.
- Database changes are additive for SQLite and PostgreSQL. Existing account, positions, trades, rewards, reset history and ATH data are not intentionally deleted.

STAGE 19 LIMITATIONS / NOTES
- Traction alerts are generated when the shared trending feed is refreshed by visitors; the app does not run a dedicated always-on background scanner. Alert detection therefore depends on site traffic and third-party market-data availability.
- PWA installation is available on supported mobile browsers. iOS users must use Safari's Share → Add to Home Screen flow. This is not an APK or Play Store release.
- The PWA service worker does not cache dynamic pages or API data, so live quotes, login, trading and leaderboard require connectivity.
- Public profiles expose demo balances, open positions and demo trade statistics to other visitors, as requested. Users should avoid putting private information in their profile bio.
- Public trade replay is a visual recap of stored fills, not a historical candle/tick reconstruction.
- This remains a demo simulator only. No real Solana transactions, wallet custody or withdrawals are involved.


STAGE 20 — RESPONSIVE VISUAL REFRESH
- Added a unified, restrained glass-and-ink visual system across the terminal, with softer surfaces, clearer contrast, consistent controls and Apple-inspired spring motion.
- Reworked mobile navigation, spacing, cards, forms and page headers while retaining the existing routes and interactions.
- Refined the token workspace for phones: sticky compact token header, readable two-column market metrics, a full-width chart, clearer chart controls, dedicated Stats and Info tabs, wrapped contract details, and a safe-area-aware Buy/Sell action bar with the existing trade sheet.
- Restyled the trader profile around the trader identity and made earned achievements a collectible badge set with milestone, pro and legend finishes, a live badge count, and a separate community badge treatment.
- Added profile and badge entrance motion; reduced-motion preferences remain respected.
- Added featured badge icons beside the public profile avatar and a streak emblem that shifts from neutral to brighter tier colors as consecutive active days build.
- Animated global, home and discovery search focus/suggestions with spring-led transitions.
- Trade replay now compares the two recorded fills directly, labels that comparison clearly, handles missing P&L/price values without inventing zeroes, animates its replay button, and safely returns to the same-origin page when possible.
- Updated the PWA shell cache and theme colors so installed mobile versions can load the refreshed stylesheet.
- Market discovery now returns immediately from the page request and refreshes external feeds in the background; independent discovery feeds run concurrently, token quotes use stale-while-refresh display data, and the UI retries briefly while a cold feed warms.
- Existing account, trading, portfolio, risk controls, rewards, leaderboard, profile, replay, community, and PWA behaviors remain in the project.


Stage 19.1 community additions
- Performance leaderboard pays only the top 5 positions at UTC daily settlement: 1st 0.80, 2nd 0.50, 3rd 0.35, 4th 0.20, 5th 0.15 demo SOL (2.00 demo SOL total per day). Eligibility requires at least 0.01 demo SOL realised daily profit.
- Separate community leaderboard ranks earned achievements, social-task badges, active-day streaks and active time.
- Achievement unlocks and completed community tasks are stored server-side in achievement_unlocks and community_tasks.
- Social tasks are user-confirmed for X follow and Telegram join because the external services do not expose a reliable public verification endpoint. Share badge is awarded after native share resolves or a link-copy fallback succeeds.
- Profile themes unlock through achievements; users can equip only themes they have unlocked.
- Reward celebrations are marked seen server-side once and auto-close in the browser after nine seconds.
- Active time is counted by visible-page heartbeats; browser tab suspension pauses counting.
- The original Stage 19.1 embedded chart used token-price mode. Stage 19.3 supersedes that setting with embedded market-cap candlesticks.

STAGE 19.2 — DAILY REWARD CAP
- Daily performance rewards are limited to the top five eligible traders: 1st 0.80, 2nd 0.50, 3rd 0.35, 4th 0.20 and 5th 0.15 demo SOL (2.00 total per UTC day).
- The daily leaderboard keeps the wider eligible ranking visible, but only positions 1–5 display and receive a reward.
- Previously recorded reward payouts remain unchanged; the new schedule applies to future settlements after this update.


STAGE 19.3 — MARKET-CAP EMBEDDED CHART SYNC
- The default token-page chart remains the native DexScreener embedded chart, forced to market-cap mode and candlestick style. The default interval remains 1 minute.
- Saved DexScreener chart preferences are ignored for the embed so they cannot silently switch the page back to price mode or line style.
- The chart pair is the same deepest selected Solana pool used by the server quote. The open-position panel refreshes from the same DexScreener token snapshot, so current MC, token price and unrealised P&L move from one quote source.
- The token page checks for a newer position quote more frequently (about every 1.8 seconds), while the shared server cache remains 2.2 seconds to avoid excessive calls against DexScreener's 300-requests/minute token-pairs API limit. The embedded DexScreener chart controls its own internal update cadence; this app cannot force its iframe to publish candles faster than DexScreener does.
- Removed the unsupported 1-second option from the embedded chart controls. Other chart intervals remain selectable; 1 minute is selected by default. The optional Pro chart is explicitly labelled as price candles, not MC candles.


STAGE 19.3 — MOBILE FIT PASS
- Reworked token-page mobile metrics into a 2×2 grid so market cap, liquidity, volume and change remain readable on narrow screens.
- Kept the DexScreener market-cap candlestick embed full-width and responsive, with the default 1-minute interval unchanged.
- Put Live MC / Pro price-candle mode on its own row and kept all five timeframe buttons visible without horizontal clipping.
- Tightened position-card and contract/info wrapping for narrow phones, reduced-width devices and landscape orientation.
- Improved mobile search, settings cards, leaderboard tabs and profile section wrapping.
- Bumped static asset URLs and the service-worker shell cache to prevent stale mobile CSS/JS from being reused.

STAGE 21 — NAV, REPLAY AND PROFILE POLISH
- Fixed oversized account photos by constraining the header avatar to a compact 30px circle on desktop and mobile; the phone header now uses a compact two-row layout.
- Restyled the mobile bottom navigation as a safe-area-aware frosted dock with a spring selection state, and softened scroll reveals.
- Trade replay now plots the recorded entry and exit prices on a responsive price chart. It does not invent missing intratrade ticks.
- Added visible copy confirmation motion and distinct buy-fill and sell-fill success animations.
- Closed sells now open a previewable P&L image card with Copy screenshot and Download PNG actions; older portfolio sell rows use the same card.
- Traction alert rows and their pop-up notifications open the matching token page. The reward auto-claim setting now shows saved state immediately and rolls back if saving fails.
- Refined leaderboard ranking, prize, reset, and top-three visual hierarchy; added profile stat icons, an honest empty performance chart, and an online avatar ring.
- Added narrow-screen wrapping safeguards for replay, ranking rows, and profile content.

STAGE 22 — POSITION REPLAY, UNLOCK NOTICES AND ROUTE MOTION
- Replay now reconstructs the full position from its first recorded buy through each partial sale to the final exit, with amount and share-of-open-position callouts at each fill.
- Added a user/token/id trade-history index so replay can locate a position cycle quickly, plus a visible retry when a replay request times out.
- Replay loads historical pool OHLC candles asynchronously when available. If history is missing or incomplete, it labels the coverage and uses the exact saved fills without fabricating candles.
- Newly earned achievements and community badges now show a one-time in-app toast; already-collected badges do not repeat the notice.
- Added a compact same-origin route loading transition and made buy/sell fill animation timings slightly quicker.
- The daily leaderboard winner celebration already appeared once on the first app open after settlement and auto-closed after nine seconds; that behavior is retained.
- The mobile scroll progress, direction-aware navigation and section reveals remain enabled, with reduced-motion preferences respected.

STAGE 22 — LIVE MARKET-CAP CONSISTENCY, COMMUNITY PULSE & PROFILE COSMETICS
- Token cards and portfolio position cards now have a batched market-cap-only refresh. Requests are limited to the provider's documented batch size, refresh on a short interval, and preserve the last verified value when a provider temporarily omits market cap.
- The manual token-page refresh control updates only market-cap fields; it does not replace the full token quote or mutate price, volume, chart or trade controls.
- Market-cap selection follows the same deepest-pool rule used by the token page and simulated fills. DexScreener remains the primary quote source. GeckoTerminal token market cap is used only when DexScreener does not report market cap; FDV is kept separate and is never substituted for market cap. The GeckoTerminal fallback is cached and globally rate-spaced.
- GeckoTerminal remains the fallback for selected-pool liquidity when DexScreener omits it and the indexed OHLCV source for the selected-pool ATH. Missing or unavailable provider values remain unavailable instead of being fabricated.
- A token community panel lists public demo accounts with an open simulated position and accounts that explicitly opt into watching the token. It shows online/last-seen state and clearly labels activity as self-reported demo-account activity, not a trading signal.
- Added a market-cap refresh control, clickable achievement detail popups, four additional milestones and four earned profile themes. Loss-related badge copy makes clear that negative demo outcomes are not goals to repeat.
- Public profiles now show last-seen information, and the shared header displays the count of accounts active within the app's online heartbeat window.
- The new community, refresh, profile and achievement UI has phone-specific layouts, larger touch targets, stacked mobile panels and reduced-motion support.

STAGE 22 LIMITATIONS / DATA NOTES
- This is still a paper-trading demo. It does not connect wallets, broadcast blockchain transactions, or handle real funds.
- DexScreener and GeckoTerminal can omit or delay market-cap and liquidity fields, particularly for very new or thinly indexed pools. When neither source reports market cap, the UI shows the last verified value or N/A; FDV is not used as a substitute.
- GeckoTerminal's public API is rate-limited, so fallback token data is cached and requests are spaced. Updates may therefore be slower than DexScreener's primary quote.
- Pump.fun's developer API requires an approved organisation and a server-side API key; it is not treated as an unrestricted public market-data endpoint. GMGN's general data API is not exposed as an unrestricted public API in its official FAQ. This build avoids undocumented scraping and does not embed private API credentials.
- Community holdings and interest are based only on accounts in this demo app. They do not represent on-chain holder counts or wallet ownership.

STAGE 23 — DATABASE POOL, REWARD WORKER & UNLOCK DELIVERY HOTFIX
- Replaced psycopg2's internal threaded pool with a bounded queue/semaphore pool. New PostgreSQL sockets are opened outside shared locks, idle TLS connections are health-checked on checkout, stale/broken connections are discarded, and pool-slot waits are bounded.
- PostgreSQL connections are restored to an idle transaction state before autocommit changes, avoiding the set_session-inside-transaction startup failure.
- Daily reward settlement no longer runs in Flask's before-request hook. It runs from the background cache-warming loop and is guarded against overlapping settlement attempts, so token/API requests do not wait on payout settlement.
- Achievement notices now remain pending until the browser closes the corresponding popup and acknowledges it. Failed/missed acknowledgements are retried on a later page load.
- A one-time database migration requeues existing achievement unlocks for every account so previously missed achievement popups can be shown again. Existing unlock rows, users, trades and balances are preserved.
- Kryptoing Prestige is granted idempotently after all three About-page tasks have been recorded. Accounts that had already recorded all three tasks but missed the theme grant receive it automatically when they next load About or Profile Edit.
- About page now states the three-task requirement explicitly and displays the Prestige unlock notice.
- Procfile explicitly uses Gunicorn's gthread worker with one worker and eight threads. A custom Render Start Command overrides Procfile, so use the matching command in the dashboard if one is set.


STAGE 24 — ATLAS PARTNER QUEST, THEME AWARDS & DEMO TIPPING
- Added the Atlas partner quest immediately after Support the builder on About. The task links to the supplied Atlas Discord invite and is user-confirmed; the application does not claim to verify Discord membership through Discord's API.
- Added the Atlas Blue premium profile theme. It is unlocked by recording the Atlas Discord task and is automatically granted to the existing owner usernames Kryptoing and AtlasMarketLabs. Kryptoing Prestige remains a separate theme that requires all three Support the builder tasks.
- Clicking a locked Prestige or Atlas Blue theme in Edit Profile takes the user to that theme's corresponding About-page task section. Successful completion of the final required task shows a congratulatory theme-acquired modal with a direct link to Edit Profile.
- Added a second one-time achievement-popup retry migration, so accounts that already ran the Stage 23 retry migration also receive any still-unseen historical achievement popups again after this update.
- Added a periodic, responsive parachute gift drop on the home page. Selecting it opens the Atlas partner quest. Reduced-motion preferences are respected.
- Added simulated demo-SOL tipping from username search results and public profile pages. A tip atomically debits the sender's available cash and credits the recipient, writes paired sent/received portfolio-history rows, rejects self-tips and insufficient balances, and uses an idempotency key to prevent duplicate debits on request retries. This never connects a wallet or transfers real SOL.
- Custom balance resets are disabled. An account reset clears that account's positions, recorded portfolio transactions (including its own tip history) and reward history, then restores exactly 1 demo SOL. It preserves account identity, profile, earned themes, community tasks and achievement unlocks. A reset does not reverse demo SOL already credited to another account. The existing two-resets-per-rolling-seven-day limit remains.
- Added responsive styles for Atlas Blue, partner quest cards, award modals, tip dialogs, search tip buttons, portfolio tip rows and the parachute drop. Updated static asset and service-worker cache versions.

STAGE 24 TEST NOTES / LIMITATIONS
- Python syntax compilation, JavaScript syntax checks and Jinja template parsing passed in the build environment.
- Full Flask test-client and live Render/PostgreSQL integration tests could not be run in this environment because Flask and psycopg2 are not installed here and package installation is unavailable. Deploy to a staging service or verify against Render after pushing; do not reset or replace the production database.

INCOMING DEMO-SOL TIP NOTIFICATIONS
-----------------------------------
Incoming tips now create a durable notification in the same database transaction
as the recipient's tip_received portfolio record. When the recipient logs in,
the shared frontend fetches pending notices, refreshes the displayed demo-SOL
balance, and shows a blue incoming-tip popup with the sender and amount. The
notice stays pending until the recipient closes it or chooses Check my balance;
failed acknowledgements are retried, and already-recorded incoming tips are
backfilled into the notification queue at startup. The notification API is
session-protected and only allows the receiving account to acknowledge its own
notice. No real SOL or wallet funds are transferred.


CURRENT MARKET-DATA PROVIDER (LATEST UPDATE)
The latest market-data update supersedes older historical notes above that describe DexScreener as the quote provider. DexPaprika supplies selected-pool prices and the existing simulated trade quote path. The persistent position tracker now also queries DEX Screener's token-pairs endpoint for a market-cap value, liquidity and volume, but it accepts these metrics only when the response matches the exact selected Solana pool and mint. This enrichment currently runs for tokens with open demo positions; it is not yet a universal market-data layer for every token/discovery row. If market cap is absent, MC remains unavailable and FDV is shown separately, never substituted for MC. Simulated buy/sell quotes still use a fresh DexPaprika read for the exact selected pool. The app does not execute blockchain transactions. Provider freshness is displayed from the source timestamp; local refresh intervals do not guarantee new upstream data. See MARKET_DATA_PROVIDER_UPDATE.txt and IMPLEMENTATION_AUDIT.md for the current scope and remaining provider work.


STAGE 20 — MARKET-DATA LOG HOTFIX
- Prevented the token Community endpoint from crashing when the market-data provider has no usable quote. Holder/community information remains available and valuations show unavailable until a current quote exists.
- Added Render-side traceback logging for failed background token/SOL market-data refreshes. Previously, provider exceptions were swallowed, so token pages could keep returning HTTP 202 without exposing the cause in logs.
- The token trade controls now remain disabled until a verified exact-pool quote and SOL reference are available; the client also guards the submit path so a missing pool cannot generate a doomed order request. The server-side quote checks remain authoritative.
- Updated provider notes to reflect the current DexPaprika Free-tier limit: up to 60 seconds of price delay and possible one-hour delay before new pools appear in search. The app retains its stricter 30-second paper-order cutoff.

This remains a paper-trading simulator only. No real funds or blockchain transactions are involved.


STAGE 25 — PERSISTENT OPEN-POSITION MARKET SNAPSHOTS (8 NOV 2026)
- Audited the supplied Flask/Jinja/vanilla-JavaScript application before editing. Kept the current architecture, Python backend, templates, existing demo ledger and working account/profile/reward/community features. No React/TypeScript or Node rewrite was attempted.
- Added a persistent market_snapshots table and additive schema setup for SQLite/PostgreSQL. A backend daemon now tracks distinct mints with open demo positions independently of token-page/browser visibility, sharing each mint observation across accounts.
- The tracker refreshes up to four unique mint/pool observations per cycle, then sleeps 15 seconds (plus provider request time), validates the exact DexPaprika pool and provider timestamp, and protects stored data from older source timestamps. This is bounded scheduling, not a guarantee of provider freshness; large open-position sets may take multiple cycles.
- A successful simulated trade pins the market snapshot to the exact selected pool used for its fill within the same database transaction. The selected pool snapshot is retained after closing so later page views do not silently jump to another pool; the tracker only polls mints with active positions. The next tracker cycle obtains exact-pool DEX Screener market metrics. DEX Screener values are accepted only for the same Solana pair and mint; market cap remains null when absent and FDV remains separately labelled.
- `/api/holding` and portfolio responses now include persisted quote provenance and freshness. Returning to a token tab reloads the stored position snapshot; the existing portfolio refresh continues. Portfolio cards now show average entry price, latest available price, market cap or explicitly labelled FDV, P&L and source/time age.
- Added 1-day GeckoTerminal candles; candle data is validated, sorted and deduplicated. Existing estimated candles remain explicitly described as local estimates, not verified trade history.
- Added `.env.example`, `requirements-dev.txt`, `IMPLEMENTATION_AUDIT.md`, focused tests and the `SOL_DEMO_DISABLE_BACKGROUND=1` test/import switch. Bumped changed static asset/service-worker versions.

STAGE 25 LIMITATIONS
- This pass does not add DexPaprika SSE, Jupiter Price V3, Jupiter Swap API V2 quotes, Socket.IO, PumpPortal, RugCheck, a new ATH ledger, full provider failover or precision-safe/idempotent demo orders. Existing demo trade fills continue to use the app's verified exact-pool DexPaprika quote path and existing numeric database fields.
- The app remains Flask with Jinja and vanilla JavaScript. The current single-worker Gunicorn configuration is required for one in-process tracker; adding workers/instances requires distributed coordination.
- GeckoTerminal remains the Pro historical-candle provider. Estimated candle creation continues only while the page's quote updates are running; historical provider confirmation/replacement is not implemented.
- The nine focused pytest helper/database cases passed under a minimal Flask import shim. This does not exercise the real Flask test client or sessions. Flask/Werkzeug/psycopg2 and package installation/network access were unavailable, so real route, PostgreSQL and live provider integration tests could not be run. Python compilation, Jinja template parsing and Node syntax checks passed; a staging deployment and provider/database integration test is still required.


Incremental market-tracking scope and limitations
------------------------------------------------
This update adds a persistent backend market snapshot for tokens with open demo positions. It does not yet persist every pool for each token; it pins one scored/selected pool so the token page and position tracker remain consistent. The market-cap/liquidity/volume enrichment is currently for held tokens, not a universal market-data layer across every discovery row and token header. The existing discovery sections remain in place: PumpPortal new-token/migration feeds, a separate Boosted section, and a fully independent organic trending score are not part of this incremental update. See IMPLEMENTATION_AUDIT.md for the complete list of implemented items, test scope, and remaining work.
