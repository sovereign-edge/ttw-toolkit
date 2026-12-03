# ttw-toolkit

A small OSINT research toolkit for a one-person publication (The Three Warfares).
One monorepo, one package per tool under `tools/`, a shared library in `ttw_core/`,
and one SQLite database at `data/ttw.db`.

## Layout

```
ttw-toolkit/
  ttw_core/            shared library: fetch, store, extract, report, timeutil
  ttw_core/migrations/ plain SQL migrations for shared tables
  tools/archiver/           tool 1: article archiver and differ (ttw-archive)
  tools/bsky_monitor/       tool 2: Bluesky keyword and account monitor (ttw-bsky)
  tools/reddit_collector/   tool 3: Reddit thread and search collector (ttw-reddit)
  tools/official_watch/     tool 4: official source watcher (ttw-watch)
  tools/propagation_tracer/ tool 5: story propagation tracer (ttw-trace)
  tools/citation_tracer/    tool 6: citation and retelling tracer, who cites whom (ttw-cite)
  tools/story/              cross-tool full-text search and stories (ttw-search, ttw-story)
  tools/evidence/           WARC, manifests, trusted timestamps, export bundles (ttw-evidence)
  tools/app/                local web app over all of the above (ttw-app)
  tools/mcp/                MCP server for the Claude desktop app (ttw-mcp)
  tests/               ttw_core tests and fixtures (offline only)
  data/                evidence store (stays on the operator's machine: all of it is gitignored)
```

## Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --all-packages
```

That creates `.venv` with every tool installed in editable mode. Run a tool with
`uv run ttw-archive ...` or activate the venv and call it directly.

Headless browser captures (the rendered DOM plus a full-page screenshot, for sites
that build the article client-side) are optional:

```bash
uv sync --all-packages --extra browser
uv run ttw-archive browser
```

Playwright drives the installed Google Chrome. Without one, `uv run playwright install
chromium` downloads Playwright's own build. `TTW_BROWSER_DISABLED=1` switches browser
captures off everywhere.

To use everything from one place, start the local web app:

```bash
uv run ttw-app
```

It serves http://127.0.0.1:8765/ (localhost only) with one page per tool, a job
queue for long commands, and a reader for every report. See [tools/app](tools/app/README.md).

To use the toolkit from a normal chat in the Claude desktop app, register the MCP
server described in [tools/mcp](tools/mcp/README.md); it runs locally over stdio.

## Conventions

- Every capture stores raw bytes exactly as received under
  `data/raw/<tool>/<yyyy>/<mm>/<dd>/<sha256>.<ext>`, plus a SHA-256, a plain-text
  extraction, request and final URL, status, headers, and a UTC capture timestamp.
  Raw files are never modified after writing.
- UTC everywhere. Reports label local time explicitly when they show it.
- No publication credentials. Any API key belongs to a separate research account and
  comes from environment variables (`.env` is gitignored; see `.env.example`).
- Per-host rate limit of one request every two seconds by default, a plain user agent
  (`ttw-toolkit/<version> (research; contact via repo)`), and robots.txt is honoured.
  Sites that refuse automated access are recorded as refusals, not retried aggressively.
  The rate limit is kept in small per-host files under `data/locks/hosts`, so it holds
  across processes: a job started in the web app, a scheduled run and the connector
  together still send at most one request per interval to a host. (The Reddit client
  keeps its own pace through praw and is not part of this.)
- `TTW_OFFLINE=1` (in the environment or `.env`) is a kill switch: nothing the toolkit
  owns sends a request to any host but this machine. A command that would contact a site
  stops with an explanation and records nothing, the web app says so on every page,
  scheduled runs skip their network steps (they stay due), and the daily brief reports
  those runs. Loopback addresses stay allowed. Every test run sets it, so a test or a
  snippet that reaches for the real network fails instead of reaching a site; set it
  yourself when running code you are not sure about.
- A browser capture is a second kind of capture, not a way around a refusal: it runs
  under the same robots.txt and rate-limit rules, the browser's user agent carries the
  toolkit token, a 403 stays a refusal, and nothing renders a refused URL on its own.
  Unlike a plain fetch it loads the page's scripts and third-party resources, so the
  hosts a page embeds see a request; `TTW_BROWSER_BLOCK_THIRD_PARTY=1` confines requests
  to the page's own domain.
- Idempotent commands, resumable jobs, human-readable Markdown reports under
  `data/reports/<tool>/`, machine output in SQLite.
- Reports are not part of this repository. The tool READMEs describe recorded runs and
  name their report files; those files live in the operator's `data/reports/` only.
- Tests run offline against fixtures. No test touches the network.

## Development

```bash
uv run pytest
uv run ruff check .
```

## Tools

| Tool | Command | Status |
| --- | --- | --- |
| [archiver](tools/archiver/README.md) | `ttw-archive` | built |
| [bsky-monitor](tools/bsky_monitor/README.md) | `ttw-bsky` | built |
| [telegram-collector](tools/telegram_collector/README.md) | `ttw-telegram` | built (public channel previews, no account) |
| [official-watch](tools/official_watch/README.md) | `ttw-watch` | built |
| [reddit-collector](tools/reddit_collector/README.md) | `ttw-reddit` | built (live use needs research credentials) |
| [propagation-tracer](tools/propagation_tracer/README.md) | `ttw-trace` | built |
| [citation-tracer](tools/citation_tracer/README.md) | `ttw-cite` | built |
| [domain-intel](tools/domain_intel/README.md) | `ttw-domain` | built (RDAP, DNS, certificates, hosting over time, opsec check) |
| [story](tools/story/README.md) | `ttw-search`, `ttw-story` | built |
| [evidence](tools/evidence/README.md) | `ttw-evidence` | built |
| [runner](tools/runner/README.md) | `ttw-run` | built (schedule, opsec gate, launchd plist) |
| [brief](tools/brief/README.md) | `ttw-brief` | built (one cross-tool page per window: signals, collection problems, counts) |
| [app](tools/app/README.md) | `ttw-app` | built |
| [mcp](tools/mcp/README.md) | `ttw-mcp` | built |

## License

MIT © 2026 Sovereign Edge Inc. See [LICENSE](LICENSE).
