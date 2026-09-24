-- Cross-tool full-text index. One row per document; kind and ref identify the
-- source row (capture id, post URI, ...). Trigram tokenizer: substring search,
-- case-insensitive, works for Chinese without word segmentation, needs 3+ chars.
-- Metadata columns are UNINDEXED so a query never matches a kind or tool name.
CREATE VIRTUAL TABLE IF NOT EXISTS search_docs USING fts5(
  kind UNINDEXED,
  ref UNINDEXED,
  tool UNINDEXED,
  title,
  url,
  when_utc UNINDEXED,
  body,
  tokenize='trigram'
);

-- What has been indexed and the hash of its content, so re-indexing is idempotent:
-- a document is rewritten only when its content hash changed.
CREATE TABLE IF NOT EXISTS search_indexed (
  kind TEXT NOT NULL,
  ref TEXT NOT NULL,
  indexed_at TEXT NOT NULL,
  content_sha256 TEXT NOT NULL,
  PRIMARY KEY(kind, ref)
);

-- A story groups things from every tool under one slug.
CREATE TABLE IF NOT EXISTS stories (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  created_at TEXT NOT NULL,
  notes TEXT
);

-- kind: tracked_url | capture | bsky_post | reddit_post | watch_item | trace_case |
--       trace_pickup | report. source: manual | auto.
CREATE TABLE IF NOT EXISTS story_links (
  id INTEGER PRIMARY KEY,
  story_id INTEGER NOT NULL REFERENCES stories(id),
  kind TEXT NOT NULL,
  ref TEXT NOT NULL,
  note TEXT,
  added_at TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'manual',
  UNIQUE(story_id, kind, ref)
);
CREATE INDEX IF NOT EXISTS story_links_story ON story_links(story_id, kind);
