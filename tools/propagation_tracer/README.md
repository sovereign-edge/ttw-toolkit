# propagation-tracer (`ttw-trace`)

Given one origin article, find its pickups across languages and countries, date them
with GDELT's first-seen timestamps, capture every pickup as evidence, and build a
mutation ledger comparing each pickup's claims with the origin. Automates what was
done by hand for "Four Sources (We're Told), Thirty Outlets, One Story".

Everything the ledger produces is a candidate list for human verification, not a
finding. The rules are deliberately simple and deterministic (spaCy small models,
string matching, a short alias table) so that a reader can see why each row exists.
No LLM is called inside the tool.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-trace --help
```

The spaCy models `en_core_web_sm` and `zh_core_web_sm` (3.8.0) are pinned in this
package's `pyproject.toml` and installed by `uv sync`. No credentials are needed for
the default provider (GDELT).

## Usage

```
ttw-trace new <origin_url> --slug <name> [--import saved.html]   register a case, capture the origin, extract claims
ttw-trace search <slug> --terms "<t1>" --terms "<t2>" [--langs en,zh,zh-TW] [--days 7]
ttw-trace add <slug> <url> [--first-seen ISO] [--lang zh]         register a pickup found by hand
ttw-trace capture <slug> [--limit N]                              fetch and store every found pickup
ttw-trace import <slug> <url> <saved.html>                        enter a browser-saved copy of a blocked pickup
ttw-trace ledger <slug> [--min-shared 2]                          build the mutation ledger
ttw-trace timeline <slug>                                         Markdown and CSV timeline of pickups
ttw-trace report <slug>                                           full Markdown report
ttw-trace cases                                                   list cases
ttw-trace providers                                               which search providers are available
```

Every command is idempotent: running it twice does not duplicate rows. `capture` can
be interrupted and rerun; pickups that already have a capture are skipped.

### new: the origin and its claims

The origin is tracked and captured through the archiver (`ttw_archiver.core.Archiver`),
so it lands in the shared `captures` table with raw bytes, SHA-256, extracted text and
headers, and can be re-checked with `ttw-archive` later. If the site refuses the
automated fetch, `new` prints the manual instruction and exits with code 2; save the
page from a browser and rerun with `--import saved.html`. If the URL was already
captured by the archiver with text, that text is reused rather than fetched again.

Claims are extracted from the origin's text with spaCy: the text is split into
sentences (rule-based sentencizer, so results are reproducible), and every sentence
with at least one entity of a useful label (ORG, GPE, LOC, NORP, PERSON, DATE,
CARDINAL, QUANTITY, MONEY, FAC, PRODUCT, EVENT) or a quoted span becomes a claim.
Entities are stored as JSON with label, surface text and a normalised form (lowercase,
no leading "the", number words as digits, alias table applied: US = U.S. = United
States, PRC = China, SOCPAC = US Special Operations Command Pacific, 美国 = United
States, and so on; see `ALIASES` in `claims.py`). Quoted spans (straight and curly
double quotes, and Chinese 「 」『 』) are entities of label QUOTE. The origin language
comes from the capture's `lang` column, defaulting to `en`.

### search: finding pickups

`search` runs every available provider and records each hit as a pickup with URL,
outlet (domain), language, country, first-seen time (UTC), and the provider. Every
raw API response is stored as a capture under `data/raw/propagation-tracer/`, and each
request is logged in `trace_searches` with its capture id and HTTP status.

Terms are sent one request at a time. A term containing Chinese characters is only
sent to Chinese-language sources; Latin-script terms go to every requested language
(an English phrase can appear verbatim in a Chinese article). Wrap exact phrases in
double quotes, as GDELT expects: `--terms '"almost started a war"'`.

GDELT quirks learned the hard way:

- GDELT rejects any unquoted keyword shorter than three characters ("AI", 核) with the
  message "Your search contained a keyword that was too short", delivered as HTTP 200
  with a text body. The tool validates terms before sending and reports the reason
  instead of wasting a request; write `"artificial intelligence"` or `chatbot` rather
  than `AI`, and use multi-character Chinese words (核武器 rather than 核).
- GDELT allows one request every five seconds per IP. The tool spaces requests at
  five seconds, and on a 429 waits 15, 30 and then 60 seconds before giving up on that
  request. On a shared VPN exit IP other users' traffic counts against the same limit,
  and the API can stay closed for a long time; the 429 responses are stored as
  captures and reported as errors, never silently dropped.
- GDELT does not distinguish Traditional from Simplified Chinese. `zh-TW` is queried
  as `sourcelang:chinese` and then post-filtered: a hit is marked `zh-TW` when its
  title contains Traditional-only characters (國 軍 這 為, and none of their
  Simplified forms) or when its source country is Taiwan, Hong Kong or Macau. The rule
  that fired is stored in `lang_rule`. Asking for `zh` alone drops those hits; asking
  for `zh-TW` alone keeps only them; asking for both keeps everything, labelled.

The origin URL itself is never recorded as a pickup.

### capture and import

`capture` fetches every pickup without a capture, in first-seen order, through the
archiver: robots.txt is honoured, the per-host rate limit applies, and a refusal
(robots disallow, 401, 403, 429, 451) is recorded as a capture with the site's own
response and a note, and the command prints the manual instruction:

```bash
uv run ttw-trace import ai-ship https://example.com/story ~/Downloads/story.html
```

Pickup captures live under the archiver's tool name (`data/raw/archiver/...`, tool
`archiver` in `captures`), because that is the tool that fetched them; the pickup row
in `trace_pickups` links to the capture id. A pickup's wire flag is set from its
title and outlet at search time and refined from the first 400 characters of the
captured text (AFP, Reuters, AP, Associated Press, Xinhua, 新华, 新華, 法新社, 路透).

### ledger: the mutation ledger

For every captured pickup in the origin's language:

- Additions: pickup sentences containing an entity (organisation, place, nationality,
  person, facility, product, event, number) whose normalised form appears nowhere in
  the origin, neither as an entity nor as plain text. One row per sentence and entity.
- Omissions: origin claims with no pickup sentence sharing at least `--min-shared`
  entities (default 2; a claim with fewer entities needs all of them).
- Attribution changes: pickup sentences with "according to", "confirmed", "sources",
  "reported" or the Chinese 据, 報道, 消息人士, 证实, 表示, whose nearest attribution
  (the closest ORG or PERSON entity, or a generic "sources", "officials", 知情人士)
  is not among the origin's own attributions.
- Quote check: quoted spans (10 or more characters, 4 for Chinese) that do not appear
  verbatim in the origin, after case and quote-mark normalisation.

Pickups in another language get one row of kind `manual_comparison_required`. The
ledger is rebuilt from scratch on each run, so it never accumulates duplicates.

The report shows one table per pickup and a summary table of additions that recur
across two or more pickups (the "SOCPAC analyst" and "bound for Iran" pattern), with
their surface forms. Read it as a list of places to look, not as a result: the small
spaCy models mislabel entities now and then (a strait as a PERSON, "AI" as a GPE),
and an "omission" often just means the pickup is a short summary.

### timeline

`timeline` writes `<date>_<slug>-timeline.md` and `<date>_<slug>-timeline.csv` next to
each other under `data/reports/propagation-tracer/`. CSV columns:
`first_seen_utc, hour_utc, lang, country, outlet, url, is_wire, captured` where
`captured` is `yes`, `no` (not attempted yet), `refused` or `error`. The Markdown has
the same table plus a pickups-per-hour table.

## Worked example

```bash
uv run ttw-trace new "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship" --slug ai-ship
uv run ttw-trace search ai-ship \
  --terms '"artificial intelligence" Chinese ship nuclear' \
  --terms '"almost started a war"' \
  --terms '人工智能 中国船 核武器' \
  --terms '人工智慧 中國船 登船' \
  --langs en,zh,zh-TW --days 7
