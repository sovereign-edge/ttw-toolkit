-- One case per origin article. origin_capture_id points at the archiver capture whose
-- extracted text the claims were built from; NULL until the origin is captured or imported.
CREATE TABLE IF NOT EXISTS trace_cases (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  origin_url TEXT NOT NULL,
  origin_capture_id INTEGER REFERENCES captures(id),
  origin_lang TEXT,
  created_at TEXT NOT NULL
);

-- One row per request sent to a provider, linked to the capture holding the raw response.
CREATE TABLE IF NOT EXISTS trace_searches (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES trace_cases(id),
  provider TEXT NOT NULL,
  query TEXT NOT NULL,
  langs TEXT NOT NULL,
  days INTEGER NOT NULL,
  capture_id INTEGER REFERENCES captures(id),
  status INTEGER,
  ran_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trace_searches_case ON trace_searches(case_id);

-- One row per pickup URL per case. capture_id is the archiver capture (fetch, refusal,
-- error or manual import). lang_rule records which zh-TW post-filter rule fired.
CREATE TABLE IF NOT EXISTS trace_pickups (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES trace_cases(id),
  url TEXT NOT NULL,
  title TEXT,
  outlet TEXT,
  lang TEXT,
  lang_rule TEXT,
  country TEXT,
  first_seen_utc TEXT,
  source_provider TEXT NOT NULL,
  capture_id INTEGER REFERENCES captures(id),
  is_wire BOOLEAN NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  UNIQUE(case_id, url)
);
CREATE INDEX IF NOT EXISTS trace_pickups_case ON trace_pickups(case_id);

-- Atomic claims extracted from the origin text. claim_id is the ordinal within the case.
CREATE TABLE IF NOT EXISTS trace_claims (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES trace_cases(id),
  claim_id INTEGER NOT NULL,
  text TEXT NOT NULL,
  entities_json TEXT NOT NULL,
  UNIQUE(case_id, claim_id)
);

-- kind: addition | omission | attribution_change | quote_not_in_origin | manual_comparison_required
CREATE TABLE IF NOT EXISTS trace_ledger (
  id INTEGER PRIMARY KEY,
  pickup_id INTEGER NOT NULL REFERENCES trace_pickups(id),
  kind TEXT NOT NULL,
  origin_claim_id INTEGER,
  pickup_sentence TEXT,
  detail TEXT,
  entity_norm TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trace_ledger_pickup ON trace_ledger(pickup_id);
