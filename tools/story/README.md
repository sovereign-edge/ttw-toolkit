# story (`ttw-search`, `ttw-story`)

Two things the other tools cannot do on their own: search everything they stored in
one query, and group what belongs to one story across all of them.

- `ttw-search` keeps a full-text index over capture texts, Bluesky posts, Reddit posts
  and comments, official items, tracer claims and pickups, and every Markdown report.
- `ttw-story` groups tracked URLs, captures, posts, official items, tracer cases and
  pickups, and reports under one slug, auto-links through the search index, and writes
  a cross-tool timeline (Markdown plus CSV) and a report.

Both read the shared `data/ttw.db` and never modify what the other tools wrote; the
index and the stories are new tables in the same database.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-search --help
uv run ttw-story --help
```

No credentials and no network: everything works from what is already on disk. SQLite's
FTS5 with the trigram tokenizer is part of the Python build used here.

## Usage

```
ttw-search index [--full]                         index new and changed documents (idempotent)
ttw-search "<query>" [--kind K] [--tool T] [--since 7d] [--limit 30]

ttw-story new <slug> --title "<t>" [--notes "<n>"]
ttw-story link <slug> <kind> <ref> [--note "<n>"]  kinds: tracked_url, capture, bsky_post, telegram_post,
                                                    reddit_post, watch_item, trace_case, trace_pickup, report
ttw-story unlink <slug> <kind> <ref>
ttw-story auto <slug> [--url U ...] [--term T ...] link everything that mentions the URLs or terms
ttw-story show <slug>                              links grouped by kind
ttw-story timeline <slug>                          Markdown timeline plus CSV under data/reports/story/
ttw-story report <slug>                            full report under data/reports/story/
ttw-story list
```

References by kind: `tracked_url` and `watch_item` and `capture` and `trace_pickup` take
the numeric id shown in the app or the other tools' listings, `bsky_post` the `at://`
URI, `telegram_post` the `channel/id` reference (`bbcrussian/101072`), `reddit_post` the
post id (`1nkq7xa`), `trace_case` the case slug, `report` the path
under `data/reports/` (`propagation-tracer/2026-09-24_ai-ship.md`). Linking checks that
the reference exists; linking twice is a no-op.

The web app has the same at `/search` and `/stories`, and the MCP server exposes
`search`, `search_index`, `story_new`, `story_link`, `story_auto_link`, `story_show`,
`story_list`, `story_timeline` and `story_report`.

## Worked example

The CNN story about the US military nearly boarding a Chinese ship on AI-generated
intelligence, after the other tools have captured the article, pulled Bluesky, polled
the ministry pages and traced the pickups:

```bash
uv run ttw-search index
uv run ttw-search "通报机制"                    # Chinese substring, no segmentation needed
uv run ttw-search "notification mechanism" --kind watch_item
uv run ttw-search '"almost started a war" NOT "lore"' --since 7d

uv run ttw-story new ai-ship --title "US military nearly boarded a Chinese ship on AI-generated intelligence"
uv run ttw-story link ai-ship tracked_url 3 --note "CNN origin"
uv run ttw-story link ai-ship trace_case ai-ship
uv run ttw-story link ai-ship watch_item 37
uv run ttw-story auto ai-ship \
  --url https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship \
  --term "almost started a war" --term "notification mechanism" --term 通报机制
uv run ttw-story timeline ai-ship
uv run ttw-story report ai-ship
```

`auto` prints every link it made with the URL or term that matched it. Read that list:
auto-linking is deliberately generous (substring match), so a Bluesky post about a game
where "an AI almost started a war" gets linked too. Unlink what does not belong with
`ttw-story unlink ai-ship bsky_post at://...`; auto links are marked `auto` so they are
easy to tell from the ones you added by hand.

## How the index works

One FTS5 virtual table, `search_docs`, with the trigram tokenizer. Trigram indexing
means a query matches any document containing the query text as a substring, case
insensitively, in any script. That is what makes Chinese work without a word
segmenter (`通报机制` matches inside `建立一个通报机制。`), and it is why a query needs at
least three characters: shorter queries have no trigram to look up and the tool says
so instead of returning nothing.

Plain text is wrapped in double quotes and matched as one phrase. If the query uses
FTS5 syntax (double quotes, parentheses, `AND`, `OR`, `NOT`, `NEAR`) it is passed
through unchanged, so `"entirely false" AND "sources say"` or `"almost started" NOT
"lore"` work; every quoted phrase still needs three characters. Column names and tools
are never matched: the `kind`, `ref`, `tool` and `when_utc` columns are unindexed
metadata, only `title`, `url` and `body` are searched.

Documents, one per row, with the reference a person can follow:

