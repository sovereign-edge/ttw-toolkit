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
ttw-archive add <url> [--label TEXT] [--every 6h] [--browser]
                                                    register, capture now, record earliest Wayback snapshot
ttw-archive capture <url|id> [--browser|--no-browser]
                                                    capture now; --browser renders in a headless browser
ttw-archive browser                                 can headless browser captures run here?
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

### Browser captures

A plain fetch stores the server HTML. A site that builds its article client-side
serves an empty shell, and the capture's extracted text is a few words. When that
happens and a browser is available, the capture prints a hint:

```
Thin text (41 chars): the page may render client-side. A headless browser capture stores the rendered DOM and a screenshot:
  ttw-archive capture 7 --browser
```

`--browser` renders the page in headless Chrome (Playwright; see the root README for
the optional install) and stores two captures: the DOM as rendered, kind `browser`,
with extracted text that is diffed like any fetch, and a full-page PNG, kind
`screenshot`, whose `parent_capture_id` points at the browser capture. Both get WARC
records. `add --browser` sets the URL's `browser` flag so every scheduled `run`
renders it too; `capture --no-browser` forces a plain fetch for one capture.

What a browser capture does not do:

- It does not get past a refusal. robots.txt is checked with the same rules, the
  per-host rate limiter is shared, the browser's user agent ends with the toolkit
  token, and a 401/403/429/451 is recorded as a refusal with `(browser)` in the note.
  The tool never renders a refused URL on its own.
- It is not a plain fetch. The browser runs the page's scripts and loads images, fonts
  and embeds, so every host the page uses sees a request from this machine.
  `TTW_BROWSER_BLOCK_THIRD_PARTY=1` aborts requests outside the page's own site: the
  address asked for and the address the page settled on. A redirect is followed before
  it can be inspected, so the first hop of a redirect to another site still goes out.
- Its text differs from the server HTML at embeds, like a browser-saved copy (see the
  caveat below), so a diff between a fetch and a browser capture shows that.
- With `TTW_OFFLINE=1` it renders loopback addresses only, and aborts every request the
  page makes to anywhere else. Chrome's own background traffic is outside the toolkit's
  control; headless Playwright turns most of it off.

What is stored is what the reader ended on. A page that replaces itself after loading
(a script or a meta refresh sending the reader on) is recorded with the address, status
and headers of the last document, so a hop that ends on a 403 page is a refusal, not a
capture of the first page; the note says the page replaced itself and the earlier
documents are in the redirect history. The stored body is the DOM serialised as UTF-8,
whatever the server sent, so the headers that described the server's bytes (type and
charset, length, encoding, validators) are kept under `x-ttw-original-*` and the stored
`content-type` says UTF-8. A screenshot that fails is a note on a good capture, not an
error. A page whose script never yields is given up on after a few seconds, and a server
that never answers leaves no blank page behind. Only `http` and `https` addresses can be
tracked or rendered.

### Refusals and manual import

If a site blocks automated access (robots.txt disallow, or an HTTP 401/403/429/451),
the refusal is recorded as a capture with its status and a note, the site is not
retried until its next scheduled interval, and the tool prints a one-line instruction
for manual capture. Open the page in a browser, save it as a complete HTML file, then:

```bash
uv run ttw-archive import saved.html --url https://example.com/story --captured-at 2026-09-23T14:00:00Z
```

The import enters the same evidence chain with the note `manual_import: <filename>`
and is diffed against the neighbouring capture in capture time. Importing the same
file twice is a no-op. `--captured-at` lets you backdate a copy obtained elsewhere
(a Wayback snapshot, a copy someone sent you); the timeline and the default diff are
ordered by capture time, so a backdated import slots in before later live captures.
Manual imports never touch the schedule, so a backdated import does not make the URL
due for `run`.

Two caveats learned from the recorded run:

- A browser-saved copy is the rendered DOM, not the server HTML. Embedded social
  posts are a common difference: the server HTML carries the embed's fallback text,
  the rendered page replaces it with an iframe, so the diff shows the embed text as
  "removed". Read a diff between a fetch and a manual import with that in mind.
- A browser on a European IP may get a site's "unavailable for legal reasons" page
  (CNN does this) while the plain fetch gets the article. Check the saved copy is the
  article before importing it.

### Wayback

`add` queries the availability API for the earliest existing snapshot so that
pre-existing versions are known. `wayback` submits the URL to Save Page Now and
records the returned archive URL and timestamp in `wayback_snapshots`, linked to the
latest capture. Both are API calls, so robots.txt is not consulted for archive.org;
the rate limiter still applies.

Every submission, successful or not, is logged in `wayback_attempts` with the method
used (`spn2` or `anonymous`) at the start of its detail, and failed ones appear in the
report, so a failed archive never looks like an absence of attempts.

#### Anonymous Save Page Now

Without credentials, `wayback` issues a plain GET to `web.archive.org/save/<url>`.
That endpoint is rate limited per IP and answers 429 (quota spent) or 500
(overloaded) fairly often, and a shared VPN exit spends the quota quickly (the
recorded run of 2026-09-24 failed six times this way). The tool does not retry those,
since retrying burns quota. Run `wayback` again later, or use SPN2.

#### Authenticated Save Page Now (SPN2)

With a research account's S3-style keys the tool uses the SPN2 API instead. Obtain
the keys at <https://archive.org/account/s3.php> while logged in to the research
account (never a publication account), then put them in `.env` or the environment:

```
WAYBACK_ACCESS_KEY=...
WAYBACK_SECRET_KEY=...
```

`wayback` then POSTs `url=<url>&capture_all=1` to `https://web.archive.org/save`
with `Authorization: LOW <access>:<secret>`, receives a `job_id`, and polls
`https://web.archive.org/save/status/<job_id>` with a growing wait (5 s, 7.5 s, ...
capped at 30 s, at most 20 polls, on top of the per-host rate limiter) until the
job reports `success` (archive timestamp and original URL) or `error` (the message
is stored in the attempt detail). A job still pending after 20 polls is recorded as
such; re-run `wayback` later, the Internet Archive keeps working on it. Requests
to archive.org are API calls, so robots.txt is not consulted for them. The keys are
only ever sent to `web.archive.org`.

#### archive.today

archive.today (archive.ph) is deliberately not supported. It has no API, its submit
form sits behind bot challenges, and its terms discourage automation; submit there by
hand if a second archive is wanted and import the result with `import --captured-at`.

To bring an existing Wayback snapshot into the evidence chain, download it with the
`id_` flag (original bytes, no Wayback toolbar) and import it backdated:

```bash
curl -A "ttw-toolkit (research)" -o snapshot.html \
  "https://web.archive.org/web/20260918172910id_/https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
uv run ttw-archive import snapshot.html --url "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship" --captured-at 2026-09-18T17:29:10Z
```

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
section per diff with the unified diff in a code block, then Wayback links and any
failed Save Page Now submissions. The recorded run for the three sample URLs is in
`data/reports/archiver/`, with a summary in `2026-09-24_recorded-run.md`.

## Python API

Other tools call the archiver in-process rather than via a subprocess:

```python
from ttw_archiver.core import Archiver

arch = Archiver()  # opens data/ttw.db, applies migrations
tracked, outcome, earliest = arch.add(url, label="mfa")
outcome = arch.capture(tracked)  # CaptureOutcome: capture_id, kind, status, changed, ...
outcome = arch.capture(tracked, browser=True)  # kind "browser"; outcome.screenshot_capture_id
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

- Interaction. A browser capture loads the page and waits for the network to settle;
  it does not click, scroll, log in or dismiss consent walls.
- PDF pages and authenticated pages.
