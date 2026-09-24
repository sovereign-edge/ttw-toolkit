-- Per-source state. The list of sources itself lives in sources.yaml; this table holds
-- what only a run can know: verification, last run time, last status and error.
CREATE TABLE IF NOT EXISTS watch_sources (
  name TEXT PRIMARY KEY,
  enabled BOOLEAN NOT NULL DEFAULT 1,
  verified BOOLEAN NOT NULL DEFAULT 0,
  last_run_at TEXT,
  last_status INTEGER,
  last_error TEXT
);

-- One row per item URL ever seen on an index or feed. url is the item identity.
-- status: captured | refused | error
CREATE TABLE IF NOT EXISTS watch_items (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  url TEXT NOT NULL UNIQUE,
  title TEXT,
  lang TEXT,
  pair_key TEXT,
  published_at TEXT,
  first_seen_at TEXT NOT NULL,
  capture_id INTEGER REFERENCES captures(id),
  status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS watch_items_source ON watch_items(source, first_seen_at);
CREATE INDEX IF NOT EXISTS watch_items_pair ON watch_items(pair_key, lang);

-- lang: zh | en | any. pattern is a plain keyword or /regex/.
CREATE TABLE IF NOT EXISTS watch_alert_rules (
  id INTEGER PRIMARY KEY,
  pattern TEXT NOT NULL,
  lang TEXT NOT NULL DEFAULT 'any',
  created_at TEXT NOT NULL,
  UNIQUE(pattern, lang)
);

CREATE TABLE IF NOT EXISTS watch_alerts (
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL REFERENCES watch_items(id),
  rule_id INTEGER NOT NULL REFERENCES watch_alert_rules(id),
  sentence TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(item_id, rule_id)
);

-- failures_json: list of [source, error] pairs, so a silent failure is never lost.
CREATE TABLE IF NOT EXISTS watch_runs (
  id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  new_items INTEGER NOT NULL DEFAULT 0,
  alerts INTEGER NOT NULL DEFAULT 0,
  failures_json TEXT NOT NULL DEFAULT '[]'
);
