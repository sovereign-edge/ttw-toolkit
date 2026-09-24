-- One row per generated daily manifest file. A regenerated day supersedes the old row
-- (superseded = 1, path renamed with a .superseded-<time> suffix); never overwritten.
CREATE TABLE IF NOT EXISTS evidence_manifests (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  generated_at TEXT NOT NULL,
  superseded BOOLEAN NOT NULL DEFAULT 0,
  UNIQUE(path)
);
CREATE INDEX IF NOT EXISTS evidence_manifests_date ON evidence_manifests(date);

-- Trusted timestamps obtained for a manifest file's SHA-256.
-- method: rfc3161 | opentimestamps. Failures are rows with verified = 0 and an error.
CREATE TABLE IF NOT EXISTS evidence_timestamps (
  id INTEGER PRIMARY KEY,
  manifest_id INTEGER NOT NULL REFERENCES evidence_manifests(id),
  method TEXT NOT NULL,
  tsa_url TEXT,
  token_path TEXT,
  timestamp_utc TEXT,
  verified BOOLEAN NOT NULL DEFAULT 0,
  error TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_timestamps_manifest ON evidence_timestamps(manifest_id);
