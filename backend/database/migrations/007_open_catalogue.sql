-- Migration 007: an open catalogue (any NSE/BSE company, any AMFI fund, global
-- stocks and people's own assets), plus watchlists. Additive only.

-- statement
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- current_price and price_bars_daily are always rupees per unit. For a foreign
-- listing, native_price is the price in its own currency and fx_rate the rupees
-- per unit of that currency used to convert it.
-- classified_by: seed | market (exchange sector) | amfi (fund category) | ai
-- (Tagger) | owner; "pending" means the Tagger still has to classify it.
-- owner_clerk_user_id is set only for a person's own asset (an unlisted share,
-- a deposit, a property), which nobody else can see and only they can value.
-- statement
ALTER TABLE instruments
  ADD COLUMN IF NOT EXISTS currency CHAR(3) NOT NULL DEFAULT 'INR',
  ADD COLUMN IF NOT EXISTS native_price DECIMAL(18,6),
  ADD COLUMN IF NOT EXISTS fx_rate DECIMAL(14,6),
  ADD COLUMN IF NOT EXISTS category VARCHAR(160),
  ADD COLUMN IF NOT EXISTS classified_by VARCHAR(20) NOT NULL DEFAULT 'seed',
  ADD COLUMN IF NOT EXISTS owner_clerk_user_id VARCHAR(255) REFERENCES users(clerk_user_id) ON DELETE CASCADE;

-- A share can cost more than the old 8-digit limit once converted (Berkshire A), and
-- a person's own asset (a flat) is one unit at its full value
-- statement
ALTER TABLE instruments
  ALTER COLUMN current_price TYPE DECIMAL(18,4),
  ALTER COLUMN prev_close TYPE DECIMAL(18,4),
  ALTER COLUMN held_price TYPE DECIMAL(18,4);

-- statement
ALTER TABLE price_bars_daily
  ALTER COLUMN open TYPE DECIMAL(18,4),
  ALTER COLUMN high TYPE DECIMAL(18,4),
  ALTER COLUMN low TYPE DECIMAL(18,4),
  ALTER COLUMN close TYPE DECIMAL(18,4),
  ALTER COLUMN adj_close TYPE DECIMAL(18,4);

-- statement
ALTER TABLE transactions ALTER COLUMN price TYPE DECIMAL(18,4);

-- statement
ALTER TABLE positions ALTER COLUMN avg_cost TYPE DECIMAL(18,4);

-- statement
CREATE INDEX IF NOT EXISTS idx_instruments_owner ON instruments (owner_clerk_user_id) WHERE owner_clerk_user_id IS NOT NULL;

-- What a foreign trade was entered as; price itself stays in rupees
-- statement
ALTER TABLE transactions
  ADD COLUMN IF NOT EXISTS native_price DECIMAL(18,6),
  ADD COLUMN IF NOT EXISTS fx_rate DECIMAL(14,6);

-- Every scheme in AMFI's daily NAV file, refreshed by the pricer, for search.
-- A scheme joins instruments only when somebody adds it.
-- statement
CREATE TABLE IF NOT EXISTS fund_schemes (
  scheme_code VARCHAR(20) PRIMARY KEY,
  name VARCHAR(300) NOT NULL,
  fund_house VARCHAR(120),
  category VARCHAR(160),
  isin_growth VARCHAR(12),
  isin_reinvest VARCHAR(12),
  nav DECIMAL(18,4),
  nav_date DATE,
  updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- statement
CREATE INDEX IF NOT EXISTS idx_fund_schemes_name ON fund_schemes USING gin (lower(name) gin_trgm_ops);

-- statement
CREATE INDEX IF NOT EXISTS idx_fund_schemes_isin_growth ON fund_schemes (isin_growth);

-- statement
CREATE INDEX IF NOT EXISTS idx_fund_schemes_isin_reinvest ON fund_schemes (isin_reinvest);

-- statement
CREATE TABLE IF NOT EXISTS watchlist (
  clerk_user_id VARCHAR(255) NOT NULL REFERENCES users(clerk_user_id) ON DELETE CASCADE,
  symbol VARCHAR(20) NOT NULL REFERENCES instruments(symbol) ON DELETE CASCADE,
  added_at TIMESTAMPTZ DEFAULT NOW(),
  PRIMARY KEY (clerk_user_id, symbol)
);
