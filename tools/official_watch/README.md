# official-watch (`ttw-watch`)

Poll a fixed list of official pages and feeds (PRC foreign and defence ministries,
Xinhua, White House, Pentagon, State Department, selected embassies), capture every
new item as evidence, alert on keywords in Chinese or English, and detect when an
item appears in one language edition and not the other. Built to catch a ministry
answer within the hour instead of the next morning.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-watch --help
```

No credentials are needed; the tool never logs in anywhere. If the archiver tool
(`ttw-archive`) is installed, every new item is also entered into its evidence chain
through its Python API, with no second request.

## Usage

```
ttw-watch sources list                              sources with verification and last-run state
ttw-watch sources add <name> <url> --type rss|html-index|sitemap --lang zh|en|any
                      [--pair-key KEY] [--selector CSS|XPATH] [--every 30m]
ttw-watch sources disable <name> | enable <name>
ttw-watch run [--force] [--source NAME ...] [-v]     poll due sources, capture new items, scan alerts
ttw-watch alerts add "<keyword or /regex/>" [--lang zh|en|any]
ttw-watch alerts show [--hits --since 7d]
ttw-watch alerts remove <id>
ttw-watch pair-check [--pair mfa]                   edition gaps between zh and en editions
ttw-watch digest [--since 24h] [--stdout]           Markdown digest under data/reports/official-watch/
```

### Sources

Sources live in `sources.yaml`. The shipped default is inside the package
(`ttw_watch/sources.yaml`) and is never edited at runtime. `sources add`, `disable`
and `enable` write `data/official-watch/sources.yaml`, creating it from the shipped
default on the first write; when that file exists it replaces the shipped list, so
edit it freely. Each entry has:

| key | meaning |
| --- | --- |
| `name` | short unique name, used in listings, alerts and archiver labels |
| `url` | the index page or feed |
| `type` | `rss` (RSS or Atom), `html-index` (a listing page), `sitemap` |
| `lang` | `zh`, `en` or `any`; alert rules filter on it |
| `pair_key` | optional; links the zh and en editions of one source for `pair-check` |
| `selector` | `html-index` only: CSS, or XPath when it starts with `/`; each match is a link or contains one |
| `every` | poll interval, e.g. `30m`, `6h` |
| `enabled` | polled by `run` when true |
| `verified` | a hint only; the real flag is in the database and flips on the first successful poll |

A date printed inside the matched element, or encoded in the item URL
(`t20260921_` on fmprc, `/20260924/` on Xinhua, `/2026/09/22/` elsewhere), or
in the page's own metadata, becomes the item's published date.

### What `run` does

For each enabled source whose interval has elapsed (all of them with `--force`):

1. Fetch the index through `ttw_core.fetch` (rate limited per host, robots.txt
   honoured, toolkit user agent). The index itself is stored as a capture whenever
   its bytes change, so "this item was listed at time T" is provable.
2. Parse the item links. Any link not already in `watch_items` is new.
3. Fetch each new item once, store raw bytes, SHA-256, extracted text, request and
   final URL, status, headers and the UTC capture time (`captures` table,
   `data/raw/official-watch/<yyyy>/<mm>/<dd>/<sha256>.<ext>`), and record the item
   with its title, language, pair key, published date and first-seen time.
4. Scan the title and extracted text against every alert rule; each hit stores
   the matching sentence in `watch_alerts` and prints one line.
5. Hand the fetched result to the archiver (`Archiver.record_result`) when that
   package is importable.

A source that fails (HTTP error, robots refusal, network error, or a selector that
matches nothing on a 200 page) is recorded with its status and reason in
`watch_sources` and in the run's `failures_json`, printed as a `FAIL` line, and
never flips to verified. Items that failed with a network or 5xx error are retried
on the source's next poll; items refused with 401/403/429/451 are not retried.

Output is quiet unless something is new, matched or failed, so it suits a launchd
or cron job every 30 minutes:

```
*/30 * * * * cd /path/to/ttw-toolkit && .venv/bin/ttw-watch run >> data/official-watch.log 2>&1
```

Running twice never duplicates rows: item identity is the absolute URL, alert
identity is (item, rule), and alert rules are unique on (pattern, lang).

### Alerts

A plain pattern is a case-insensitive substring; a pattern wrapped in slashes
(`/hot\s?line/`) is a regular expression. `--lang zh` applies the rule only to
items from `zh` sources. Matching is per sentence (the title counts as one), using
the same sentence rule as the archiver's text diff, and the first matching sentence
is quoted in the console line, in `alerts show --hits` and in the digest.

### Pair check

For a pair key, every item is reduced to a (date, type) key: the date from the
title (`2026年9月21日...`, `...on September 21, 2026`) or from the URL, and the type
from a small phrase table (`主持例行记者会` / `Regular Press Conference` = regular,
`答记者问` / `Remarks` = remarks, `谈话`, `声明` / `Statement` = statement). No
machine translation is involved. An item whose key has no counterpart in the other
edition is an edition gap once 24 hours have passed since it was first seen, or 48
hours since its published date (so a backfilled index is judged on the first run).
Younger unmatched items are listed as pending. Only dates that both editions are
known to cover are compared, so an index that lists more history than its
counterpart does not create false gaps; items with no parseable date or type are
listed separately.

### Digest

`digest --since 24h` writes `data/reports/official-watch/<yyyy-mm-dd>_digest.md`:
new items by source with UTC first-seen time and title, alert hits with the
matching sentence quoted, edition gaps and pending pairs for every pair key, the
fetch failures inside the window, and a status table of every source. The header
carries the run time in UTC and, labelled, in local time.

## Worked example

```bash
uv run ttw-watch sources list
uv run ttw-watch alerts add "人工智能" --lang zh
uv run ttw-watch alerts add "not aware" --lang en
uv run ttw-watch alerts add "/hot\s?line/" --lang en
uv run ttw-watch run --force -v          # first run: backfills every listed item
uv run ttw-watch run                      # later runs: prints only NEW, ALERT and FAIL lines
uv run ttw-watch pair-check --pair mfa
uv run ttw-watch digest --since 24h
```

A `run` line looks like:

```
NEW  mfa-zh                 2026年9月23日外交部发言人郭嘉昆主持例行记者会（2026-09-23）
     https://www.fmprc.gov.cn/fyrbt_673021/jzhsl_673025/202609/t20260923_12029529.shtml
