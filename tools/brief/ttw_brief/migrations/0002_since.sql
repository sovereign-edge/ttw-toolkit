-- What window was asked for when the brief was written ('last' or an interval such as
-- 24h). Only briefs written for 'last' move the point the next 'last' brief starts from:
-- a one-off 24h brief must not open a gap in the chain.
ALTER TABLE brief_runs ADD COLUMN since TEXT;
