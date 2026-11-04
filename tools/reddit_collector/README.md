# reddit-collector (`ttw-reddit`)

Collect Reddit posts and full comment trees for threads matching a search or a list
of URLs, with scores and timestamps, so a story's Reddit reception can be reported
with numbers rather than impressions. Re-snapshots tracked threads on a schedule and
writes Markdown reports with the top comments, the comments worth fact-checking, and
the comments that claim first-hand knowledge.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-reddit --help
```

## Credentials (a dedicated research account, never the publication's)

Live commands use the official Reddit API through `praw` with a script-type app.

1. Log in to Reddit as the research account (not the publication's account).
2. Open <https://www.reddit.com/prefs/apps>, choose "create another app", type
   "script", any name, redirect URI `http://localhost:8080`.
3. Copy the client id (under the app name) and the secret into the environment,
   for example in the repo's gitignored `.env`:

```bash
export REDDIT_CLIENT_ID=...
export REDDIT_CLIENT_SECRET=...
export REDDIT_USER_AGENT="ttw-toolkit/0.1 reddit-collector (research; contact via repo)"
# Only if read access turns out to require a login for your app:
# export REDDIT_RESEARCH_USERNAME=...
# export REDDIT_RESEARCH_PASSWORD=...
```

The tool runs read-only: it never posts, votes or messages. With the three required
variables missing, every command that needs the network exits with one line naming
the variables and the registration page; `report`, `digest`, `list` and `run` with
nothing due keep working from the database.

Rate limits: `praw` handles Reddit's per-minute backoff. On top of that every
invocation has a hard cap on HTTP requests (`--request-cap`, default 500). When the
cap is reached the command stops cleanly, keeps what it already stored, prints
"stopped cleanly: request cap reached", and the next invocation carries on.

## Usage

```
ttw-reddit [--fixtures DIR] [--request-cap N] <command>

ttw-reddit search "<query>" [--subs r/a,r/b] [--since 7d] [--limit 100]
ttw-reddit thread <url|id> [--depth all]
ttw-reddit track <url|id> [--every 12h]      re-snapshot scores and new comments
ttw-reddit untrack <url|id>
ttw-reddit run                               snapshot all tracked threads that are due
ttw-reddit list                              tracked threads with latest scores
ttw-reddit report <url|id> [--anonymise]     Markdown: post, stats over time, top comments, claims
ttw-reddit digest [--since 24h] [--no-anonymise]   across all tracked threads (anonymised by default)
```

`<url|id>` is a bare id (`1nkq7xa`), a fullname (`t3_1nkq7xa`), a `redd.it` link, a
permalink, or any `/comments/<id>/` URL on old, new or np Reddit.

`--fixtures DIR` replaces the Reddit API with JSON files from a directory (see
"Fixtures" below). It exists for tests, demos and the recorded run, and needs no
credentials.

### What a snapshot stores

Every `search` result and every `thread` fetch is one snapshot:

- The raw JSON as returned by the API (the submission dict, plus the comment dicts for
  a thread fetch), serialised with sorted keys and `ensure_ascii=False`, written once
  to `data/raw/reddit-collector/<yyyy>/<mm>/<dd>/<sha256>.json` and never modified.
- A `captures` row (shared table): request URL, final permalink, status, rate-limit
  headers, SHA-256, capture time in UTC, and a plain-text rendering of the thread
  under `data/text/`.
- `reddit_posts` and `reddit_comments` rows, upserted to the latest state with a
  `first_seen_at` that is set once. Each row keeps its own `raw_json`.
- `reddit_post_stats` and `reddit_comment_stats` rows, one per snapshot, appended and
  never updated or deleted. That is the score history the reports draw on.

Running the same command twice at a later time appends a snapshot; it never
duplicates a post or a comment. Two snapshots in the same second are one snapshot.

### Search

`search` uses Reddit's own search over the listed subreddits (joined with `+`), sort
"top", with the coarsest Reddit time filter that covers `--since` and then an exact
filter on the post's creation time. Results are stored as posts with a stats row but
no comments; `track` or `thread` fetches the tree.

### Tracking and scheduling

`track --every 12h` fetches the thread if it was never fetched and registers it.
`run` re-fetches only the threads whose interval has elapsed since their last run,
prints nothing when nothing is due, and is safe to call hourly from cron or launchd:

```
0 * * * * cd /path/to/ttw-toolkit && .venv/bin/ttw-reddit run >> data/reddit-cron.log 2>&1
```

`thread --depth 3` keeps comments up to depth 3; the whole tree is still fetched,
because `praw` expands "load more" links in one pass and each expansion counts
against the request cap.

### Reports

`report` writes `data/reports/reddit-collector/<date>_<id>-<title-slug>.md`
(`-anon` suffix when anonymised) with:

- the post's metadata and latest numbers;
- the score history: one row per snapshot with score, upvote ratio, the API's comment
  count and the number of comments stored by then;
- comments over time: new comments per hour by creation time;
- the ten highest-scored comments in full, with permalinks;
- "Claims to check": comments containing a URL or a number, since those are the ones
  worth verifying, with the URLs and numbers pulled out;
