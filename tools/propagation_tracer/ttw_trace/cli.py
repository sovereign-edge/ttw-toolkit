"""ttw-trace command line: a thin wrapper over ttw_trace.core.Tracer."""

from __future__ import annotations

from pathlib import Path

import click

from ttw_core.browser import BrowserUnavailable
from ttw_trace import __version__
from ttw_trace.core import OriginRefused, Tracer
from ttw_trace.relevance import DEFAULT_MIN_RELEVANCE
from ttw_trace.similarity import DEFAULT_THRESHOLD


@click.group()
@click.version_option(__version__, prog_name="ttw-trace")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Trace how a story propagated: find pickups via GDELT, capture them, and build a
    mutation ledger against the origin's claims."""
    ctx.obj = Tracer()


@main.command()
@click.argument("origin_url")
@click.option("--slug", required=True, help="Case name used in commands and report filenames.")
@click.option(
    "--import",
    "import_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Browser-saved HTML of the origin, for sites that refuse automated fetch.",
)
@click.pass_obj
def new(tracer: Tracer, origin_url: str, slug: str, import_file: Path | None) -> None:
    """Register a case, capture the origin through the archiver, and extract its claims."""
    try:
        case = tracer.new_case(origin_url, slug, import_file=import_file)
    except OriginRefused as exc:
        click.echo(f"case #{exc.case['id']} {slug} registered; origin not captured")
        click.echo(exc.instruction)
        raise SystemExit(2) from exc
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    n = len(tracer.claims(slug))
    click.echo(
        f"case #{case['id']} {slug}: origin capture {case['origin_capture_id']} "
        f"(lang {case['origin_lang']}), {n} claims extracted"
    )


@main.command()
@click.argument("slug")
@click.option(
    "--terms",
    "terms",
    multiple=True,
    required=True,
    help="Search term or quoted phrase. Repeatable.",
)
@click.option("--langs", default="en", show_default=True, help="Comma-separated: en,zh,zh-TW")
@click.option("--days", default=7, show_default=True, type=int)
@click.pass_obj
def search(tracer: Tracer, slug: str, terms: tuple[str, ...], langs: str, days: int) -> None:
    """Find pickups through every available provider (GDELT by default)."""
    lang_list = [x.strip() for x in langs.split(",") if x.strip()]
    try:
        s = tracer.search(slug, list(terms), lang_list, days)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    for name, n in s.per_provider.items():
        click.echo(f"{name}: {n} hits")
    for name, ok, reason in tracer.providers_status():
        if not ok:
            click.echo(f"{name}: unavailable ({reason})")
    click.echo(f"{s.hits} hits, {s.new_pickups} new pickups")
    for e in s.errors:
        click.echo(f"error: {e}", err=True)


@main.command()
@click.argument("slug")
@click.option("--limit", type=int, default=None, help="Capture at most this many pickups.")
@click.option(
    "--browser",
    is_flag=True,
    help="Render each pickup in a headless browser (rendered DOM plus screenshot).",
)
@click.pass_obj
def capture(tracer: Tracer, slug: str, limit: int | None, browser: bool) -> None:
    """Fetch and store every pickup not yet captured. Safe to interrupt and rerun."""
    try:
        s = tracer.capture(slug, limit=limit, browser=browser)
    except (LookupError, BrowserUnavailable) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"captured {s.captured}, refused {s.refused}, errors {s.errors}, "
        f"already captured {s.skipped}"
    )
    for i in s.instructions:
        click.echo(i)


@main.command()
@click.argument("slug")
@click.argument("url")
@click.option("--first-seen", default=None, help="When the pickup was first seen (ISO 8601 UTC).")
@click.option("--lang", default=None, help="Language code, e.g. en, zh, zh-TW.")
@click.option("--country", default=None)
@click.pass_obj
def add(
    tracer: Tracer,
    slug: str,
    url: str,
    first_seen: str | None,
    lang: str | None,
    country: str | None,
) -> None:
    """Register a pickup found by hand, so 'capture' fetches it like a search hit."""
    try:
        p = tracer.add_pickup(slug, url, first_seen_utc=first_seen, lang=lang, country=country)
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"pickup #{p['id']} {p['outlet']} ({p['source_provider']}) registered")


