-- One case per story. A case has one or more origins (the articles the story started
-- from) and the candidate pages that may cite or retell them.
CREATE TABLE IF NOT EXISTS cite_cases (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  created_at TEXT NOT NULL,
  notes TEXT
);

-- Origins: generation 0. outlet and headline are extracted from the capture; extra
-- outlet names given with --outlet-alias are kept as a JSON list in outlet_aliases.
CREATE TABLE IF NOT EXISTS cite_origins (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES cite_cases(id),
  url TEXT NOT NULL,
  url_norm TEXT NOT NULL,
  tracked_id INTEGER REFERENCES tracked_urls(id),
  capture_id INTEGER REFERENCES captures(id),
  outlet TEXT,
  headline TEXT,
  published_at TEXT,
  outlet_aliases TEXT,
  added_at TEXT NOT NULL,
  UNIQUE(case_id, url_norm)
);

-- Candidate pages. status: found | captured | refused | error | excluded.
-- discovery_query records the provider query or the local item that pointed to the page.
-- generation: 1 + the smallest generation among the pages it cites; NULL until analysed
-- or when orphan (edges only to pages with no path to an origin). dup_group and dup_of
-- come from MinHash grouping; copies inherit the representative's edges.
CREATE TABLE IF NOT EXISTS cite_candidates (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES cite_cases(id),
  url TEXT NOT NULL,
  url_norm TEXT NOT NULL,
  outlet TEXT,
  title TEXT,
  lang TEXT,
  country TEXT,
  first_seen_utc TEXT,
  source_provider TEXT NOT NULL,
  discovery_query TEXT,
  tracked_id INTEGER REFERENCES tracked_urls(id),
  capture_id INTEGER REFERENCES captures(id),
  status TEXT NOT NULL DEFAULT 'found',
  relevance_shared INTEGER,
  relevant INTEGER,
  minhash TEXT,
  is_wire BOOLEAN NOT NULL DEFAULT 0,
  generation INTEGER,
  orphan BOOLEAN NOT NULL DEFAULT 0,
  exclude_reason TEXT,
  dup_group INTEGER,
  dup_of INTEGER REFERENCES cite_candidates(id),
  outlink_depth INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  added_at TEXT NOT NULL,
  UNIQUE(case_id, url_norm)
);
CREATE INDEX IF NOT EXISTS cite_candidates_case ON cite_candidates(case_id);

-- Confirmed citations. target_kind: origin | candidate. kind: link | headline |
-- attribution | retell. evidence is the href and anchor text, or the sentence.
CREATE TABLE IF NOT EXISTS cite_edges (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES cite_cases(id),
  candidate_id INTEGER NOT NULL REFERENCES cite_candidates(id),
  target_kind TEXT NOT NULL,
  target_id INTEGER NOT NULL,
  kind TEXT NOT NULL,
  evidence TEXT,
  confidence REAL NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(candidate_id, target_kind, target_id, kind)
);
CREATE INDEX IF NOT EXISTS cite_edges_case ON cite_edges(case_id);

-- One row per provider request, linked to the capture holding the raw response.
CREATE TABLE IF NOT EXISTS cite_searches (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES cite_cases(id),
  provider TEXT NOT NULL,
  query TEXT NOT NULL,
  ran_at TEXT NOT NULL,
  capture_id INTEGER REFERENCES captures(id),
  hits INTEGER,
  error TEXT
);
CREATE INDEX IF NOT EXISTS cite_searches_case ON cite_searches(case_id);
