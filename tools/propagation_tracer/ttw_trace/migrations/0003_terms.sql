-- Search and matching terms per language, per case. Nothing is machine translated:
-- a term is typed by a person (manual), proposed from the outlet alias table (alias),
-- proposed from Wikidata labels (wikidata, with the item id so a wrong match is visible)
-- or derived from an approved Chinese term in the other script (opencc).
-- kind: entity | outlet | headline | quote. entity groups the forms of one thing across
-- languages ("artificial intelligence" for 人工智能, 人工智慧, искусственный интеллект).
-- Only approved terms are used. removed_at marks a term a person rejected; the row stays.
CREATE TABLE IF NOT EXISTS trace_terms (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES trace_cases(id),
  lang TEXT NOT NULL,
  term TEXT NOT NULL,
  source TEXT NOT NULL,
  approved BOOLEAN NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'entity',
  entity TEXT,
  wikidata_id TEXT,
  note TEXT,
  created_at TEXT NOT NULL,
  removed_at TEXT,
  UNIQUE(case_id, lang, term)
);
CREATE INDEX IF NOT EXISTS trace_terms_case ON trace_terms(case_id, lang);
