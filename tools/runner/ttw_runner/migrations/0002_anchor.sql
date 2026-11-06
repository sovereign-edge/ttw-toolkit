-- When the run that last executed a step started. The schedule is measured from here,
-- not from the step's own start, which is later by the gate and every step before it.
ALTER TABLE runner_steps ADD COLUMN anchor_at TEXT;
UPDATE runner_steps SET anchor_at = last_started_at;
