"""ttw-mcp: a local stdio MCP server that exposes the toolkit to the Claude app.

Register it in Claude Desktop's connector settings (see README). Everything runs on
this machine; the server never listens on a network port.
"""

from __future__ import annotations

from collections.abc import Callable

from mcp.server.mcpserver import MCPServer

from ttw_core import envfile
from ttw_mcp import __version__, tools
from ttw_mcp.tools_evidence import EVIDENCE_TOOLS

INSTRUCTIONS = """ttw-toolkit: an OSINT research toolkit for a one-person publication.
All timestamps are UTC. Every fetch is stored as evidence (raw bytes, SHA-256, extracted
text) under the toolkit's data directory; nothing is retried aggressively and sites that
refuse automated access are recorded as refusals, not worked around. Reports are Markdown.
Tools are grouped by prefix: archive_ (was a page edited?), bsky_ (Bluesky monitoring),
telegram_ (public Telegram channel previews: posts, views over time, edits, removals; no account),
domain_ and opsec_ (RDAP, DNS, certificate transparency and hosting over time for the domains of
a case, shared infrastructure as prompts; the operator's egress and resolver check),
runner_ (the schedule: which periodic steps are due, run them behind the opsec gate, history),
brief (start here for "what happened": one page across every tool for a window, with signals
and collection problems on top; the scheduled run writes one each day),
watch_ (official sources and alerts), reddit_ (thread reception; live use needs research
credentials, fixtures=true demonstrates on sample data), trace_ (story propagation and
mutation ledger; candidates for human verification, not findings), search/story_ (full-text
search across everything and story objects linking items across tools), cite_ (who cites an
origin article: citation edges confirmed from captured HTML, generations, retellings as
candidates for human verification), evidence_ (WARC records, daily manifests, trusted
timestamps, verifiable export bundles), reports_/report_.
Network tools can take from seconds to minutes because of the per-host rate limiter."""

