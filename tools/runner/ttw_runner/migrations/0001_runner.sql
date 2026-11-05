-- One row per step of the schedule. every_seconds and enabled start from the step's
-- defaults and are the operator's to change; args_json overrides the step's default
-- arguments (for example {"since": "48h"}). last_started_at decides when it is due.
CREATE TABLE IF NOT EXISTS runner_steps (
  name TEXT PRIMARY KEY,
  every_seconds INTEGER NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  args_json TEXT,
  last_started_at TEXT,
  last_finished_at TEXT,
  last_status TEXT,
  last_result TEXT
);

-- One row per run that had something to do. trigger: schedule | manual.
-- opsec is the gate's verdict (pass | warn | fail), NULL when the gate did not run.
CREATE TABLE IF NOT EXISTS runner_runs (
  id INTEGER PRIMARY KEY,
  trigger TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  opsec TEXT,
  ok INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0
);

-- What each step did in a run. status: ok | failed | skipped.
CREATE TABLE IF NOT EXISTS runner_step_runs (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runner_runs(id),
  step TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  status TEXT NOT NULL,
  result TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS runner_step_runs_run ON runner_step_runs(run_id);

CREATE TABLE IF NOT EXISTS runner_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
