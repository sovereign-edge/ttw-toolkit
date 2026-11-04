-- Channels grouped into named sets. username is the public handle without @.
CREATE TABLE IF NOT EXISTS telegram_watch_channels (
  id INTEGER PRIMARY KEY,
  set_name TEXT NOT NULL,
  username TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(set_name, username)
);

-- Keyword queries grouped into named sets; matched locally against post text
-- (every quoted phrase and bare word must occur, case-insensitive).
CREATE TABLE IF NOT EXISTS telegram_watch_terms (
  id INTEGER PRIMARY KEY,
  set_name TEXT NOT NULL,
  query TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(set_name, query)
);

-- What the preview page said about a channel the last time it was read.
CREATE TABLE IF NOT EXISTS telegram_channels (
  username TEXT PRIMARY KEY,
  title TEXT,
  description TEXT,
  verified INTEGER NOT NULL DEFAULT 0,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  last_error TEXT,
  capture_id INTEGER REFERENCES captures(id)
);

-- Subscriber and media counters as a time series: one row per (channel, read time).
CREATE TABLE IF NOT EXISTS telegram_channel_stats (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL REFERENCES telegram_channels(username),
  snapshot_at TEXT NOT NULL,
  subscribers INTEGER,
  subscribers_raw TEXT,
  photos INTEGER,
  videos INTEGER,
  files INTEGER,
  links INTEGER,
  capture_id INTEGER REFERENCES captures(id),
  UNIQUE(username, snapshot_at)
);

-- One row per post ever seen. ref is "<channel>/<post id>" as the preview labels it.
-- text is the post as last seen; earlier wordings are kept in telegram_post_edits.
-- missing_since is set when a pull covering the post's id range no longer shows it.
CREATE TABLE IF NOT EXISTS telegram_posts (
  ref TEXT PRIMARY KEY,
  channel TEXT NOT NULL,
  post_id INTEGER NOT NULL,
  posted_at TEXT,
  text TEXT NOT NULL,
  text_html TEXT,
  lang TEXT,
  author TEXT,
  forwarded_from TEXT,
  forwarded_from_url TEXT,
  reply_to TEXT,
  media_json TEXT,
  links_json TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  missing_since TEXT,
  capture_id INTEGER REFERENCES captures(id)
);
CREATE INDEX IF NOT EXISTS telegram_posts_channel ON telegram_posts(channel, post_id);
CREATE INDEX IF NOT EXISTS telegram_posts_posted ON telegram_posts(posted_at);

-- Views are a time series: one row per (post, read time), never updated.
CREATE TABLE IF NOT EXISTS telegram_views (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL REFERENCES telegram_posts(ref),
  snapshot_at TEXT NOT NULL,
  views INTEGER,
  views_raw TEXT,
  capture_id INTEGER REFERENCES captures(id),
  UNIQUE(ref, snapshot_at)
);
CREATE INDEX IF NOT EXISTS telegram_views_ref ON telegram_views(ref, snapshot_at);

-- A post whose text differed from the stored text when read again. old_text is what
-- was stored before; the post row then carries the new text.
CREATE TABLE IF NOT EXISTS telegram_post_edits (
  id INTEGER PRIMARY KEY,
  ref TEXT NOT NULL REFERENCES telegram_posts(ref),
  seen_at TEXT NOT NULL,
  old_text TEXT NOT NULL,
  new_text TEXT NOT NULL,
  capture_id INTEGER REFERENCES captures(id)
);

-- Which watch term matched a post (locally, or via the preview's own search).
CREATE TABLE IF NOT EXISTS telegram_matches (
  ref TEXT NOT NULL REFERENCES telegram_posts(ref),
  term_id INTEGER NOT NULL REFERENCES telegram_watch_terms(id),
  PRIMARY KEY(ref, term_id)
);
