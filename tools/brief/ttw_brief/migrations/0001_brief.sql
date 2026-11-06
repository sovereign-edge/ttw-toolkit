-- One row per brief written to disk. The newest row's window_end is where a
-- brief asked for "since last" starts, so consecutive briefs neither overlap nor leave gaps.
CREATE TABLE IF NOT EXISTS brief_runs (
  id INTEGER PRIMARY KEY,
  generated_at TEXT NOT NULL,
  window_start TEXT NOT NULL,
  window_end TEXT NOT NULL,
  signals INTEGER NOT NULL DEFAULT 0,
  problems INTEGER NOT NULL DEFAULT 0,
  counts_json TEXT NOT NULL,
  report_path TEXT
);
