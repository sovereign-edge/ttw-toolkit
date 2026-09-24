# ttw-toolkit

A small OSINT research toolkit for a one-person publication (The Three Warfares).
One monorepo, one package per tool under `tools/`, a shared library in `ttw_core/`,
and one SQLite database at `data/ttw.db`.

## Layout

```
ttw-toolkit/
  ttw_core/            shared library: fetch, store, extract, report, timeutil
  ttw_core/migrations/ plain SQL migrations for shared tables
  tools/archiver/      tool 1: article archiver and differ (ttw-archive)
  tests/               ttw_core tests and fixtures (offline only)
  data/                evidence store (raw, text, db are gitignored; reports are committed)
```

## Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --all-packages
```

That creates `.venv` with every tool installed in editable mode. Run a tool with
`uv run ttw-archive ...` or activate the venv and call it directly.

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
- Idempotent commands, resumable jobs, human-readable Markdown reports under
  `data/reports/<tool>/`, machine output in SQLite.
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
| bsky-monitor | `ttw-bsky` | planned |
| official-watch | `ttw-watch` | planned |
| reddit-collector | `ttw-reddit` | planned |
| propagation-tracer | `ttw-trace` | planned |

## License

MIT.
