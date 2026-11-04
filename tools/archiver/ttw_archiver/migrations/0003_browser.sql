-- Browser captures. A tracked URL with browser = 1 is rendered in a headless browser on
-- every capture (client-side sites). archiver_captures.kind gains two values:
--   browser    the DOM as rendered, with extracted text, diffed like a fetch
--   screenshot a full-page PNG of the same render; parent_capture_id points at the
--              browser capture it belongs to
ALTER TABLE tracked_urls ADD COLUMN browser INTEGER NOT NULL DEFAULT 0;
ALTER TABLE archiver_captures ADD COLUMN parent_capture_id INTEGER REFERENCES captures(id);
