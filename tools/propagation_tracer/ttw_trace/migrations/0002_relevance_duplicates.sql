-- Relevance gate and duplicate grouping, filled by 'ttw-trace ledger'.
-- relevance_shared: distinct origin entities (named entities, quoted spans, the origin
-- outlet) found in the pickup text. relevance_score: share of the origin's top entities
-- present. relevant: 1/0 once gated, NULL when not computed (no text, or a pickup in
-- another language than the origin). relevance_detail: which entities matched, readable.
ALTER TABLE trace_pickups ADD COLUMN relevance_shared INTEGER;
ALTER TABLE trace_pickups ADD COLUMN relevance_score REAL;
ALTER TABLE trace_pickups ADD COLUMN relevant INTEGER;
ALTER TABLE trace_pickups ADD COLUMN relevance_detail TEXT;
-- dup_group: number of the duplicate group within the case (NULL for a singleton).
-- dup_of: pickup id of the group's representative, NULL for the representative itself.
-- minhash: hex MinHash signature (128 x 8 bytes) of the captured text.
ALTER TABLE trace_pickups ADD COLUMN dup_group INTEGER;
ALTER TABLE trace_pickups ADD COLUMN dup_of INTEGER REFERENCES trace_pickups(id);
ALTER TABLE trace_pickups ADD COLUMN minhash TEXT;
