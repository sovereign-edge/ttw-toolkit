# citation-tracer (`ttw-cite`)

A point of origin and retelling tracer. Tell it which article (or articles) a story
started from, and it finds the pages that cite or reference it, confirms each citation
from the captured HTML and text, and builds the chain of who cites whom: the origin is
generation 0, a page citing an origin is generation 1, a page citing only a
generation-1 page is generation 2, and so on. Every step is evidence: origins and
candidates are captured through the archiver, every provider request is stored as a raw
capture and logged, and every edge carries the href or sentence it was confirmed from.

Citation edges are confirmed from captured HTML and text; retellings without attribution
are candidates for human verification, not findings.

## Commands

```bash
uv run ttw-cite new <slug> --title T --origin URL [--origin URL2 ...] [--import saved.html]
uv run ttw-cite add-origin <slug> URL [--outlet-alias NAME ...] [--import saved.html]
uv run ttw-cite add <slug> URL [--note ...]                  # a candidate found by hand
uv run ttw-cite discover <slug> [--days 14] [--langs en,zh] [--providers gdelt,local,brave,google_cse] [--outlinks-depth 1]
uv run ttw-cite capture <slug> [--limit N]
uv run ttw-cite import <slug> URL saved.html                 # a refused candidate
uv run ttw-cite analyse <slug> [--min-relevance 3]
uv run ttw-cite graph <slug>                                 # tree, edge table, Mermaid, edges.csv
uv run ttw-cite report <slug>
uv run ttw-cite show <slug> | cases | providers
```

`new` captures each origin through the archiver (a URL the archiver already tracks
keeps its label and history) and extracts the outlet (a small alias table keyed by
domain, extended per origin with `--outlet-alias`), the headline (`og:title`, else the
`<title>` without its ` | Site` suffix, else the first line of text) and the publish time
(article meta tags or JSON-LD `datePublished`). If the site refuses automated fetches the
case is registered, the instruction for a manual import is printed and the command exits
with status 2.

## Discovery providers

| Provider | Needs | What it does |
| --- | --- | --- |
| `gdelt` | nothing | Two GDELT DOC queries per origin through the propagation tracer's client: the headline as quoted phrases (split wherever a word is shorter than three characters, kept under 200 characters) and the outlet name plus the most frequent origin entities. GDELT's `domain:` operator is not used: it finds pages on the origin's own site, not pages citing it. |
| `local` | nothing, no network | Bluesky and Reddit posts whose text mentions an origin (by URL, headline or an attribution phrase) contribute the article URLs they link to, never the posts themselves; propagation pickups of any case whose origin matches; archiver tracked URLs and official-watch items whose captured text mentions an origin; full-text search hits for the headline and the outlet attribution phrases. Every candidate records the item that pointed to it. |
| `brave` | `BRAVE_SEARCH_KEY` | Brave Search API web results for the origin URL in quotes, the headline in quotes, and the outlet plus a headline fragment. The key travels in a header. |
| `google_cse` | `GOOGLE_CSE_KEY` and `GOOGLE_CSE_CX` | Google Custom Search JSON API, same queries. Google takes the key as a query parameter, so the stored request URL is redacted. |
| outlinks | a previous `analyse` | The outbound links of every confirmed citer that look like other coverage of the story (external, not social or share links, anchor text or path sharing story words) become candidates for the next round, up to `--outlinks-depth`. This is how second-hand retellings are found through the pages that cite them. |

Google, Bing and DuckDuckGo result pages are never scraped; their terms prohibit it.
Bing's Web Search API was retired and is not implemented. Keys belong to a research
account and come from the environment (`.env` is gitignored).

## Confirmation

`analyse` reads each captured candidate's raw HTML (lxml) and extracted text and looks
for, in order of certainty:

| Kind | Confidence | Confirmed when | Evidence stored |
| --- | --- | --- | --- |
| `link` | 1.0 | An `<a href>` (resolved against the page URL and normalised: https, no www/m/amp, no tracking parameters, archive.org and archive.ph wrappers unwrapped) matches an origin or another candidate, or the URL is written out in the text. | The href as written and its anchor text. |
| `headline` | 0.9 | An origin headline appears verbatim (case and whitespace insensitive) or with at least 80 percent of its content words in order within one sentence, in the text or the page title. | The sentence. |
| `attribution` | 0.8 | A sentence names the target outlet in an attribution pattern: English "according to X", "X reported", "X reports", "reported by X", "X first reported", "X revealed", "X, citing", "as X reported", "per X", "via X", "citing X", "X's report"; Chinese 据X, X报道, X报导, 引述X, 援引X, X称 (a bracketed abbreviation after the name is allowed: 美国有线电视新闻网（CNN）报道). Origins are matched first; the same patterns then match other candidates' outlets, so "citing Gizmodo" makes an edge to the Gizmodo candidate. A page never attributes to its own outlet. | The matched span and the sentence. |
| `retell` | 0.5 | None of the above, but the page passes the propagation tracer's relevance gate against the origin's claims (spaCy entities, `--min-relevance` shared entities) and its MinHash similarity to an origin or a confirmed citer is at least 0.3, or it shares at least three verbatim 6-word runs. The edge points at the most similar confirmed page. | Estimated Jaccard and the number of shared runs. |

A captured page that passes none of these is marked `excluded` with a reason (keyword
coincidence, with the relevance count and best similarity), never silently dropped.

After the edges exist: near-identical texts are grouped with MinHash (estimated Jaccard
0.6, the propagation tracer's grouping); copies inherit the representative's edges and
are listed under it with a "carried by N outlets" label; wire copies are flagged with the
tracer's heuristics; a candidate's generation is 1 plus the smallest generation among
its targets (so a page linking to the origin and to a citer is generation 1); a
candidate whose targets never reach an origin is flagged `orphan`. Multi-origin cases
work the same way: each edge points at whichever origin or citer the page actually
references, and the tree shows each origin's own descendants.

If a story with the same slug exists (`ttw-story new <slug> ...`), `analyse` links the
origins and every confirmed citer into it as `tracked_url` links with source `auto`.

## Data

Tables `cite_cases`, `cite_origins`, `cite_candidates`, `cite_edges` and
`cite_searches` in `data/ttw.db`. Page captures live in the archiver's tables and files;
provider responses are raw captures under `data/raw/citation-tracer/`. Reports go to
`data/reports/citation-tracer/`: `<date>_<slug>-graph.md` with `<date>_<slug>-edges.csv`,
and `<date>_<slug>.md`.

## Tests

```bash
uv run pytest tools/citation_tracer
```

Offline: URL normalisation and variants, each confirmation kind on fixture pages
(a link with tracking parameters, English and Chinese attributions, a quoted headline, an
unattributed retelling, a keyword coincidence, a second-hand page citing a generation-1
page only, a syndicated duplicate), generation computation with two origins, GDELT, Brave
and Google CSE parsing from fixture JSON, the local provider against a seeded temporary
database, outlink extraction, graph Markdown and CSV, and a CLI smoke test.
