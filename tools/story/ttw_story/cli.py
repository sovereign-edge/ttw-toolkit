"""Command line entry points: ttw-search (index and query) and ttw-story (stories)."""

from __future__ import annotations

import sys
import time

import click

from ttw_core import report
from ttw_core.timeutil import parse_interval
from ttw_story.search import KINDS, QueryError, Search
from ttw_story.stories import LINK_KINDS, Stories


def _fail(message: str, code: int = 2) -> None:
    click.echo(message, err=True)
    sys.exit(code)


def index_table(summary) -> str:
    rows = [
        [kind, c["added"], c["updated"], c["skipped"], c["added"] + c["updated"] + c["skipped"]]
        for kind, c in sorted(summary.by_kind.items())
    ]
    rows.append(["total", summary.added, summary.updated, summary.skipped, summary.total])
    return report.table(["kind", "added", "updated", "skipped", "documents"], rows)


def hits_table(hits) -> str:
    if not hits:
        return "No hits."
    return report.table(
        ["kind", "when (UTC)", "title", "snippet", "reference"],
        [[h.kind, h.when_utc, h.title, h.snippet, h.link or h.url] for h in hits],
    )


# ttw-search --------------------------------------------------------------------------


class _SearchGroup(click.Group):
    """A group whose unknown first argument is the query for the 'query' command."""

    def resolve_command(self, ctx, args):
        name = args[0] if args else ""
        cmd = self.get_command(ctx, name)
        if cmd is not None and not name.startswith("-"):
            return name, cmd, args[1:]
        return "query", self.commands["query"], list(args)


@click.group(
    cls=_SearchGroup,
    invoke_without_command=False,
    context_settings={"ignore_unknown_options": True, "help_option_names": ["-h", "--help"]},
)
def search_main() -> None:
    """Full-text search across every tool: ttw-search "<query>" or ttw-search index.

    Plain text is matched as a substring (trigram, case-insensitive, Chinese included,
    at least three characters). FTS5 syntax passes through when it uses quotes,
    parentheses, AND, OR, NOT or NEAR.
    """


@search_main.command("index")
@click.option("--full", is_flag=True, help="Rebuild the index from scratch.")
def search_index(full: bool) -> None:
    """Index new and changed documents (idempotent)."""
    started = time.monotonic()
    summary = Search().index(full=full)
    click.echo(index_table(summary))
    click.echo(f"Indexed in {time.monotonic() - started:.1f}s.")


@search_main.command("query")
@click.argument("query", nargs=-1, required=True)
@click.option("--kind", type=click.Choice(KINDS), default=None)
@click.option("--tool", default=None, help="archiver, bsky-monitor, official-watch, ...")
@click.option("--since", default=None, help="Window like 7d or 12h, by document time.")
@click.option("--limit", default=30, show_default=True)
def search_query(query: tuple[str, ...], kind, tool, since, limit) -> None:
    """Search the index."""
    text = " ".join(query)
    since_s = None
    if since:
        try:
            since_s = parse_interval(since)
        except ValueError as exc:
            _fail(str(exc))
    try:
        hits = Search().query(text, kind=kind, tool=tool, since_seconds=since_s, limit=limit)
    except QueryError as exc:
        _fail(str(exc))
    click.echo(hits_table(hits))


# ttw-story ---------------------------------------------------------------------------


@click.group()
def story_main() -> None:
    """Stories: group things from every tool under one slug, then timeline and report."""


@story_main.command("new")
@click.argument("slug")
@click.option("--title", required=True)
@click.option("--notes", default=None)
def story_new(slug: str, title: str, notes: str | None) -> None:
    """Create a story."""
    try:
        row = Stories().new(slug, title, notes)
    except ValueError as exc:
        _fail(str(exc))
    click.echo(f"Story #{row['id']} {row['slug']}: {row['title']}")


