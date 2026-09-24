-- Every Save Page Now submission, successful or not, so a failed archive never
-- looks like an absence of attempts in the report.
CREATE TABLE IF NOT EXISTS wayback_attempts (
  id INTEGER PRIMARY KEY,
  tracked_id INTEGER NOT NULL REFERENCES tracked_urls(id),
  attempted_at TEXT NOT NULL,
  status INTEGER,
  ok BOOLEAN NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS wayback_attempts_tracked ON wayback_attempts(tracked_id);
