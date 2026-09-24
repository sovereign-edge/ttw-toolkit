CREATE TABLE IF NOT EXISTS tracked_urls (
  id INTEGER PRIMARY KEY,
  url TEXT NOT NULL UNIQUE,
  label TEXT,
  interval_seconds INTEGER,
  created_at TEXT NOT NULL,
  last_capture_at TEXT
);

-- Links a shared captures row to the tracked URL it belongs to.
-- kind: fetch | refusal | error | manual_import
CREATE TABLE IF NOT EXISTS archiver_captures (
  capture_id INTEGER PRIMARY KEY REFERENCES captures(id),
  tracked_id INTEGER NOT NULL REFERENCES tracked_urls(id),
  kind TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS archiver_captures_tracked ON archiver_captures(tracked_id);

CREATE TABLE IF NOT EXISTS text_diffs (
  id INTEGER PRIMARY KEY,
  tracked_id INTEGER NOT NULL REFERENCES tracked_urls(id),
  from_capture INTEGER NOT NULL REFERENCES captures(id),
  to_capture INTEGER NOT NULL REFERENCES captures(id),
  changed BOOLEAN NOT NULL,
  added_chars INTEGER NOT NULL,
  removed_chars INTEGER NOT NULL,
  unified_diff TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(from_capture, to_capture)
);

-- kind: earliest (pre-existing snapshot found via availability API) | saved (Save Page Now)
CREATE TABLE IF NOT EXISTS wayback_snapshots (
  id INTEGER PRIMARY KEY,
  tracked_id INTEGER NOT NULL REFERENCES tracked_urls(id),
  capture_id INTEGER REFERENCES captures(id),
  archive_url TEXT NOT NULL,
  archived_at TEXT,
  kind TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(tracked_id, archive_url)
);
