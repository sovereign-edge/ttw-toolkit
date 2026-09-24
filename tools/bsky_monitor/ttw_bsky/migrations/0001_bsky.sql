-- Keyword queries grouped into named sets. A query uses Bluesky search syntax,
-- for example: "AI" "Chinese ship"  or  "almost started a war"
CREATE TABLE IF NOT EXISTS bsky_watch_terms (
  id INTEGER PRIMARY KEY,
  set_name TEXT NOT NULL,
  query TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(set_name, query)
);

-- Accounts grouped into named sets. did is resolved on add when the network
-- allows it and lazily on pull otherwise.
CREATE TABLE IF NOT EXISTS bsky_watch_accounts (
  id INTEGER PRIMARY KEY,
  set_name TEXT NOT NULL,
  handle TEXT NOT NULL,
  did TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(set_name, handle)
);

-- One row per post ever seen. raw_json is the app.bsky.feed.defs#postView exactly
-- as first received; created_at and indexed_at are normalised to ISO 8601 Z.
CREATE TABLE IF NOT EXISTS bsky_posts (
  uri TEXT PRIMARY KEY,
  cid TEXT NOT NULL,
  author_did TEXT NOT NULL,
  author_handle TEXT NOT NULL,
  created_at TEXT,
  indexed_at TEXT,
  text TEXT NOT NULL,
  lang TEXT,
  reply_root TEXT,
  reply_parent TEXT,
  embed_json TEXT,
  first_seen_at TEXT NOT NULL,
  raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bsky_posts_created ON bsky_posts(created_at);
CREATE INDEX IF NOT EXISTS bsky_posts_author ON bsky_posts(author_did);

-- Engagement is a time series: one row per (post, snapshot time), never updated.
-- capture_id links the row to the API response it was read from.
CREATE TABLE IF NOT EXISTS bsky_engagement (
  id INTEGER PRIMARY KEY,
  uri TEXT NOT NULL REFERENCES bsky_posts(uri),
  snapshot_at TEXT NOT NULL,
  likes INTEGER NOT NULL,
  reposts INTEGER NOT NULL,
  replies INTEGER NOT NULL,
  quotes INTEGER NOT NULL,
  capture_id INTEGER REFERENCES captures(id),
  UNIQUE(uri, snapshot_at)
);
CREATE INDEX IF NOT EXISTS bsky_engagement_uri ON bsky_engagement(uri, snapshot_at);

-- Which watch term a post was found by (search result) or matched locally
-- (a watched account's post whose text contains every word of the query).
CREATE TABLE IF NOT EXISTS bsky_matches (
  post_uri TEXT NOT NULL REFERENCES bsky_posts(uri),
  term_id INTEGER NOT NULL REFERENCES bsky_watch_terms(id),
  PRIMARY KEY(post_uri, term_id)
);