ALERT `人工智能` in mfa-zh: 2026年9月23日外交部发言人郭嘉昆主持例行记者会（2026-09-23）
     > 中方敦促美方停止利用人工智能制造虚假情报。
FAIL state-briefings: refused: robots.txt disallows automated fetch of this URL
run 3: 10 sources polled, 1 new, 1 alerts, 1 failures, 1 archived, 0 not due
```

The recorded first run against the shipped sources is in
`data/reports/official-watch/2026-09-24_recorded-run.md`.

## Shipped sources and their verification status

Result of the recorded first run on 2026-09-24 from a European VPN exit
(`data/reports/official-watch/2026-09-24_recorded-run.md`):

| source | url | type | lang | pair | verified | notes |
| --- | --- | --- | --- | --- | --- | --- |
| mfa-zh | fmprc.gov.cn/fyrbt_673021/jzhsl_673025/ | html-index | zh | mfa | yes | 35 items; selector `ul.list1 li a` |
| mfa-en | fmprc.gov.cn/eng/xw/fyrbt/lxjzh/ | html-index | en | mfa | yes | regular pressers, 7 per page; the brief's URL is the remarks landing page, kept as mfa-en-remarks |
| mfa-en-remarks | fmprc.gov.cn/eng/xw/fyrbt/ | html-index | en | | yes | latest pressers plus topical remarks; unpaired |
| mfa-top | fmprc.gov.cn/zyxw/ | html-index | zh | | yes | 42 items |
| mnd-zh | mod.gov.cn/gfbw/xwfyr/ (http) | html-index | zh | | yes | https fails certificate hostname validation; 40 items |
| whitehouse-briefings | whitehouse.gov/briefings-statements/feed/ | rss | en | | yes | 30 items |
| whitehouse-factsheets | whitehouse.gov/fact-sheets/feed/ | rss | en | | yes | 30 items |
| pentagon-transcripts | war.gov RSS ContentType=13 | rss | en | | yes (feed) | feed answers; every transcript page answers 403 (Akamai), recorded as refused |
| state-briefings | state.gov/department-press-briefings/ | html-index | en | | no | state.gov answers 403 for robots.txt itself; treated as disallow-all, refusal recorded each run |
| xinhua-en-china | english.news.cn/china/index.htm | html-index | en | | yes | Xinhua's RSS feeds stopped updating in 2017 and 2018, so the HTML list is polled |
| prc-embassy-us-en | us.china-embassy.gov.cn/eng/lcbt/sgfyrbt/ | html-index | en | | yes | embassy spokesperson remarks; 30 items |

`defense.gov` and `state.gov` sit behind Akamai and challenge or refuse plain
fetches from this network position. The tool records those refusals and does not
work around them; a browser-saved copy can be entered through `ttw-archive import`.

## Python API

```python
from ttw_watch.core import OfficialWatch

watch = OfficialWatch()  # opens data/ttw.db, applies migrations
watch.sources()  # list[Source]
watch.add_source("x", url, "rss", "en", pair_key=None, selector=None, every="30m")
watch.set_enabled("x", False)
summary = watch.run(
    force=True
)  # RunSummary: new_items, alerts, failures, archived, skipped_not_due
watch.add_alert("人工智能", "zh")
watch.alerts()
watch.remove_alert(1)
watch.items(source="mfa-zh", since_seconds=86400)
watch.alert_hits(since_seconds=86400)
watch.pair_check("mfa")  # PairResult: gaps, pending, matched, ...
watch.pairs()
watch.failures(since_seconds=86400)
body, params, counts = watch.digest_markdown(86400)
path = watch.write_digest(86400)
```

Constructor injection (`conn`, `fetcher`, `data_dir`, `now`) matches the archiver.

## Tests

```bash
uv run pytest tools/official_watch
```

All tests run offline against fixtures under `tests/fixtures/` (index pages before
and after an item is added, item pages in both scripts, a White House feed, an MND
index, a sitemap) through an in-memory HTTP transport. No test touches the network.

## Out of scope

- Machine translation. Pairing uses dates and a phrase table only.
- Social accounts (tool 2 and a future X reader).
- JavaScript-rendered listings. `defense.gov` and `state.gov` HTML indexes are
  served behind Akamai; where a feed exists it is used instead, and refusals are
  recorded rather than worked around.
