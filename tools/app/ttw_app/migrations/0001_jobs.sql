-- Background jobs started from the web app. Log text is appended while running.
CREATE TABLE IF NOT EXISTS app_jobs (
  id INTEGER PRIMARY KEY,
  tool TEXT NOT NULL,
  name TEXT NOT NULL,
  params_json TEXT,
  status TEXT NOT NULL,          -- queued | running | done | failed | abandoned
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  log TEXT NOT NULL DEFAULT '',
  result TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS app_jobs_status ON app_jobs(status);
