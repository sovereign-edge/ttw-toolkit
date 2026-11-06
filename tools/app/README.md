# app (`ttw-app`)

One local web app over the whole toolkit. It runs on your machine, binds to
localhost only, and is a thin layer over each tool's Python API: every button does
exactly what the matching CLI command does, against the same `data/ttw.db`.

## Install and run

From the repo root:

```bash
uv sync --all-packages
uv run ttw-app
```

That starts the server on http://127.0.0.1:8765/ and opens a browser tab. Options:
`--port`, `--host` (keep it local), `--no-browser`, `--reload` (development).

## Pages

| Page | What it does |
| --- | --- |
| Dashboard | Counts across tools, recent jobs, latest reports. |
| Archiver | Track URLs, capture (plain or in a headless browser with a screenshot), run due captures, upload a browser-saved copy, submit to Wayback, view diffs, write reports. |
| Bluesky | Watchlist sets (terms and accounts), pull, engagement snapshot, thread capture, digest, stored posts with engagement. |
| Telegram | Watchlist sets (public channels and terms), pull, in-channel search, single post capture, digest, stored posts with views, forwards, edits and removals; channels with subscriber counts. |
| Official sources | Sources with enable/disable and verification state, alert rules, run, new items, alert hits, failures, pair check for language editions, digest. |
| Reddit | Credentials status, search (live or fixtures), thread fetch, tracked threads with score history, comment trees, anonymised or named reports, digest. |
| Propagation | Cases, provider status, search for pickups, capture, import refused pickups, build the mutation ledger, timeline and report. |
| Domains | Domains under watch (added by hand or from a case), lookups as jobs, per-domain profile with the change log, shared infrastructure across a label, the operator opsec check and checklist. |
| Stories | Story objects linking captures, posts, official items and pickups across tools; auto-link; cross-tool timeline and report. |
| Search | Full-text search over every capture, post, comment, item, claim and report (trigram index, works for Chinese). |
| Evidence | WARC backfill and digest checks, daily sha256 manifests, RFC 3161 timestamps, verification, export bundles. |
| Brief | One page across every tool for a window (24 hours, 48 hours, 7 days, or since the last written brief): signals and collection problems on top, counts per area, detail tables with links into each tool. Reads only; a button writes it as a report. The dashboard shows the two top counts for the last 24 hours. |
| Schedule | Every periodic step with its interval, arguments and last outcome; change them, run what is due or everything now, set the opsec gate, read the run history, copy the launchd plist. |
| Jobs | Long commands run one at a time in a background worker; each job has a log. |
| Reports | Every Markdown report the tools wrote, rendered; raw view for pasting. |
| Settings | Data directory, database, evidence file counts, which research credentials are present, installed tools. |

## How jobs work

Anything that touches the network (capture, pull, run, search) is queued as a job
and executed by a single worker thread, so the shared SQLite database and the
per-host rate limiters behave exactly as they do from the command line. The Jobs
page refreshes itself while something is running. Queued jobs do not survive a
restart; they are marked abandoned so nothing looks like it is still running.

Actions that only read the database (writing a report or digest, viewing a diff)
run inline and redirect to the result.

## Evidence and privacy

The app adds nothing to the evidence chain that the CLIs do not: uploads go through
the same import path (the temporary upload file is deleted after the raw capture
is written), and all timestamps are UTC. No credentials are stored or displayed;
the Settings page only shows whether a variable is set.

## Tests

```bash
uv run pytest tools/app
```

Tests run the app against a temporary data directory with FastAPI's test client.
No test touches the network.
