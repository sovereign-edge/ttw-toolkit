-- WARC record written for each capture whose raw file exists (see ttw_core.warc).
-- warc_path is relative to the data directory; warc_record_id is the urn:uuid of the record.
ALTER TABLE captures ADD COLUMN warc_path TEXT;
ALTER TABLE captures ADD COLUMN warc_record_id TEXT;
