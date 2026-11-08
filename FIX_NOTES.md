# Fix pass (v7)

Changes to `app.py` and tests. Everything is additive; no schema changes.

## Fixed
- **Buys / SOL-USD tips blocked by "last indexed price is older than 30 seconds".**
  `PAPRIKA_MAX_PRICE_AGE` is now read from the environment (default still 30).
  Set it to `120` on Render (already in `render.yaml`/`.env.example`).
  If your service was created manually, add it in the dashboard: the file alone does not change a live service.
- **Shared `"sol"` cache key.** The display view (`get_token(WSOL)`) and the SOL/USD accounting
  reference no longer overwrite each other. Accounting uses `sol_ref`; every freshness check follows it.
- **Quote burned on failure.** A quote is now reserved while an order is recorded and released if the
  commit fails; it is consumed only after COMMIT. A concurrent second submit gets 409.
- **Tip math** is Decimal end to end (exact balance column, fee rounded up to a lamport,
  amount rounded down to 6 places).
- **Failing unit test**: `simulated_fill_price` intentionally returns `Decimal`; the test compared it to a float.

## v8 addition
- **"Jupiter quote price impact is invalid".** The validator rejected any negative `priceImpactPct`, but
  Jupiter reports adverse impact as a negative fraction (its docs example is `-0.000131...`), so most real
  quotes failed. It now checks the magnitude (still rejects anything beyond 100%) and the UI shows the size.
- The quote endpoint now returns the real reason for provider failures (stale pool, rate limit, cooldown)
  instead of one generic message.

## Added
- Rate limits: login, signup, tips (see `DEPLOYMENT.md`).
- Same-origin check on state-changing `/api/*` requests (Origin / Sec-Fetch-Site).
- Security headers: `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
  `Permissions-Policy`, HSTS in production, and a CSP that is **report-only** until `CSP_MODE=enforce`.
- `tests/test_app_hardening.py` (14 tests: headers, origin guard, limiter, tips, cache key, quote reservation).

## Not changed / needs your eyes
- Not run against live providers (sandbox has no network). After deploying, try a buy and a tip.
- Confirm `TRUSTED_PROXY_HOPS` gives real client IPs (see the `Rate limit hit` log line).
- Flip `CSP_MODE=enforce` only after checking the browser console on each page.
- `app.py` is still one 5.5k-line file; the broad `except Exception` blocks were left alone.
