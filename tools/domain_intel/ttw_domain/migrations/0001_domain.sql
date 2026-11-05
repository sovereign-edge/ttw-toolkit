-- Domains under watch. label groups them (a case slug such as trace:ai-ship, or free text).
CREATE TABLE IF NOT EXISTS domain_domains (
  domain TEXT PRIMARY KEY,
  label TEXT,
  added_at TEXT NOT NULL,
  last_run_at TEXT,
  note TEXT
);

-- One row per lookup per run. source: rdap | dns | ct | ip. target: the domain for rdap
-- and ct, the record type for dns (A, AAAA, NS, MX, TXT, CNAME), the address for ip.
-- summary_json is the parsed, comparable view of the response; the raw response is the
-- capture. status: ok | error | refused.
-- domain is not a foreign key: a domain taken off the watchlist keeps its history.
CREATE TABLE IF NOT EXISTS domain_runs (
  id INTEGER PRIMARY KEY,
  domain TEXT NOT NULL,
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  ran_at TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  summary_json TEXT,
  capture_id INTEGER REFERENCES captures(id)
);
CREATE INDEX IF NOT EXISTS domain_runs_key ON domain_runs(domain, source, target, ran_at);

-- A field of a lookup whose value differed from the previous successful run of the
-- same lookup: registrar, nameservers, addresses, network, certificate issuers, ...
CREATE TABLE IF NOT EXISTS domain_changes (
  id INTEGER PRIMARY KEY,
  domain TEXT NOT NULL,
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  field TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  noticed_at TEXT NOT NULL,
  run_id INTEGER REFERENCES domain_runs(id)
);
CREATE INDEX IF NOT EXISTS domain_changes_domain ON domain_changes(domain, noticed_at);

-- Operator opsec checks: what the network saw of this machine when the check ran.
CREATE TABLE IF NOT EXISTS domain_opsec_runs (
  id INTEGER PRIMARY KEY,
  ran_at TEXT NOT NULL,
  egress_ip TEXT,
  country TEXT,
  network TEXT,
  verdict TEXT NOT NULL,
  result_json TEXT NOT NULL
);
