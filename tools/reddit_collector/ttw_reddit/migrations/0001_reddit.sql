-- Posts are upserted; first_seen_at is set once and never changed. raw_json holds
-- the latest serialised submission; earlier snapshots live in the raw files.
CREATE TABLE IF NOT EXISTS reddit_posts (
  id TEXT PRIMARY KEY,
  subreddit TEXT NOT NULL,
  title TEXT NOT NULL,
  author TEXT,
  created_utc TEXT NOT NULL,
  url TEXT,
  permalink TEXT NOT NULL,
  selftext TEXT,
  is_self BOOLEAN NOT NULL DEFAULT 0,
  first_seen_at TEXT NOT NULL,
  raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reddit_posts_subreddit ON reddit_posts(subreddit);

-- Append only: one row per snapshot. Never updated or deleted.
CREATE TABLE IF NOT EXISTS reddit_post_stats (
  id INTEGER PRIMARY KEY,
  post_id TEXT NOT NULL REFERENCES reddit_posts(id),
  snapshot_at TEXT NOT NULL,
  score INTEGER,
  upvote_ratio REAL,
  num_comments INTEGER,
  UNIQUE(post_id, snapshot_at)
);

CREATE TABLE IF NOT EXISTS reddit_comments (
  id TEXT PRIMARY KEY,
  post_id TEXT NOT NULL REFERENCES reddit_posts(id),
  parent_id TEXT NOT NULL,
  author TEXT,
  created_utc TEXT NOT NULL,
  body TEXT,
  depth INTEGER NOT NULL DEFAULT 0,
  first_seen_at TEXT NOT NULL,
  raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reddit_comments_post ON reddit_comments(post_id);

-- Append only, as reddit_post_stats.
CREATE TABLE IF NOT EXISTS reddit_comment_stats (
  id INTEGER PRIMARY KEY,
  comment_id TEXT NOT NULL REFERENCES reddit_comments(id),
  snapshot_at TEXT NOT NULL,
  score INTEGER,
  UNIQUE(comment_id, snapshot_at)
);

CREATE TABLE IF NOT EXISTS reddit_tracked (
  post_id TEXT PRIMARY KEY REFERENCES reddit_posts(id),
  interval_seconds INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  last_run_at TEXT
);

-- Links a shared captures row (raw JSON snapshot on disk) to the post it holds.
-- kind: search | thread
CREATE TABLE IF NOT EXISTS reddit_captures (
  capture_id INTEGER PRIMARY KEY REFERENCES captures(id),
  post_id TEXT NOT NULL REFERENCES reddit_posts(id),
  kind TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reddit_captures_post ON reddit_captures(post_id);
