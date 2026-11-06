# telegram-collector (`ttw-telegram`)

Watch public Telegram channels, store every post with its view count as a time series,
notice edits and removals, and produce a Markdown digest. The tool reads Telegram's
public web preview (`https://t.me/s/<channel>`), the server-rendered page Telegram
serves for any channel whose owner left the preview on, so it needs no account, no API
key and no Telegram client, and it never uses the publication's identity.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-telegram --help
```

No credentials. There is nothing to configure.

## Usage

```
ttw-telegram watchlist add-channel <channel> --set <name>   @name, name or t.me URL into a named set
ttw-telegram watchlist add-term "<query>" --set <name>      keyword query into a named set
ttw-telegram watchlist remove-channel <id> | remove-term <id>
ttw-telegram watchlist show
ttw-telegram pull [--set NAME] [--since 24h]                 read each channel back to the window start
ttw-telegram search <channel> "<query>" [--pages 1]          the preview's own in-channel search
ttw-telegram post <channel/123 | t.me URL>                   capture one post through its embed view
ttw-telegram channels                                        every channel read, with subscriber counts
ttw-telegram digest [--set NAME] [--since 24h]               Markdown digest under data/reports/telegram-collector/
```

A query is quoted phrases and bare words; every one of them must occur in the post text,
case-insensitively (`'"AI hotline"'`, `'hotline navies'`). `--since` takes `30m`, `6h`,
`24h`, `7d`, `1w`.

### What a pull stores

For each channel in the set, `pull` reads `t.me/s/<channel>` (the newest twenty posts)
and follows the preview's `?before=<id>` link page by page until it reaches a post older
than the window or ten pages, whichever comes first. Every page is a capture in the
shared `captures` table with tool `telegram-collector`: the raw HTML at
`data/raw/telegram-collector/<yyyy>/<mm>/<dd>/<sha256>.html`, a readable extraction
(channel, counters, then one block per post with reference, time, views, text and a media
summary) under `data/text/`, request and final URL, status, headers and the UTC time.
A refusal is captured too, with its body.

Per post the tool keeps one `telegram_posts` row (`<channel>/<id>`, time, text as last
seen, the text's HTML, language, signature, forwarded-from, reply-to, media and links as
JSON, first and last seen) and appends a `telegram_views` row per read. Per channel it
keeps the title, description and a `telegram_channel_stats` row per read (subscribers,
photos, videos, files, links). Posts are matched locally against the set's terms;
`telegram_matches` records which term found what. Running `pull` twice stores nothing
twice; the views series grows by one row per post per read.

Two things a pull notices that an API would not hand over:

- **Edits.** A post that differs from the stored one gets a `telegram_post_edits` row
  saying what changed (`text`, `links`, `media`), with both versions and the capture it
  was read from. An edit can keep every word and point a link somewhere else, or swap
  what the post carries; both are edits. Media is compared by what it is (how many
  photos, a video's length, a file's name, a poll's question), not by file address, and
  a link preview appearing later is not an edit: Telegram's servers do both on their own.
- **Removals.** After a channel's pages are read, a stored post that should have been on
  them (every post from the oldest one read upward, including the newest) and is not
  there is marked `missing_since`. A post seen again has the mark cleared, even when it
  is older than the pull window. Album members and service messages are not
  stored as posts, so they never trigger this; a post captured on its own through `post`
  that was the second item of an album can, because the preview shows an album under
  its first id. Treat a missing mark as a prompt to look, not as proof of deletion.

A page that is not the channel's preview is an error, not an empty pull: a 200 page
with no channel on it (a block page), or a page showing another channel (the handle is
an alias or was renamed). Nothing is marked removed on the strength of such a page, and
the response is captured all the same. Handles are taken only from Telegram links
(`t.me`, `telegram.me`): a link to another site is refused instead of being read as a
channel of the same name, and so are t.me features such as `joinchat` and `addstickers`.

Times are the `datetime` attributes the preview prints, normalised to UTC. Views are
stored as the preview shows them (`3.1M`, `16.2K`) and as a parsed integer, so a rise of
"100K" between reads is exactly that coarse.

### Channels without a preview

Telegram answers `t.me/s/<channel>` for a private channel, a nonexistent one, or one
whose owner turned the preview off, with a redirect to the plain `t.me/<channel>` page.
The tool records the page it landed on, keeps the error on the channel row (`channels`
and `watchlist show` print it) and reports it on every pull. There is no second route:
the preview is the only source this tool reads.

### Search

`search` sends the query to the preview's own in-channel search (`?q=`) and stores the
posts Telegram returns, so older matches beyond the pull window are reachable. Telegram
decides what matches; the tool records the result page as evidence and links the posts
to a watch term only when a term's query is exactly the search query.

### Single posts

`post` reads `https://t.me/<channel>/<id>?embed=1`, the one-post widget, stores the post
(new, seen again, or edited since last seen) and reports the capture id. Useful for a
post someone sent you, from a channel you do not watch.

