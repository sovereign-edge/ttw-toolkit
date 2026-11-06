-- A domain can belong to several cases. domain_domains.label stays as the display text
-- (every label of the domain, comma separated); membership and filtering live here.
CREATE TABLE IF NOT EXISTS domain_labels (
  domain TEXT NOT NULL,
  label TEXT NOT NULL,
  added_at TEXT NOT NULL,
  PRIMARY KEY(domain, label)
);
INSERT OR IGNORE INTO domain_labels(domain, label, added_at)
  SELECT domain, label, added_at FROM domain_domains WHERE label IS NOT NULL AND label != '';