- "Possible first-hand claims": comments matching phrases such as "I was", "I work",
  "source:" and "I can confirm" (the full list is in `claims.py`). This is a
  heuristic flag for manual review, never a statement that the claim is true.

`digest` writes `<date>_digest.md` across all tracked threads: a summary table with
the score change over the window, new comments in the window, and per thread the top
three new comments, snipped to 280 characters, plus a count of new comments flagged
as first-hand.

### Anonymisation

Author names are stored as the API gives them so a report can attribute a comment.
`report --anonymise` and the digest (by default; `--no-anonymise` to keep names)
replace usernames with `user_1`, `user_2`, ... in order of first appearance: the post
author first, then comment authors by `(created_utc, id)`. Because that order does
not depend on scores or on when a comment was fetched, the same stored data gives the
same mapping on every run, and a new comment only ever adds a label at the end.
`[deleted]`, `[removed]` and `AutoModerator` are kept as they are. `u/name` mentions
of mapped users inside comment text are replaced too. The digest builds one mapping
across all its threads (posts by creation time, then their comments), so a user who
appears in two tracked threads gets one label in the digest; that label can differ
from the one in a single-thread report.

## Worked example

```bash
Q='"AI" "Chinese ship" CNN'
S=r/CredibleDefense,r/LessCredibleDefence,r/geopolitics,r/OSINT,r/worldnews,r/technology
uv run ttw-reddit search "$Q" --subs $S --since 7d          # results by score
uv run ttw-reddit track 1nkn8ab --every 12h                  # top three results
uv run ttw-reddit track 1nkm5rt --every 12h
uv run ttw-reddit track 1nkq7xa --every 12h
uv run ttw-reddit run                                        # later, from cron
uv run ttw-reddit report 1nkq7xa
uv run ttw-reddit report 1nkq7xa --anonymise
uv run ttw-reddit digest --since 24h
```

### Recorded run: fixtures, not live

No Reddit credentials were available when this tool was built, so the recorded run in
`data/reports/reddit-collector/` was made with `--fixtures
tools/reddit_collector/tests/fixtures/reddit` against hand-written fixture threads
about the sample story (the CNN report that an AI tool produced false intelligence
about a Chinese ship). The numbers, usernames and comments in those reports are
fictional and are there to exercise the tool, not to describe Reddit. The summary is
in `<date>_recorded-run.md`. A live run needs the environment variables above and
the same commands without `--fixtures`.

## Fixtures

`tests/fixtures/reddit/` holds one JSON file per submission snapshot:
`<id>.json`, `<id>.2.json`, `<id>.3.json`, each with a `submission` dict and a
`comments` list shaped like the praw attribute dicts. Successive fetches of a post
advance to the next snapshot and stay on the last one, so `track` then `run` shows
changing scores and new comments. The CLI carries that count across invocations by
counting thread snapshots already in the database. The fixture search matches every
quoted phrase and word of the query against title plus selftext, honours the
subreddit list and the time filter, and orders by score.
Fixture mode runs on a fixed clock (`FIXTURE_NOW`, 2026-09-23 12:00 UTC, the day the
threads were written) rather than the wall clock, and the collector shares it, so
`--since 7d` keeps matching the sample threads and their capture timestamps stay
visibly sample data.

## Python API

Other tools and the web app call the collector in-process:

```python
from ttw_reddit.core import RedditCollector
from ttw_reddit.client import FixtureClient

rc = RedditCollector()  # opens data/ttw.db, applies migrations,
# builds a praw client from the environment on first use
rc = RedditCollector(client=FixtureClient("tools/reddit_collector/tests/fixtures/reddit"))
present, why = rc.credentials_status()
rows = rc.search('"AI" "Chinese ship" CNN', ["r/OSINT"], since_seconds=7 * 86400, limit=100)
post = rc.thread("https://redd.it/1nkq7xa")
rc.track("1nkq7xa", every="12h")
rc.run()
rc.untrack("1nkq7xa")
rc.tracked()
rc.posts()
rc.post("1nkq7xa")
rc.comments("1nkq7xa")
rc.stats_history("1nkq7xa")
body, params, counts = rc.report_markdown("1nkq7xa", anonymise=True)
path = rc.write_report("1nkq7xa", anonymise=True)
body, params, counts = rc.digest_markdown(since_seconds=86400, anonymise=True)
path = rc.write_digest()
rc.resolve("https://www.reddit.com/r/OSINT/comments/1nkw3pz/x/")  # "1nkw3pz"
```

Network methods raise `ttw_reddit.client.CredentialsMissing` when no client was
injected and the variables are absent. `rc.cap_hit` is set when the last command
stopped at the request cap.

## Tests

```bash
uv run pytest tools/reddit_collector
```

Everything runs offline against the fixtures: the fixture submission and comment
forest, anonymisation stability across runs and snapshots, the request cap stopping a
run cleanly, stats snapshots being append-only, report and digest rendering, the CLI,
and the credentials-missing path. No test touches the network.

## Out of scope

Posting or voting; old Reddit HTML scraping; Pushshift or other third-party archives.