| kind | body | title | when (UTC) | opens |
| --- | --- | --- | --- | --- |
| `capture` | the extracted text file | its first line | captured_at | `/archiver/<tracked id>` when the archiver owns it, else the URL |
| `bsky_post` | post text | `@handle: first line` | created_at | bsky.app |
| `telegram_post` | post text, its link URLs and link preview | `@channel: first line` | posted_at | `/telegram?channel=<channel>` |
| `reddit_post` | title, selftext, URL | `r/sub: title` | created_utc | `/reddit/<id>` |
| `reddit_comment` | comment body | parent post title | created_utc | `/reddit/<post id>` |
| `watch_item` | its capture's text, else the title | `[source] title` | published_at or first_seen_at | `/watch` |
| `trace_claim` | claim text | `<case> claim <n>` | case created_at | `/trace/<slug>` |
| `trace_pickup` | its capture's text, else the title | `outlet: title` | first_seen_utc | `/trace/<slug>` |
| `report` | the Markdown file | its first heading | the `Run at:` line, else mtime | `/reports/<tool>/<name>` |

Indexing is incremental. `search_indexed(kind, ref, indexed_at, content_sha256)`
remembers the hash of what was indexed; a run reads every source again, skips
documents whose hash is unchanged, rewrites the ones that changed (a re-captured page,
an edited report) and adds the new ones. On the live database of about 2,300
documents a first run takes roughly a second and a no-op run a fraction of that.
`--full` drops the index and rebuilds it. Deleted sources are not removed until a
`--full` run, which never happens by itself.

Hits are ordered by FTS5 rank (bm25). Snippets are cut around the first match with the
match in bold; `--since` filters on the document's own time, so a capture made today
of an article published last week counts as today.

Two things to know when reading results. Captures made by the Bluesky and Reddit
collectors are their API responses rendered as text, so a phrase found in a post also
turns up in one or more `capture` rows of tool `bsky-monitor`; filter with `--kind
bsky_post` or `--tool archiver` when that is noise. And an official item and its
capture are two documents with the same text (one links to `/watch`, the other to the
page), which is intended: the item carries the source and publication date, the
capture the evidence.

## What auto-link matches

`ttw-story auto <slug> --url U --term T` runs searches and links what they find:

- For each URL: the URL without scheme and trailing slash as one phrase (so
  `https://www.cnn.com/2026/...` and `http://cnn.com/2026/...` both match), and
  separately the domain without `www.` AND the last path segment (the article slug),
  which catches shortened or tracking-parameter variants and text that mentions
  `cnn.com` and the slug without the full link.
- For each term: the term as one phrase, substring, case-insensitive, three
  characters minimum (shorter terms are reported and skipped).

Candidates are Bluesky posts, Reddit posts (a match in a comment links its post),
official items, tracer pickups and captures. Captures are handled so the story does
not fill up with duplicates: a capture the archiver owns is linked as its
`tracked_url` (one link for a page captured ten times); a capture that is the evidence
behind an already linked official item, pickup or case origin is skipped; captures by
the Bluesky and Reddit collectors (API responses) are skipped because the posts
themselves are linked. Reports and tracer claims are never auto-linked; link reports
by hand. Every auto link records what matched it in its note (`auto: term almost
started a war; url https://...`) and is marked `source = auto`.

## Timeline and report

`timeline` sorts everything linked by UTC time into one table and writes a CSV with
the same rows: captures (with the archiver's kind, status, hash, and whether the text
changed since the previous capture), Wayback snapshots, official items with their
alert hits and sentences, Reddit posts with the latest score, pickups by first-seen
time with language, country and capture state, and Bluesky posts bucketed per hour
with the count and the top three by engagement (likes plus reposts plus replies plus
quotes, latest snapshot). A linked tracer case contributes its origin capture and all
of its pickups. Reports are listed in the report, not on the timeline.

`report` writes the timeline plus one section per tool (archiver table with capture
and change counts, Bluesky per-hour counts and top ten, official items with alert
hits, Reddit posts, propagation cases with their pickups) and the list of reports
linked, through `ttw_core.report.write_report` with the standard header.

## Python API

```python
from ttw_story.search import Search
from ttw_story.stories import Stories

s = Search()  # conn=None, data_dir=None, now=None
s.index(full=False)  # IndexSummary(added, updated, skipped, by_kind)
s.query("通报机制", kind=None, tool=None, since_seconds=None, limit=30)  # list[Hit]

st = Stories()
st.new("ai-ship", "title", notes=None)
st.get("ai-ship")
st.list()
st.link("ai-ship", "tracked_url", "3", note=None)  # (link dict, created)
st.unlink("ai-ship", "tracked_url", "3")
st.auto_link("ai-ship", urls=[...], terms=[...])  # AutoLinkSummary
st.links("ai-ship")
st.timeline_rows("ai-ship")
st.write_timeline("ai-ship")  # (md_path, csv_path)
st.report_markdown("ai-ship")  # (body, params, counts)
st.write_report("ai-ship")  # Path
```

`Hit` has `kind, ref, tool, title, url, when_utc, snippet, link`, where `link` is the
app path when the document has a page and the external URL otherwise.

## Tests

```bash
uv run pytest tools/story
```

Offline: the fixtures build a database with every tool's tables and a handful of rows.
