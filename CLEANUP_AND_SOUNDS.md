# Token Cleanup, rocket launch, sound settings, 95% sell lock and swipeable toasts

Paper trading only: nothing here touches the blockchain. A cleanup removes the user's *simulated* holding
and never deletes a token globally.

## Token Cleanup
* **Entry point:** a "Clean Up" button beside the *Positions* heading on the portfolio page.
* **Eligibility (decided on the server, twice: when listing and again when executing).** The app had no
  rug/dead detection, so it is defined from the live pool data the app already uses
  (`_paprika_pools_for_token`):
  * `no_pool` – the provider answered and the mint has no indexed pool, or
  * `drained_liquidity` – even its deepest pool reports less than **$100** liquidity
    (`CLEANUP_DEAD_LIQUIDITY_USD`, default 100; a reported `0` counts, a *missing* reading does not).
  * Anything the provider could not answer is **unverified and never eligible** – an outage can't wipe a healthy holding.
* **Fee:** exactly **$1.00 demo per successful batch** (1 or 50 tokens, max 50 per batch). Converted to SOL by the
  server with `fresh_sol_usd_price()` (rounded *up* to one lamport); the browser never supplies a rate.
  A later, separate cleanup costs another $1. Failed cleanups cost nothing.
* **Atomic + idempotent:** one transaction (`BEGIN IMMEDIATE` / `FOR UPDATE`) re-reads the user's balance and the
  selected holdings, inserts the batch + items, deletes the positions, deducts the fee and writes a ledger row.
  A client-generated idempotency key (unique per user in the DB) makes retries/duplicate clicks safe, and an
  in-process guard rejects parallel cleanups by the same user.
* **API:** `GET /api/cleanup/eligible`, `POST /api/cleanup {cas[], idempotency_key}`, `GET /api/cleanup/history`.
* **History:** `cleanup_batches` / `cleanup_items` tables plus one `trades` row (`side='cleanup'`,
  `ca='cleanup:<batch id>'`, `fee_usd=1`) shown as a CLEANUP row in Recent trades. Public activity feed,
  leaderboard and achievements only read `buy`/`sell`/`reward`, so cleanups don't affect them.
  Leaderboard P&L is unchanged by cleanups (no realized loss is booked, no fee is counted).

## Rocket animation (`static/js/cleanup.js`, markup in `portfolio.html`, styles in `static/css/v12.css`)
Original SVG scene (rocket, tower, pad, stars, smoke, sparks, flame, exhaust trail) driven by one rAF engine:
preparation (rumble, heating glow, sparks, gathering smoke) runs *while the server works*; ignition happens only
after the server confirms; failure shows an error state, no launch, no sound. The burn phase length is read from
the decoded `buy.mp3` (1.4106 s), the clip starts in the same tick as the flame burst, and the animation completes
normally when muted. Responsive layouts: centred two-column modal (desktop/tablet), full-screen with bottom panel
(phones, safe-area aware, `visualViewport` height), side-by-side (landscape phones). Respects
`prefers-reduced-motion`; adaptive "lite" mode on slow devices; the page behind is not painted while the stage is up.

## Sounds
* `static/js/sound.js` – single manager (`window.SolSound`): Web Audio with HTMLAudio fallback, autoplay unlock on
  first gesture, per-event cool-downs, de-duplication ids, never throws into the app.
* Files: `buy.mp3` → buy, sell, tip, cleanup (four independent preferences); `notification.mp3`; `leaderboard-celebration.mp3`.
* Hooks: buy/sell in `token.js` right where the fill popup appears; tip in `common.js` when the receipt appears;
  notifications = incoming tip popups, bell activity (not your own) and traction alerts – never for what was already
  there at page load; leaderboard celebration only when newly shown (persisted so refresh doesn't replay).
* **Settings → Sounds:** master switch + six switches, saved per user in `users.sound_prefs` via the existing
  `/api/settings` and `/api/me`. Missing data = all enabled. Master off keeps individual choices.
* `sw.js` no longer touches `/static/sounds/` or range requests (iOS Safari needs real byte-range answers).

## Database changes (SQLite and PostgreSQL, additive and idempotent)
* `users.sound_prefs TEXT` (nullable JSON).
* New tables `cleanup_batches` (UNIQUE `user_id, idempotency_key`) and `cleanup_items`, with indexes.
* **pnl / pnl_sol:** verified – every query uses `trades.pnl_sol`; SQLite creates it, but the PostgreSQL
  `CREATE TABLE` created `pnl`. PostgreSQL now creates `pnl_sol`, and on existing databases adds `pnl_sol` and copies
  `pnl` into it when a `pnl` column exists. Nothing else was changed. (**Not run against a real PostgreSQL server.**)
* Account reset also clears the user's cleanup history. `DB_PATH` now honours the `SOL_DEMO_DB` env var
  (the existing test-suite already assumed it; without it tests wrote to `sol_demo.db` in the project).

## Tests
* `python -m unittest tests.test_cleanup_and_sounds` – 32 backend tests (eligibility, flat fee, rollback,
  idempotency, concurrency, insufficient balance, settings persistence…).
* Browser checks (Playwright + headless Chromium, offline): `python tests/browser/demo_server.py 5055 &` then
  `python tests/browser/run_checks.py` (suites: smoke settings cleanup muted failure empty notify cele perf trade).
  `tests/browser/frames.py` renders frozen launch frames for visual review.

## 95% sell lock (Clean Up is the only exit)
* A position whose sell price is **95% or more below its average entry** (`cost_usd / tokens`) can no longer be sold
  normally. Threshold: `SELL_LOSS_BLOCK_PCT` (default 95), enforced on the server in three places:
  the indicative quote (`/api/demo-quote` → 400), the committed trade (`/api/trade` → 409, authoritative), and
  automatic stop-loss exits (skipped, the position stays). Message: "…down 95% or more from your entry, so it can't
  be sold normally. Use Clean Up to remove it."
* **Stop loss** can no longer be set above 94% (`SL_MAX_PCT`), so a stop loss always fires before the lock; older
  stored values of 95–99% are simply never auto-executed once the position is locked.
* **Clean Up eligibility** now also lists these tokens (reason "Down 95%+") even when their pool is healthy. It needs a
  fresh, positive price; a missing or stale price never makes a token eligible. The flat $1 fee is unchanged.
* **Token page:** in Sell mode a locked token shows a "Sell locked" notice with an "Open Clean Up" link
  (`/portfolio#cleanup` opens the sheet) and a disabled sell button. The browser only mirrors the rule for display.
* Boundary: exactly 95% down is locked; 94.9% is not. Buying more and Buy mode are unaffected.

## Swipeable toasts (`static/js/toast-swipe.js`)
Swipe a toast **up, left or right** to dismiss it (mouse, touch and pen). Short drags spring back and the auto-hide
timer restarts; dragging down only gives resistance; a quick flick also dismisses; tapping a normal toast closes it;
a swipe on the "gaining traction · Open coin" toast never opens the link, a plain tap still does.
Uses the CSS `translate` property so it composes with the toast's own transform/shake animation.
