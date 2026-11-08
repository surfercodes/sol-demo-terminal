# Database migrations

The application currently has no external migration framework. `init_db()` in `app.py` performs the existing additive schema migrations when the application process starts. It uses `CREATE TABLE IF NOT EXISTS` and `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` for PostgreSQL and additive column checks for SQLite. It preserves existing account, balance, position, and trade rows.

`0001_position_market_tracking.sql` documents the PostgreSQL migration for precision-safe demo balances/orders, exact-pool position identity, idempotency, persistent market marks, and saved pool indexes. `0002_pool_scoped_ath.sql` adds observed and provider-history ATH records keyed by exact mint and pool. Both are safe to run more than once. `init_db()` applies these additions automatically at startup, so manual SQL execution is optional.

Before a production schema change, take a PostgreSQL backup/snapshot. Deploy one web instance with one Gunicorn worker; startup migration must finish before `/health` returns success. If startup migration fails, the process exits and Render reports an unhealthy deployment. Do not run the PostgreSQL SQL file against local SQLite.