@main.command("import")
@click.argument("slug")
@click.argument("url")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.pass_obj
def import_cmd(tracer: Tracer, slug: str, url: str, file: Path) -> None:
    """Import a browser-saved HTML file as the capture of a blocked pickup."""
    try:
        p = tracer.import_pickup(slug, url, file)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"pickup #{p['id']} {p['outlet']} imported as capture {p['capture_id']}")


@main.command()
@click.argument("slug")
@click.option(
    "--min-shared",
    default=2,
    show_default=True,
    type=int,
    help="Entities a pickup sentence must share with an origin claim to count as covering it.",
)
@click.option(
    "--min-relevance",
    default=DEFAULT_MIN_RELEVANCE,
    show_default=True,
    type=int,
    help="Origin entities (named entities, quotes, the origin outlet) a pickup must share "
    "to be compared at all; below this it gets one not_relevant row.",
)
@click.option(
    "--no-anchor",
    is_flag=True,
    default=False,
    help="Do not require an anchor (an origin quote, the origin outlet's name or verbatim "
    "5-word runs); gate on the shared-entity count alone.",
)
@click.option(
    "--dup-threshold",
    default=DEFAULT_THRESHOLD,
    show_default=True,
    type=float,
    help="Estimated Jaccard similarity at or above which two pickups are duplicates.",
)
@click.pass_obj
def ledger(
    tracer: Tracer,
    slug: str,
    min_shared: int,
    min_relevance: int,
    no_anchor: bool,
    dup_threshold: float,
) -> None:
    """Build the mutation ledger: group duplicates, gate relevance, compare."""
    try:
        s = tracer.build_ledger(
            slug,
            min_shared_entities=min_shared,
            min_relevance=min_relevance,
            require_anchor=not no_anchor,
            dup_threshold=dup_threshold,
        )
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"compared {s.pickups_compared} pickups: additions {s.additions}, omissions {s.omissions}, "
        f"attribution changes {s.attribution_changes}, "
        f"quotes not in origin {s.quotes_not_in_origin}, "
        f"manual comparison required {s.manual_comparison_required}"
    )
    click.echo(
        f"excluded: {s.not_relevant} not relevant, {s.duplicates} duplicates in "
        f"{s.duplicate_groups} groups ({s.representatives} representatives)"
    )
    for norm, n in s.recurring_additions:
        click.echo(f"recurring addition: {norm} ({n} pickups)")
    for g in tracer.duplicate_groups(slug):
        members = ", ".join(str(m) for m in g.member_ids)
        click.echo(f"duplicate group {g.group}: {g.label} (pickups {members})")


@main.command()
@click.argument("slug")
@click.pass_obj
def timeline(tracer: Tracer, slug: str) -> None:
    """Write the Markdown and CSV timeline of pickups."""
    try:
        md, csv_path = tracer.write_timeline(slug)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"wrote {md}")
    click.echo(f"wrote {csv_path}")


@main.command()
@click.argument("slug")
@click.pass_obj
def report(tracer: Tracer, slug: str) -> None:
    """Write the full Markdown report."""
    try:
        path = tracer.write_report(slug)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"wrote {path}")


@main.command()
@click.pass_obj
def cases(tracer: Tracer) -> None:
    """List cases with pickup, capture and claim counts."""
    rows = tracer.cases()
    if not rows:
        click.echo("no cases")
        return
    for r in rows:
        click.echo(
            f"#{r['id']:<3} {r['slug']}  pickups={r['n_pickups']} captured={r['n_captured']} "
            f"claims={r['n_claims']} origin={r['origin_url']}"
        )


@main.command()
@click.pass_obj
def providers(tracer: Tracer) -> None:
    """Show which search providers are available."""
    for name, ok, reason in tracer.providers_status():
        click.echo(f"{name}: {'available' if ok else 'unavailable'} ({reason})")


if __name__ == "__main__":
    main()