uv run ttw-trace capture ai-ship
# a site refused; save it from a browser and import it
uv run ttw-trace import ai-ship https://blocked.example/story ~/Downloads/story.html
uv run ttw-trace ledger ai-ship
uv run ttw-trace timeline ai-ship
uv run ttw-trace report ai-ship
```

The report lands at `data/reports/propagation-tracer/<yyyy-mm-dd>_ai-ship.md` with the
disclaimer in its header, the origin capture, provider status, the search log, pickups
by language and country, the timeline, recurring additions, per-pickup ledger tables,
refusals with their import commands, and the origin claims. The recorded run for the
CNN origin is summarised in `data/reports/propagation-tracer/<date>_recorded-run.md`.

## Provider configuration

| Provider | Key | Notes |
| --- | --- | --- |
| gdelt | none | Default. DOC 2.0 API, `mode=artlist`, 250 records, `timespan=<days>d`, sorted by date. |
| newsapi | `NEWSAPI_KEY` | `/v2/everything`, key sent in the `X-Api-Key` header so it never appears in a stored URL. No source country. |
| mediacloud | `MEDIACLOUD_KEY` | `search.mediacloud.org` story list, `Authorization: Token` header. Tested against fixtures only. |

Keys come from the environment (or `.env`, which is gitignored) and are never stored.
`ttw-trace providers` shows which ones are active. Providers implement a small
protocol (`ttw_trace/providers/base.py`): `available()` and
`search(terms, langs, days, now) -> SearchOutcome`; a new one is a single file.

## Python API

The web app calls the tracer in-process:

```python
from ttw_trace.core import Tracer

