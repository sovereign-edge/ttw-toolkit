# bsky-monitor (`ttw-bsky`)

Watch Bluesky for posts matching keyword sets and for activity from a list of
accounts, store every post with its engagement counts as a time series, and produce
a Markdown digest. Bluesky's AppView API is public, so the tool needs no credentials
and never uses the publication's account.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-bsky --help
```

No credentials are needed for public data. If the AppView ever answers a call with
`AuthMissing`, the tool can retry through a dedicated research account (an app
password, never the main password, never the publication's handle) read from the
environment:

```
BSKY_RESEARCH_HANDLE=research-account.bsky.social
BSKY_RESEARCH_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
```

Put them in `.env` (gitignored) and export them, or in the shell. The login exchange
is not captured, so tokens never reach the evidence store. None of this was needed in
the recorded run.

## Usage

```
ttw-bsky watchlist add-term "<query>" --set <name>      keyword query into a named set
ttw-bsky watchlist add-account <handle> --set <name>    account (handle or DID) into a set
ttw-bsky watchlist remove-term <id> | remove-account <id>
ttw-bsky watchlist show
ttw-bsky pull [--set NAME] [--since 24h]                 fetch matching posts and account feeds, store
ttw-bsky snapshot [--days 7]                             re-read engagement counts for stored posts
ttw-bsky thread <post_uri|url>                           capture a full thread (at:// URI or bsky.app URL)
ttw-bsky digest [--set NAME] [--since 24h]               Markdown digest under data/reports/bsky-monitor/
```

Queries use Bluesky's search syntax. Quote phrases: `'"AI" "Chinese ship"'` finds
posts containing both words; `'"almost started a war"'` finds the exact phrase.
`--since` takes `30m`, `6h`, `24h`, `7d`, `1w`.

### What a pull stores

For each term in the set, `pull` calls `app.bsky.feed.searchPosts` (`sort=latest`,
`since=<window start>`) and follows the cursor until the results leave the window.
For each account it calls `app.bsky.feed.getAuthorFeed` newest first and stops at the
first post older than the window (reposts are skipped: they are other people's
posts). Every post lands once in `bsky_posts` with the full `postView` JSON as
received (`raw_json`), plus the fields worth indexing: author, `created_at` and
`indexed_at` normalised to UTC, text, language, reply root and parent, embed.
Each pull writes one `bsky_engagement` row per post (likes, reposts, replies,
quotes, snapshot time), and `bsky_matches` records which term found the post.
Posts by a watched account are matched against the set's terms locally (every
quoted phrase and bare word must occur in the text) so the digest can say which
accounts posted about a term. Running `pull` twice stores nothing twice.

Every API response is a capture in the shared `captures` table with tool
`bsky-monitor`: raw JSON at `data/raw/bsky-monitor/<yyyy>/<mm>/<dd>/<sha256>.json`,
a readable extraction (handle, time, URI, counts, text per post) under `data/text/`,
request URL, final URL, status, headers and the UTC capture time. Refusals are
captured too, with their HTML body. The engagement row carries the id of the capture
it was read from, so every number in a digest traces back to bytes on disk.

### Endpoints, hosts and rate limits

Calls go to the public AppView `https://public.api.bsky.app/xrpc/` at one request
per second (the AppView documents 3000 per 5 minutes). Override the host with
`BSKY_APPVIEW`. robots.txt is not consulted for API calls.

Findings from the recorded run, all of which shaped the code:

- `public.api.bsky.app` answers `searchPosts` with an HTML 403 from its CDN edge
  (BunnyCDN) while every other method on the same host works, and `api.bsky.app`
  answers the same search with 200 and no authentication. The tool treats a non-JSON
  401/403 as an edge refusal, retries on `api.bsky.app`, and from then on sends that
  method straight to the fallback for the rest of the process. Both attempts are
  captured, so the refusal is on the record. A network error on the first host takes
  the same fallback without making it sticky.
- `api.bsky.app` refuses every `searchPosts` request that carries a `cursor`
  ("Request forbidden by administrative rules", an HTML 403), on both hosts, while
  the same query with `until=<oldest createdAt of the previous page>` succeeds.
  Search therefore pages with `until` and drops the boundary overlap by URI; the
  presence of a cursor in a response is only used as the "more results" signal.
  Author feeds still page with their cursor, which was not refused.
- The same HTML 403 also appeared on `api.bsky.app` for cursor-free first pages in
  two early pulls and could not be reproduced outside the tool's own request sequence.
  An edge refusal on the fallback host is therefore retried after 5 s and 15 s pauses
  (each attempt captured) before it is reported.
- A JSON `AuthMissing` (401) is an AppView decision, not an edge rule. The tool then
  retries once through the PDS (`BSKY_PDS`, default `https://bsky.social/xrpc/`) with
  the research session from the environment, or reports the error if none is set.
  This path was never exercised live; it is covered by an offline test.

Everything else is reported in `errors` and never raised, so a refused term does not
stop the other terms and accounts in a pull.

### Engagement over time

`snapshot` re-reads likes, reposts, replies and quotes for every stored post created
in the last `--days` days via `app.bsky.feed.getPosts` (25 URIs per call) and appends
a new engagement row per post. Old rows are never altered, so change over time can be
reported: the digest's "movers" section compares a post's latest snapshot with the
newest one at least an hour older (or the one just before it when nothing is that
old), so a pull followed by a snapshot a minute later still shows movement. Posts the AppView no longer returns (deleted, or hidden from the view) get
no new row; they keep their history. Run `pull` and `snapshot` from cron or launchd:

```
15 * * * * cd /path/to/ttw-toolkit && .venv/bin/ttw-bsky pull --set ship-story --since 2h >> data/bsky-cron.log 2>&1
45 */6 * * * cd /path/to/ttw-toolkit && .venv/bin/ttw-bsky snapshot >> data/bsky-cron.log 2>&1
```

### Threads

`thread` takes an `at://` URI or a `https://bsky.app/profile/<handle>/post/<rkey>`
URL, resolves a handle to a DID (captured), calls `getPostThread` with depth and
parent height 100, and stores every post in the thread (parents, the post, all
replies) with an engagement row. Thread posts belong to no set unless a term matched
them, so they show up in `BskyMonitor.posts()` but not in a set's digest.

### Digest

`digest` writes `data/reports/bsky-monitor/<yyyy-mm-dd>_digest-<set>.md`
(`digest-all` when no set is given, one section per set). Per set:

1. posts per hour over the window as a plain text sparkline (` ▁▂▃▄▅▆▇█`, one
   character per hour, scaled to the busiest hour, labelled with the window start and
   end in UTC);
2. new posts since the window start grouped by term, newest first, with author, UTC
   time, text, engagement and a `bsky.app` link;
3. top ten by engagement (likes + reposts + replies + quotes, latest snapshot);
4. watchlist accounts that posted about any term;
5. movers: the five posts whose engagement rose most since the previous snapshot
   (empty until `snapshot` or a second `pull` has run).

The window filters on `created_at`. Times in the body are UTC; the header shows the
run time in local time as well, labelled. Post text is quoted exactly as posted
(whitespace collapsed, cut at 280 characters), including whatever punctuation the
author used; the toolkit's own prose never uses em dashes, quoted evidence is not
edited to match.

## Worked example

The recorded run against the sample watchlist:

```bash
S=ship-story
uv run ttw-bsky watchlist add-term '"AI" "Chinese ship"' --set $S
uv run ttw-bsky watchlist add-term '"nuclear" "chatbot" military' --set $S
uv run ttw-bsky watchlist add-term '"almost started a war"' --set $S
uv run ttw-bsky watchlist add-term '"notification mechanism"' --set $S
uv run ttw-bsky watchlist add-term '"AI hotline"' --set $S
uv run ttw-bsky watchlist add-account bellingcat.com --set $S
uv run ttw-bsky watchlist add-account chinamediaproject.bsky.social --set $S
uv run ttw-bsky pull --set $S --since 7d
uv run ttw-bsky snapshot
uv run ttw-bsky thread "https://bsky.app/profile/bellingcat.com/post/3mvvaryaqas2o"
uv run ttw-bsky digest --set $S --since 7d
```

The digest and a summary of what happened (counts, top posts, the CDN refusal) are
in `data/reports/bsky-monitor/`, see `2026-09-24_recorded-run.md`.

## Python API

The web app calls the monitor in-process:

```python
from ttw_bsky.core import BskyMonitor

mon = BskyMonitor()  # opens data/ttw.db, applies migrations
mon.add_term('"AI hotline"', "ship-story")
mon.add_account("bellingcat.com", "ship-story")
summary = mon.pull("ship-story", since_seconds=7 * 86400)  # PullSummary
mon.snapshot(days=7)  # engagement rows written
mon.thread("at://did:plc:.../app.bsky.feed.post/...")  # ThreadSummary
rows = mon.posts("ship-story", since_seconds=86400)  # sqlite3.Row with likes, reposts,
# replies, quotes, terms (newline-joined)
body, params, counts = mon.digest_markdown("ship-story", since_seconds=86400)
path = mon.write_digest("ship-story", since_seconds=86400)
```

`BskyMonitor(conn=None, fetcher=None, data_dir=None, now=None)` accepts the same
injections as the archiver; `appview`, `fallback_appview`, `pds` and `login` are
extra keyword arguments for tests.

## Tests

```bash
uv run pytest tools/bsky_monitor
```

All tests run offline against fixtures under `tests/fixtures/` (search, author feed,
thread, getPosts and resolveHandle responses in the AppView's shape, plus the CDN
403 page and an `AuthMissing` body) through an in-memory HTTP transport. They cover
dedupe on repeated pull, engagement snapshots that add rows without altering old
ones, the edge-refusal fallback, the research-session path (with a fake login), the
thread walk and the digest. No test touches the network. The fixtures use invented
handles for private individuals; only the two organisations on the sample watchlist
appear under their real handles.

## Out of scope

- Posting, liking, following, or any other write action. The tool only reads.
- The firehose. Phase 2 option: `com.atproto.sync.subscribeRepos` via the `atproto`
  package's `FirehoseSubscribeReposClient` (or the lighter Jetstream client) would
  deliver every post in real time and make keyword matching local instead of
  search-based, at the cost of a long-running process and far more traffic. The
  polling design here is enough for a daily digest.