@story_main.command("link")
@click.argument("slug")
@click.argument("kind", type=click.Choice(LINK_KINDS))
@click.argument("ref")
@click.option("--note", default=None)
def story_link(slug: str, kind: str, ref: str, note: str | None) -> None:
    """Link a thing: tracked_url <id>, capture <id>, bsky_post <at-uri>,
    telegram_post <channel/id>, reddit_post <id>, watch_item <id>, trace_case <slug>,
    trace_pickup <id>, report <tool/file.md>."""
    try:
        link, created = Stories().link(slug, kind, ref, note=note)
    except (LookupError, ValueError) as exc:
        _fail(str(exc))
    click.echo(("Linked " if created else "Already linked ") + f"{kind} {ref}: {link['title']}")


@story_main.command("unlink")
@click.argument("slug")
@click.argument("kind", type=click.Choice(LINK_KINDS))
@click.argument("ref")
def story_unlink(slug: str, kind: str, ref: str) -> None:
    """Remove a link."""
    try:
        removed = Stories().unlink(slug, kind, ref)
    except LookupError as exc:
        _fail(str(exc))
    click.echo(f"Unlinked {kind} {ref}." if removed else f"{kind} {ref} was not linked.")


@story_main.command("auto")
@click.argument("slug")
@click.option("--url", "urls", multiple=True, help="Match by full URL or domain plus path slug.")
@click.option("--term", "terms", multiple=True, help="Match by substring (3+ characters).")
def story_auto(slug: str, urls: tuple[str, ...], terms: tuple[str, ...]) -> None:
    """Auto-link posts, items, pickups and captures that mention the URLs or terms.
    Uses the search index: run 'ttw-search index' first."""
    if not urls and not terms:
        _fail("Give at least one --url or --term.")
    try:
        s = Stories().auto_link(slug, urls=list(urls), terms=list(terms))
    except LookupError as exc:
        _fail(str(exc))
    for note in s.notes:
        click.echo("note: " + note)
    for link in s.linked:
        click.echo(
            f"linked {link['kind']} {link['ref']}: {link['title']}  [{'; '.join(link['matched'])}]"
        )
    click.echo(
        f"{len(s.linked)} linked, {s.already} already linked, {s.skipped} skipped as redundant "
        f"({len(s.queries)} queries)."
    )


@story_main.command("show")
@click.argument("slug")
def story_show(slug: str) -> None:
    """Show a story and its links grouped by kind."""
    st = Stories()
    try:
        story = st._require(slug)
    except LookupError as exc:
        _fail(str(exc))
    click.echo(f"# {story['title']}\n\nslug {story['slug']}, created {story['created_at']}")
    if story["notes"]:
        click.echo("\n" + story["notes"])
    links = st.links(slug)
    if not links:
        click.echo("\nNothing linked yet.")
        return
    click.echo("")
    click.echo(
        report.table(
            ["kind", "ref", "title", "source", "note", "reference"],
            [
                [
                    x["kind"],
                    x["ref"],
                    x["title"],
                    x["source"],
                    x["note"] or "",
                    x["link"] or x["url"],
                ]
                for x in links
            ],
        )
    )


@story_main.command("timeline")
@click.argument("slug")
def story_timeline(slug: str) -> None:
    """Markdown timeline across every linked thing, plus a CSV next to it."""
    st = Stories()
    try:
        md, csv_path = st.write_timeline(slug)
    except LookupError as exc:
        _fail(str(exc))
    click.echo(st.timeline_markdown(slug))
    click.echo(f"\nWritten to {md} and {csv_path}")


@story_main.command("report")
@click.argument("slug")
def story_report(slug: str) -> None:
    """Full Markdown report: timeline, per-tool sections, reports linked."""
    try:
        path = Stories().write_report(slug)
    except LookupError as exc:
        _fail(str(exc))
    click.echo(f"Written to {path}")


@story_main.command("list")
def story_list() -> None:
    """List stories."""
    rows = Stories().list()
    if not rows:
        click.echo("No stories.")
        return
    click.echo(
        report.table(
            ["slug", "title", "links", "created (UTC)"],
            [[r["slug"], r["title"], r["n_links"], r["created_at"]] for r in rows],
        )
    )