### Digest

`digest` writes `data/reports/telegram-collector/<yyyy-mm-dd>_digest-<set>.md`
(`digest-all` when no set is given, one section per set). Per set:

1. channels with title, latest subscriber count and its change since the previous
   reading at least an hour older, posts in the window, and any standing error;
2. posts per hour as a plain text sparkline;
3. new posts since the window start grouped by term, newest first, with views, forward
   and reply notes and a `t.me` link;
4. top ten by views;
5. forwarded-from sources counted, for propagation work;
6. edited posts, with the old and new wording;
7. posts no longer shown;
8. movers: the five posts whose views rose most since the previous reading.

The window filters on the post time. Times in the body are UTC; the header shows the run
time in local time as well, labelled. Post text is quoted exactly as posted (whitespace
collapsed, cut at 280 characters); the toolkit's own prose never uses em dashes, quoted
evidence is not edited to match.

### Hosts, rate limits and robots

Every request goes to `t.me` through the shared fetcher: the toolkit user agent, one
request per two seconds per host, retries only on 5xx and 429. `t.me` publishes no
robots.txt (it answers 404), which the fetcher reads as allowed. If Telegram ever refuses
the preview to automated readers, the 403 is captured and reported as a refusal; nothing
here imitates a browser or rotates addresses. The image, video and file URLs in the
captured HTML point at Telegram's CDN and are not downloaded.

## Worked example

```bash
S=ship-story
uv run ttw-telegram watchlist add-channel @bbcrussian --set $S
uv run ttw-telegram watchlist add-term '"горячая линия"' --set $S
uv run ttw-telegram watchlist add-term '"AI hotline"' --set $S
uv run ttw-telegram pull --set $S --since 7d
uv run ttw-telegram search bbcrussian "горячая линия"
uv run ttw-telegram digest --set $S --since 7d
```

## Python API

The web app and the connector call the collector in-process:

```python
from ttw_telegram.core import TelegramCollector

col = TelegramCollector()  # opens data/ttw.db, applies migrations
col.add_channel("bbcrussian", "ship-story")  # reads the preview once
col.add_term('"AI hotline"', "ship-story")
summary = col.pull("ship-story", since_seconds=7 * 86400)  # PullSummary
col.search("bbcrussian", "hotline", pages=1)  # SearchSummary
col.post("https://t.me/bbcrussian/101072")  # PostSummary
rows = col.posts("ship-story", since_seconds=86400)  # sqlite3.Row with views, views_raw,
# channel_title, terms (newline-joined), edits
col.edits(since_seconds=86400)
col.missing(since_seconds=86400)
col.channels()
body, params, counts = col.digest_markdown("ship-story", since_seconds=86400)
path = col.write_digest("ship-story", since_seconds=86400)
```

`TelegramCollector(conn=None, fetcher=None, data_dir=None, now=None)` accepts the same
injections as the archiver. `ttw_telegram.preview` is the parser on its own: `parse_page`,
`plain_text`, `normalise_username`, `parse_post_ref`, `channel_url`, `embed_url`.

## Tests

```bash
uv run pytest tools/telegram_collector
```

All tests run offline. The fixtures are preview pages built from the markup `t.me/s`
serves (the same classes and attributes, down to the paging links), filled with invented
channels and posts, and answered by an in-memory HTTP transport. They cover the parser,
dedupe on repeated pull, the window and paging, views and subscriber series, edits,
removals, term matches, the channel without a preview, a refusal, a network error, the
in-channel search, single-post capture, the digest and the command line. No test touches
the network.

## Out of scope

- Private channels, groups and anything that needs a Telegram account or the MTProto
  API. A research account could read more through Telethon; that is a different tool
  with a different risk profile and is deliberately not this one.
- Comments under posts (the discussion group), reactions, and the per-post statistics
  Telegram shows channel admins. The preview does not render them.
- Downloading media. The captured HTML keeps the CDN URLs; fetch them by hand if a
  picture matters to a story.
