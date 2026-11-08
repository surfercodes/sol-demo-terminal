-- Keep observed highs and provider-history highs scoped to an exact pool.
-- Safe to run repeatedly. init_db() applies this table automatically at startup.
-- `history_complete` means returned daily candles reach the pool start date;
-- it does not guarantee an intraday or lifetime maximum.
BEGIN;

CREATE TABLE IF NOT EXISTS token_pool_ath (
  ca TEXT NOT NULL,
  pair_address TEXT NOT NULL,
  observed_high DOUBLE PRECISION,
  first_observed_at BIGINT,
  observed_updated_at BIGINT,
  history_high DOUBLE PRECISION,
  history_oldest_ts BIGINT,
  history_rows INTEGER NOT NULL DEFAULT 0,
  history_complete SMALLINT NOT NULL DEFAULT 0,
  history_checked_at BIGINT,
  history_success_at BIGINT,
  history_error TEXT,
  PRIMARY KEY (ca, pair_address)
);

COMMIT;
