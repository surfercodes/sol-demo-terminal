-- PostgreSQL additions for precision-safe simulated orders and persistent marks.
-- Safe to run repeatedly. The app also applies these additions at startup via init_db().
BEGIN;

ALTER TABLE users ADD COLUMN IF NOT EXISTS sol_exact TEXT;
UPDATE users SET sol_exact = sol::text WHERE sol_exact IS NULL;

ALTER TABLE positions ADD COLUMN IF NOT EXISTS pair_address TEXT;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS tokens_exact TEXT;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS cost_sol_exact TEXT;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS cost_usd_exact TEXT;
UPDATE positions SET tokens_exact = tokens::text WHERE tokens_exact IS NULL;
UPDATE positions SET cost_sol_exact = cost_sol::text WHERE cost_sol_exact IS NULL;
UPDATE positions SET cost_usd_exact = cost_usd::text WHERE cost_usd_exact IS NULL;

ALTER TABLE trades ADD COLUMN IF NOT EXISTS pair_address TEXT;
ALTER TABLE trades ADD COLUMN IF NOT EXISTS idempotency_key TEXT;
ALTER TABLE trades ADD COLUMN IF NOT EXISTS tokens_exact TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_trades_idempotency
  ON trades(user_id, idempotency_key) WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS market_marks (
  ca TEXT NOT NULL,
  pair_address TEXT NOT NULL,
  price_usd DOUBLE PRECISION,
  market_cap DOUBLE PRECISION,
  market_cap_type TEXT NOT NULL DEFAULT 'Unavailable',
  liquidity_usd DOUBLE PRECISION,
  volume_24h DOUBLE PRECISION,
  source TEXT NOT NULL,
  market_source TEXT,
  source_updated_at DOUBLE PRECISION,
  received_at DOUBLE PRECISION NOT NULL,
  block TEXT,
  status TEXT NOT NULL,
  PRIMARY KEY (ca, pair_address)
);
CREATE INDEX IF NOT EXISTS idx_market_marks_received ON market_marks(received_at);

CREATE TABLE IF NOT EXISTS token_pool_index (
  ca TEXT PRIMARY KEY,
  pools_json TEXT NOT NULL,
  selected_pool TEXT,
  updated_at DOUBLE PRECISION NOT NULL
);

COMMIT;
