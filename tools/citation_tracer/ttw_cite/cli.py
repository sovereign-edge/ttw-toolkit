"""ttw-cite command line: a thin wrapper over ttw_cite.core.CitationTracer."""

from __future__ import annotations

from pathlib import Path

import click
from ttw_trace.relevance import DEFAULT_MIN_RELEVANCE

from ttw_cite import __version__
from ttw_cite.core import DEFAULT_PROVIDERS, DISCLAIMER, CitationTracer, OriginRefused
from ttw_core.browser import BrowserUnavailable


@click.group()
@click.version_option(__version__, prog_name="ttw-cite")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Trace who cites an origin article: discover candidates, capture them, confirm
    links, headlines, attributions and retellings from the captured HTML, and build the
    generation chain."""
    ctx.obj = CitationTracer()


def _csv(text: str | None) -> list[str] | None:
    if not text:
        return None
    return [x.strip() for x in text.split(",") if x.strip()]


@main.command()
@click.argument("slug")
@click.option("--title", required=True, help="Case title used in reports.")
@click.option("--origin", "origins", multiple=True, required=True, help="Origin URL. Repeatable.")
@click.option(
    "--import",
    "import_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Browser-saved HTML of the first origin, for sites that refuse automated fetch.",
)
@click.pass_obj
def new(
    tracer: CitationTracer, slug: str, title: str, origins: tuple[str, ...], import_file
) -> None:
    """Register a case and capture its origins through the archiver."""
    try:
        case = tracer.new_case(slug, title, list(origins), import_file=import_file)
    except OriginRefused as exc:
        click.echo(f"case {slug}: origin not captured: {exc.url}")
        click.echo(exc.instruction)
        raise SystemExit(2) from exc
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"case #{case['id']} {slug}: {case['title']}")
    for o in tracer.origins(slug):
        click.echo(
            f"  origin #{o['id']} {o['outlet']}: capture {o['capture_id']}, "
            f"headline {o['headline']!r}, published {o['published_at'] or 'unknown'}"
        )


@main.command("add-origin")
@click.argument("slug")
@click.argument("url")
@click.option("--outlet-alias", "aliases", multiple=True, help="Extra outlet name. Repeatable.")
@click.option(
    "--import",
    "import_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
)
@click.pass_obj
def add_origin(tracer: CitationTracer, slug: str, url: str, aliases, import_file) -> None:
    """Add an origin to a case (multi-origin stories) and capture it."""
    try:
        o = tracer.add_origin(slug, url, outlet_aliases=list(aliases), import_file=import_file)
    except OriginRefused as exc:
        click.echo(exc.instruction)
        raise SystemExit(2) from exc
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"origin #{o['id']} {o['outlet']}: capture {o['capture_id']}, headline {o['headline']!r}"
    )


@main.command()
@click.argument("slug")
@click.argument("url")
@click.option("--note", default=None, help="Where the page was found.")
@click.pass_obj
def add(tracer: CitationTracer, slug: str, url: str, note: str | None) -> None:
    """Register a candidate found by hand."""
    try:
        k = tracer.add_candidate(slug, url, note=note)
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"candidate #{k['id']} {k['outlet']} ({k['source_provider']}) registered")


@main.command()
@click.argument("slug")
@click.option("--days", default=14, show_default=True, type=int)
@click.option("--langs", default="en", show_default=True, help="Comma-separated: en,zh,zh-TW")
@click.option(
    "--providers",
    default=",".join(DEFAULT_PROVIDERS),
    show_default=True,
    help="Comma-separated subset of gdelt,local,brave,google_cse",
)
@click.option("--outlinks-depth", default=1, show_default=True, type=int)
@click.pass_obj
def discover(
    tracer: CitationTracer, slug: str, days: int, langs: str, providers: str, outlinks_depth: int
) -> None:
    """Find candidate pages through the providers and the outbound links of confirmed citers."""
    try:
        s = tracer.discover(
            slug,
            days=days,
            langs=_csv(langs),
            providers=_csv(providers),
            outlinks_depth=outlinks_depth,
        )
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    for name, n in s.per_provider.items():
        click.echo(f"{name}: {n} candidates")
    click.echo(f"{s.candidates_found} found, {s.new} new, {s.searches} searches recorded")
    for e in s.errors:
        click.echo(f"error: {e}", err=True)


@main.command()
@click.argument("slug")
@click.option("--limit", type=int, default=None, help="Capture at most this many candidates.")
@click.option(
    "--browser",
    is_flag=True,
    help="Render each candidate in a headless browser (rendered DOM plus screenshot).",
)
@click.pass_obj
def capture(tracer: CitationTracer, slug: str, limit: int | None, browser: bool) -> None:
    """Capture every found candidate through the archiver. Safe to interrupt and rerun."""
    try:
        s = tracer.capture(slug, limit=limit, browser=browser)
    except (LookupError, BrowserUnavailable) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"captured {s.captured}, refused {s.refused}, errors {s.errors}, skipped {s.skipped}"
    )
    for i in s.instructions:
        click.echo(i)


@main.command("import")
@click.argument("slug")
@click.argument("url")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.pass_obj
def import_(tracer: CitationTracer, slug: str, url: str, file: Path) -> None:
    """Enter a browser-saved copy of a refused candidate."""
    try:
        k = tracer.import_candidate(slug, url, file)
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"candidate #{k['id']} {k['outlet']}: capture {k['capture_id']} imported")


@main.command()
@click.argument("slug")
@click.option("--min-relevance", default=DEFAULT_MIN_RELEVANCE, show_default=True, type=int)
@click.pass_obj
def analyse(tracer: CitationTracer, slug: str, min_relevance: int) -> None:
    """Confirm citations from captured HTML, build edges, generations and duplicate groups."""
    try:
        s = tracer.analyse(slug, min_relevance=min_relevance)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(DISCLAIMER)
    click.echo(
        f"{s.analysed} analysed: {s.linked} link, {s.headline} headline, "
        f"{s.attributed} attribution, {s.retold} retell; {s.excluded} excluded, "
        f"{s.orphans} orphans, {s.duplicate_groups} duplicate groups, "
        f"max generation {s.max_generation}"
    )
    if s.story_slug:
        click.echo(f"story {s.story_slug}: {s.story_links} new auto links")


@main.command()
@click.argument("slug")
@click.pass_obj
def graph(tracer: CitationTracer, slug: str) -> None:
    """Write the generation tree, edge table and Mermaid source, plus edges.csv."""
    try:
        md, csv_path = tracer.write_graph(slug)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(tracer.graph_markdown(slug))
    click.echo(f"written to {md} and {csv_path}")


@main.command()
@click.argument("slug")
@click.pass_obj
def report(tracer: CitationTracer, slug: str) -> None:
    """Write the full Markdown report."""
    try:
        path = tracer.write_report(slug)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"written to {path}")


@main.command()
@click.argument("slug")
@click.pass_obj
def show(tracer: CitationTracer, slug: str) -> None:
    """Origins, generations and candidates of a case."""
    try:
        case = tracer._require(slug)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"{case['slug']}: {case['title']} (created {case['created_at']})")
    for o in tracer.origins(slug):
        click.echo(f"  origin #{o['id']} {o['outlet']} gen 0: {o['url']}")
    for gen, rows in tracer.generations(slug).items():
        for k in rows:
            click.echo(f"  gen {gen} #{k['id']} {k['outlet']} [{k['kinds']}]: {k['url']}")
    for k in tracer.candidates(slug):
        if k["generation"] is None:
            flag = "orphan" if k["orphan"] else k["status"]
            click.echo(f"  {flag} #{k['id']} {k['outlet']} ({k['source_provider']}): {k['url']}")


@main.command()
@click.pass_obj
def cases(tracer: CitationTracer) -> None:
    """List cases."""
    rows = tracer.cases()
    if not rows:
        click.echo("no cases")
    for c in rows:
        click.echo(
            f"{c['slug']}: {c['title']}; {c['n_origins']} origins, {c['n_candidates']} candidates, "
            f"{c['n_confirmed']} confirmed, max generation {c['max_generation'] or 0}"
        )


@main.command()
@click.pass_obj
def providers(tracer: CitationTracer) -> None:
    """Show which discovery providers are available."""
    for name, ok, reason in tracer.providers_status():
        click.echo(f"{name}: {'available' if ok else 'unavailable'} ({reason})")
