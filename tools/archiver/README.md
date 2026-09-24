# archiver (`ttw-archive`)

Preserve what a web page said at a given moment, submit it to the Internet Archive,
re-check it on a schedule, and report any change in its article text. Answers the
question "was this article edited after publication?" with evidence.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-archive --help
```

No credentials are needed. The tool never logs in anywhere.

## Usage

```
ttw-archive add <url> [--label TEXT] [--every 6h]   register, capture now, record earliest Wayback snapshot
ttw-archive capture <url|id>                        capture now
ttw-archive run                                     capture everything whose interval has elapsed
ttw-archive diff <url|id> [--from ID --to ID]       text diff (default: previous vs latest)
ttw-archive list [--changed]                        tracked URLs; --changed shows only edited ones
ttw-archive wayback <url|id>                        Save Page Now; record the archive URL
ttw-archive import <file.html> --url <url>          enter a browser-saved copy into the evidence chain
ttw-archive report <url|id>                         Markdown timeline of captures, diffs, snapshots
```

`<url|id>` is the exact URL as registered, or the numeric id shown by `list`.

### What a capture stores

Each capture goes through `ttw_core.fetch` and lands in the shared `captures` table:
raw bytes exactly as received at `data/raw/archiver/<yyyy>/<mm>/<dd>/<sha256>.<ext>`,
the SHA-256, extracted text at the mirrored path under `data/text/`, request URL,
final URL after redirects, HTTP status, response headers as JSON, and the capture
time in UTC. Raw files are never modified after writing.

### How change detection works

The diff is on extracted article text (trafilatura, falling back to readability),
not raw HTML, so advert and template churn is ignored. Text is split into
sentences, compared with `difflib.unified_diff`, and stored in `text_diffs`.
A capture is flagged as changed only when more than 20 characters (after whitespace
normalisation) were added or removed, but the full diff is always stored, so a
changed number or a dropped word is still visible in `diff` and `report`.

### Scheduling

`add --every 6h` sets an interval. `run` captures only the tracked URLs whose
interval has elapsed since their last capture, prints nothing when nothing is due,
and is safe to call every hour from cron or launchd:

```
0 * * * * cd /path/to/ttw-toolkit && .venv/bin/ttw-archive run >> data/archiver-cron.log 2>&1
```

### Refusals and manual import

If a site blocks automated access (robots.txt disallow, or an HTTP 401/403/429/451),
the refusal is recorded as a capture with its status and a note, the site is not
retried until its next scheduled interval, and the tool prints a one-line instruction
for manual capture. Open the page in a browser, save it as a complete HTML file, then:

```bash
uv run ttw-archive import saved.html --url https://example.com/story --captured-at 2026-09-23T14:00:00Z
```

The import enters the same evidence chain with the note `manual_import: <filename>`
and is diffed against the previous capture with text. Importing the same file twice
is a no-op.

### Wayback

`add` queries the availability API for the earliest existing snapshot so that
pre-existing versions are known. `wayback` submits the URL to Save Page Now and
records the returned archive URL and timestamp in `wayback_snapshots`, linked to the
latest capture. Both are API calls, so robots.txt is not consulted for archive.org;
the rate limiter still applies.

## Worked example

```bash
uv run ttw-archive add "https://www.fmprc.gov.cn/eng/xw/fyrbt/202609/t20260921_12027763.html" --label mfa-2026-09-21 --every 6h
uv run ttw-archive add "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship" --label cnn-ai-ship
# CNN refuses automated fetch; save the page from a browser and import it:
uv run ttw-archive import ~/Downloads/cnn-ai-ship.html --url "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
uv run ttw-archive wayback mfa-2026-09-21
uv run ttw-archive run
uv run ttw-archive list --changed
uv run ttw-archive report 1
```

The report lands at `data/reports/archiver/<yyyy-mm-dd>_<label>.md`: a header, a
table of captures (id, UTC time, status, short sha256, kind, changed yes/no), one
section per diff with the unified diff in a code block, then Wayback links. The
recorded run for the three sample URLs is in `data/reports/archiver/`.

## Python API

Other tools call the archiver in-process rather than via a subprocess:

```python
from ttw_archiver.core import Archiver

arch = Archiver()  # opens data/ttw.db, applies migrations
tracked, outcome, earliest = arch.add(url, label="mfa")
outcome = arch.capture(tracked)  # CaptureOutcome: capture_id, kind, status, changed, ...
arch.wayback_save(tracked)
path = arch.write_report(tracked)
```

## Tests

```bash
uv run pytest tools/archiver
```

All tests run offline against fixtures under `tests/fixtures/` using an in-memory
HTTP transport. No test touches the network.

## Out of scope

- JavaScript rendering. Pages that only render client-side will capture their
  server HTML. A headless browser step can be added later behind the same
  `Fetcher` interface.
- PDF pages and authenticated pages.
