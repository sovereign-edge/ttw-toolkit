-- An edit can change what a post links to or carries without changing its words.
-- what: comma separated among text, links, media (NULL on rows from before this column: text).
ALTER TABLE telegram_post_edits ADD COLUMN what TEXT;
ALTER TABLE telegram_post_edits ADD COLUMN old_links_json TEXT;
ALTER TABLE telegram_post_edits ADD COLUMN new_links_json TEXT;
ALTER TABLE telegram_post_edits ADD COLUMN old_media_json TEXT;
ALTER TABLE telegram_post_edits ADD COLUMN new_media_json TEXT;