# (function, description). Order is the order shown to the model.
TOOLS: list[tuple[Callable, str]] = [
    (
        tools.toolkit_status,
        "Counts across all tools, data directory, and which research credentials are present.",
    ),
    (
        tools.brief,
        "Start here. One page for a window of time across every tool: signals (tracked pages that changed text, official alert hits, Telegram posts edited or no longer shown, domain infrastructure changes), collection problems (refusals, failing sources, failed runner steps, opsec gate holds), counts per area and the detail tables. since is an interval (24h, 48h, 7d) or 'last' for everything since the last written brief. Reads only; write=true also saves it as a report and records the window.",
    ),
    (tools.brief_history, "Briefs written so far with their windows and signal and problem counts."),
    (
        tools.reports_list,
        "List the Markdown reports written by the tools, optionally for one tool (archiver, bsky-monitor, telegram-collector, official-watch, reddit-collector, propagation-tracer, citation-tracer, story, domain-intel).",
    ),
    (tools.report_read, "Read one report by tool and file name, as written."),
    (
        tools.archive_add,
        "Track a URL: capture it now (raw bytes, SHA-256, extracted text), record its earliest Wayback snapshot, optionally re-capture on an interval like 6h. browser=true renders it in a headless browser (DOM plus screenshot) now and on every scheduled capture, for client-side sites.",
    ),
    (
        tools.archive_capture,
        "Capture a tracked URL now (by exact URL or numeric id) and diff its text against the previous capture. browser=true renders it in a headless browser for this capture (rendered DOM plus a full-page screenshot); false forces a plain fetch; omitted follows the URL's setting.",
    ),
    (
        tools.archive_browser,
        "Whether headless browser captures can run on this machine, how to enable them, and what a browser capture does and does not do.",
    ),
    (
        tools.archive_list,
        "List tracked URLs with capture counts and whether their text has changed.",
    ),
    (
        tools.archive_diff,
        "Unified diff of extracted article text between two captures (default previous versus latest). Changes over 20 characters are flagged.",
    ),
    (
        tools.archive_wayback,
        "Submit a tracked URL to the Internet Archive's Save Page Now and record the snapshot URL.",
    ),
    (
        tools.archive_import,
        "Import a browser-saved HTML file as a manual capture of a URL, optionally backdated (ISO 8601 UTC).",
    ),
    (tools.archive_run_due, "Capture every tracked URL whose interval has elapsed."),
    (
        tools.archive_report,
        "Markdown timeline of captures, diffs and Wayback snapshots for one tracked URL; also written to the reports directory.",
    ),
    (tools.bsky_watchlist, "Show Bluesky watchlist sets: search terms and accounts."),
    (tools.bsky_add_term, "Add a Bluesky search query to a named set."),
    (tools.bsky_add_account, "Add a Bluesky account handle to a named set (its DID is resolved)."),
    (
        tools.bsky_pull,
        "Fetch matching Bluesky posts and watched accounts' feeds for a set (or all) since a window like 24h, and store them with engagement.",
    ),
    (
        tools.bsky_snapshot,
        "Re-read engagement counts for stored posts from the last N days (time series).",
    ),
    (tools.bsky_thread, "Capture a full Bluesky thread from an at:// URI or bsky.app URL."),
    (
        tools.bsky_posts,
        "Table of stored Bluesky posts with latest engagement for a set and window.",
    ),
    (
        tools.bsky_digest,
        "Markdown digest for a set and window: new posts by term, top ten, watched accounts, movers, posts-per-hour sparkline. Also written to reports.",
    ),
    (
        tools.telegram_watchlist,
        "Show Telegram watchlist sets: public channels (with title or standing error) and keyword terms.",
    ),
    (
        tools.telegram_add_channel,
        "Add a public Telegram channel (@name, name or t.me URL) to a named set; its web preview is read once (title, counters and the newest posts stored). Channels without a public preview are added with the error recorded.",
    ),
    (
        tools.telegram_add_term,
        "Add a keyword query (quoted phrases and words, all must occur) to a named Telegram set; posts from every watched channel are matched against it on pull.",
    ),
    (
        tools.telegram_pull,
        "Read the watched channels' public previews back to the window start (since like 24h, 7d): stores posts, views over time, subscriber counts, edits (old and new text) and posts no longer shown. No account or API key; refusals are recorded.",
    ),
    (
        tools.telegram_search,
        "Search inside one public Telegram channel with the preview's own search (?q=) and store what it returns; reaches older posts than a pull window.",
    ),
    (
        tools.telegram_post,
        "Capture one Telegram post (channel/123 or a t.me URL) through its embed view and report whether it is new, seen before, or edited since last seen.",
    ),
    (
        tools.telegram_posts,
        "Stored Telegram posts newest first with latest views, forwards, edit and removal flags and matched terms; filter by set, window (24h, 7d) and channel.",
    ),
    (
        tools.telegram_digest,
        "Telegram digest for a set and window: channels with subscriber change, posts per hour, new posts by term, top by views, forwarded-from sources, edited posts, posts no longer shown, movers. Also written to reports.",
    ),
    (
        tools.domain_add,
        "Put domains under watch for domain intelligence (comma or newline separated names or URLs, reduced to their registrable domain), optionally with a label such as a case slug. Nothing is looked up until domain_run.",
    ),
    (
        tools.domain_add_case,
        "Put every domain of a case under watch: kind trace (origin and pickups), cite (origins and candidates) or story (its links), labelled kind:slug.",
    ),
    (
        tools.domain_list,
        "Domains under watch with label, last run, registrar, addresses and change counts.",
    ),
    (
        tools.domain_run,
        "Look domains up (all, by label, or a list): RDAP registration, DNS over HTTPS (A, AAAA, NS, MX, TXT, www CNAME), the network of each address, certificate transparency (ct=false skips crt.sh). Every response is a capture; fields that differ from the previous run are recorded as changes.",
    ),
    (
        tools.domain_show,
        "Everything known about one domain from its latest lookups: registrar, dates, nameservers, records, networks, certificates, failed lookups and the change log.",
    ),
    (
        tools.domain_changes,
        "Fields that changed between runs (registrar, nameservers, addresses, network, certificate names), optionally since 7d or for one label.",
    ),
    (
        tools.domain_shared,
        "Infrastructure two or more watched domains have in common: addresses, networks, organisations, AS numbers, nameservers, registrars, mail hosts, www CNAME targets. Prompts to look, not findings.",
    ),
    (
        tools.domain_report,
        "Markdown report for a label or a list of domains: a profile per domain with its change log, then the shared infrastructure table. Also written to reports.",
    ),
    (
        tools.opsec_check,
        "Operator opsec check: the egress address from two services, its network via RDAP, the local resolvers, and pass/warn/fail against expected (TTW_OPSEC_EXPECT) and forbidden (TTW_OPSEC_FORBID) exit networks. Run it before collecting.",
    ),
    (tools.opsec_checklist, "The operator opsec checklist (VPN, profiles, rate limits, publishing)."),
    (
        tools.runner_steps,
        "The schedule: every periodic step in run order (archiver due captures, official sources, Bluesky pull and snapshot, Telegram pull, Reddit run, domain lookups, search index, evidence manifest, digests, the daily brief) with interval, arguments, whether it is due, and its last outcome; plus the opsec gate policy.",
    ),
    (
        tools.runner_run,
        "Run periodic steps now: the ones that are due by default, named steps (comma separated), or every enabled step with all_enabled=true. The opsec check runs first and holds the network steps back when it fails. Can take minutes; one run at a time.",
    ),
    (
        tools.runner_set,
        "Change a step of the schedule: its interval (30m, 6h, 1d), on or off, or its window (since, e.g. 48h).",
    ),
    (
        tools.runner_gate,
        "Show or set the opsec gate policy for scheduled runs: fail (default), warn, or off.",
    ),
    (tools.runner_history, "Recent scheduled and manual runs with what each step did."),
    (
        tools.runner_launchd,
        "The LaunchAgent plist that runs the due steps every interval (default 30m), with the commands to install and remove it. Nothing is installed by this tool.",
    ),
    (
        tools.watch_sources,
        "List official sources (ministry, White House, Pentagon, State, Xinhua indexes) with verification state and last error.",
    ),
    (
        tools.watch_run,
        "Poll enabled official sources for new items, capture and archive them, and scan for alert keywords. force=true ignores poll intervals; source= limits to one source.",
    ),
    (tools.watch_alert_rules, "List alert keywords and regexes."),
    (tools.watch_add_alert, "Add an alert keyword (or /regex/) with lang zh, en or any."),
    (tools.watch_alert_hits, "Alert hits in a window with the matching sentence quoted."),
    (tools.watch_items, "New official items first seen in a window, optionally for one source."),
    (
        tools.watch_pair_check,
        "Compare the Chinese and English editions of a paired source (default mfa) for items present in one and not the other.",
    ),
    (
        tools.watch_digest,
        "Markdown digest of new official items, alert hits, edition gaps and failed sources. Also written to reports.",
    ),
    (
        tools.reddit_status,
        "Whether Reddit research credentials are present and what to set if not.",
    ),
    (
        tools.reddit_search,
        "Search Reddit posts (comma separated subreddits, window like 7d) and store them with a score snapshot. fixtures=true uses sample data instead of the API.",
    ),
    (tools.reddit_thread, "Fetch and store a Reddit thread with its full comment tree and scores."),
    (
        tools.reddit_track,
        "Track a Reddit thread so reddit_run re-snapshots its scores and new comments on an interval.",
    ),
    (tools.reddit_run, "Snapshot every tracked Reddit thread that is due."),
    (
        tools.reddit_report,
        "Markdown report for one Reddit thread: score history, top comments, comments with URLs or numbers, first-hand-knowledge claims flagged for review. Anonymised by default.",
    ),
    (
        tools.reddit_digest,
        "Markdown digest across tracked Reddit threads for a window. Anonymised by default.",
    ),
    (tools.trace_cases, "List propagation cases."),
    (
        tools.trace_new,
        "Start a propagation case: capture the origin article and extract its claims with spaCy. import_file gives a saved copy if the site refuses fetches.",
    ),
    (
        tools.trace_search,
        "Find pickups of a case's story via GDELT (and NewsAPI or MediaCloud if keys are set). terms: one per line, quote exact phrases; langs: comma separated (en, zh, zh-TW).",
    ),
    (tools.trace_add_pickup, "Register a pickup found by hand for a case."),
    (
        tools.trace_capture,
        "Fetch and store every found pickup for a case, recording refusals. browser=true renders each pickup in a headless browser (rendered DOM plus screenshot).",
    ),
    (
        tools.trace_ledger,
        "Build the mutation ledger for a case: additions, omissions, attribution changes, quotes not in origin. A candidate list for human verification, not a finding.",
    ),
    (
        tools.trace_timeline,
        "Markdown timeline of pickups by first-seen hour, language, country, outlet and wire flag; CSV written alongside.",
    ),
    (tools.trace_report, "Full Markdown propagation report for a case. Also written to reports."),
    (
        tools.search,
        "Full-text search across every tool (capture texts, Bluesky posts, Reddit posts and comments, official items, tracer claims and pickups, reports): substring match, Chinese included, 3+ characters, FTS5 syntax passes through; filter by kind, tool or a window like 7d.",
    ),
    (
        tools.search_index,
        "Index new and changed documents into the search index (incremental, safe to run any time).",
    ),
    (tools.story_new, "Create a story: a slug and title that group things from every tool."),
    (
        tools.story_link,
        "Link one thing to a story by kind (tracked_url, capture, bsky_post, reddit_post, watch_item, trace_case, trace_pickup, report) and reference (id, at:// URI, case slug, or tool/report.md).",
    ),
    (
        tools.story_auto_link,
        "Auto-link every Bluesky post, Reddit post, official item, pickup and capture whose text or URL contains one of the URLs (full, or domain plus path slug) or terms, one per line; links are marked auto for review.",
    ),
    (tools.story_show, "Show a story with its links grouped by kind and where to open each one."),
    (tools.story_list, "List stories with link counts."),
    (
        tools.story_timeline,
        "Markdown timeline across everything linked to a story, by UTC time: captures, Wayback snapshots, official items with alert hits, Bluesky posts per hour with the top three, Reddit posts, pickups; CSV written alongside.",
    ),
    (
        tools.story_report,
        "Full Markdown story report: timeline, per-tool sections and the reports linked. Also written to reports.",
    ),
    (tools.cite_cases, "List citation tracer cases with origin, candidate and confirmed counts."),
    (
        tools.cite_new,
        "Start a citation case: a slug, a title and one or more origin URLs (one per line); each origin is captured through the archiver and its outlet, headline and publish time extracted. import_file gives a saved copy of the first origin if the site refuses fetches.",
    ),
    (
        tools.cite_add_origin,
        "Add another origin to a citation case (multi-origin stories), with optional comma separated outlet aliases for the attribution matcher.",
    ),
    (tools.cite_add, "Register a candidate page found by hand for a citation case."),
    (
        tools.cite_discover,
        "Find candidate pages that may cite the origins: GDELT and the local database by default, Brave and Google CSE when keys are set, then the outbound links of confirmed citers up to outlinks_depth; every search is recorded.",
    ),
    (
        tools.cite_capture,
        "Capture every found candidate through the archiver (existing captures are reused, refusals recorded with import instructions). browser=true renders each candidate in a headless browser (rendered DOM plus screenshot).",
    ),
    (
        tools.cite_analyse,
        "Confirm citations from captured HTML and text (link, headline, attribution, retell), build edges, generations, duplicate groups, and link origins and citers into a story of the same slug. Retellings are candidates for human verification, not findings.",
    ),
    (
        tools.cite_show,
        "Show a citation case: origins, candidates with status, generation, edge kinds and exclusions.",
    ),
    (
        tools.cite_graph,
        "Markdown generation tree, edge table and Mermaid source for a citation case; edges.csv written alongside.",
    ),
    (tools.cite_report, "Full Markdown citation report for a case. Also written to reports."),
]


def build_server() -> MCPServer:
    server = MCPServer(
        name="ttw-toolkit",
        title="TTW research toolkit",
        instructions=INSTRUCTIONS,
        version=__version__,
    )
    for fn, description in [*TOOLS, *EVIDENCE_TOOLS]:
        server.tool(name=fn.__name__, description=description)(fn)
    return server


def main() -> None:
    # A GUI app starts the connector without a shell profile: read the repo's .env so
    # research credentials and the opsec expectations are the ones the CLI would see.
    envfile.load_repo_env()
    build_server().run(transport="stdio")


if __name__ == "__main__":
    main()