tracer = Tracer()  # opens data/ttw.db, applies migrations
case = tracer.new_case(url, "ai-ship")  # or import_file=Path("saved.html")
tracer.search("ai-ship", ['"almost started a war"'], langs=["en", "zh", "zh-TW"], days=7)
tracer.capture("ai-ship")  # CaptureSummary: captured, refused, errors, skipped, instructions
tracer.build_ledger("ai-ship")  # LedgerSummary, including recurring_additions
tracer.timeline_rows("ai-ship")
tracer.write_timeline("ai-ship")
body, params, counts = tracer.report_markdown("ai-ship")
tracer.write_report("ai-ship")
tracer.cases()
tracer.case("ai-ship")
tracer.pickups("ai-ship")
tracer.claims("ai-ship")
tracer.ledger_rows("ai-ship", pickup_id=None)
tracer.providers_status()
```

## Data model

`trace_cases` (slug, origin URL, origin capture id, origin language),
`trace_searches` (one row per provider request with its capture id and status),
`trace_pickups` (URL, title, outlet, lang, lang_rule, country, first_seen_utc,
source_provider, capture_id, is_wire), `trace_claims` (case, ordinal claim id, text,
entities JSON) and `trace_ledger` (pickup, kind, origin claim, pickup sentence, detail,
normalised entity). Migrations are plain SQL under `ttw_trace/migrations/`.

## Tests

```bash
uv run pytest tools/propagation_tracer
```

All tests run offline against fixtures under `tests/fixtures/`: a fixture origin
article, three pickups with planted additions (a named analyst unit, "bound for
Iran"), an omission, an attribution change and a fabricated quote, one Chinese pickup,
GDELT responses in the exact API format (including the "too short" error body and a
429), and NewsAPI and Media Cloud responses. No test touches the network.

## Phase 2 notes and out of scope

- Cross-language claim matching. Pickups in another language than the origin are
  listed as `manual_comparison_required`. A phase 2 could translate entity names
  (the alias table already carries a few Chinese forms) or compare within language
  against a translated origin.
- Social media pickups arrive from the Bluesky and Reddit tools later; `add` and
  `import` are the entry points.
- GDELT GKG outlet metadata is not fetched yet; outlet is the domain and country is
  what the DOC API reports.
- No judgement about which version is true. The tool lists differences; a person
  decides what they mean.
