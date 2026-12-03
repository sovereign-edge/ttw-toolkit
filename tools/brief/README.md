# brief (`ttw-brief`)

One page for a window of time, across every tool. The collectors and the scheduled
runner fill the database; this is what you read afterwards. It answers three questions
in order: did anything happen that deserves a look, did collection itself go wrong, and
what was the volume in each area.

The brief fetches nothing. It reads what the other tools already stored, and it never
writes to their tables. A tool that was never used is listed as not in use and left
out of the detail.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-brief --help
```

## Usage

```
ttw-brief show [--since 24h]     print the brief as Markdown; writes nothing
ttw-brief write [--since last]   write it to data/reports/brief and record the window
ttw-brief history [--limit 20]   briefs written so far, newest first
```

`--since` takes an interval (`24h`, `48h`, `7d`) or `last`. `last` starts where the
previous brief written for `last` ended, so consecutive briefs neither overlap nor leave
a gap however irregular the runs are. A brief written for a fixed interval is a one-off
look and does not move that point. With no earlier brief `last` means 24 hours, and it
never reaches back more than a week.

The scheduled runner writes one brief a day as its final step (`daily-brief`, window
`last`), after the collectors, the index, the manifest and the digests. Change the
interval or the window with `ttw-run set daily-brief --every 12h --arg since=last`.

## What is in it

### Needs attention

**Signals** are kept to events that are rare and worth opening:

| signal | read from |
| --- | --- |
| a tracked page changed text | archiver diffs whose newer capture falls in the window |
| an official alert rule hit | official-watch alerts |
| a Telegram post was edited | telegram-collector edits (old and new text shown) |
| a Telegram post is no longer shown | posts that dropped out of a channel preview |
| a domain's registration, DNS, network or certificates changed | domain-intel changes |

Routine volume (new posts, term matches, new items) is counted, not listed as a signal.

**Collection problems** are about the toolkit, not the world:

- captures that were refused or failed (refusals are recorded, never worked around)
- official sources whose last poll failed, new official items that could not be
  captured (alert rules were never checked against those), Telegram channels with no
  readable preview
- domain lookups that failed, grouped by source
- runner steps that failed, runs where the opsec gate held the network steps back,
  and runs that skipped them because `TTW_OFFLINE` was set
- a schedule that has been used before and has started nothing for a day
- web app jobs that failed
- a past day whose captures are in no evidence manifest, although a later manifest
  run could have gone back for them

### At a glance, then the detail

A row of counts per area, then one section per area in use: page edits, official
sources, Bluesky, Telegram, Reddit, domains, propagation and citation cases, and
collection health (captures by tool, failed and skipped steps, the latest opsec check).

Movers (Bluesky engagement, Telegram views, Reddit score and comments) compare the
latest reading in the window with the reading that opens it: the last one at or before
the window start, or the first one inside it. A post read once has nothing to compare.

Long tables stop at 25 rows and say how many were left out; the tool's own page and
digest have all of them.

## Reading it honestly

- Text quoted from pages, posts and servers is escaped in the report, so it reads as
  the words it was. A post that contains image or link markup does not become an image
  the report loads or a link that says one thing and points to another. (The web app's
  report viewer does not load images at all.)
- A page edit means the capture differs from the one just before it. Comparisons you
  run yourself against older captures are stored too and are not signals.
- A signal is a prompt to look, not a finding. An edit is a text difference between two
  captures; a post "no longer shown" dropped out of a public preview, which is not proof
  of deletion (see the telegram-collector notes on albums).
- The window is on the toolkit's own clock: when a capture was stored, when an edit was
  first seen. Something that happened earlier and was only noticed now appears now.
- An empty brief means nothing was noticed. It does not mean nothing happened: check
  the collection problems and the run count before reading silence as calm.

## Python API

```python
from ttw_brief.core import Brief

brief = Brief()
data = brief.collect("24h")          # BriefData: sections, signals, problems
print(data.attention_text())
result = brief.write("last")         # BriefResult: path, run_id, data
```

Also on the web app's Brief page and as the `brief` and `brief_history` connector tools.

## Tests

```bash
uv run pytest tools/brief
```

Offline: a temporary database with every tool's tables, seeded with invented pages,
channels and domains.
