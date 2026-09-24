"""ttw-watch command line: a thin wrapper over ttw_watch.core.OfficialWatch."""

from __future__ import annotations

import re

import click

from ttw_core.timeutil import format_interval, parse_interval
from ttw_watch import __version__
from ttw_watch.core import OfficialWatch, PairResult


@click.group()
@click.version_option(__version__, prog_name="ttw-watch")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Official source watcher: poll ministry, White House, Pentagon and State pages and
    feeds, alert on keywords, compare language editions."""
    ctx.obj = OfficialWatch()


# sources -----------------------------------------------------------------------------


@main.group()
def sources() -> None:
    """List, add or disable sources (sources.yaml)."""


@sources.command("list")
@click.pass_obj
def sources_list(watch: OfficialWatch) -> None:
    """List configured sources with verification and last-run state."""
    for s in watch.sources():
        flags = ("on" if s.enabled else "off") + ", " + ("verified" if s.verified else "unverified")
        pair = f" pair={s.pair_key}" if s.pair_key else ""
        every = format_interval(s.interval_seconds)
        click.echo(f"{s.name:<24} {s.type:<10} {s.lang:<3} every {every}{pair} [{flags}]")
        click.echo(f"    {s.url}")
        if s.last_run_at:
            status = s.last_status if s.last_status is not None else "-"
            tail = f"  error: {s.last_error}" if s.last_error else ""
            click.echo(f"    last run {s.last_run_at} status {status}{tail}")


@sources.command("add")
@click.argument("name")
@click.argument("url")
@click.option("--type", "type_", type=click.Choice(["rss", "html-index", "sitemap"]), required=True)
@click.option("--lang", type=click.Choice(["zh", "en", "any"]), required=True)
@click.option("--pair-key", default=None, help="Link zh and en editions of the same source.")
@click.option("--selector", default=None, help="Item selector for html-index (CSS or XPath).")
@click.option("--every", default="30m", show_default=True, help="Poll interval, e.g. 30m, 6h.")
@click.pass_obj
def sources_add(
    watch: OfficialWatch,
    name: str,
    url: str,
    type_: str,
    lang: str,
    pair_key: str | None,
    selector: str | None,
    every: str,
) -> None:
    """Add a source (or replace one with the same name) in the operator copy of sources.yaml."""
    try:
        parse_interval(every)
        s = watch.add_source(
            name, url, type_, lang, pair_key=pair_key, selector=selector, every=every
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"added {s.name} ({s.type}, {s.lang}) {s.url}")


@sources.command("disable")
@click.argument("name")
@click.pass_obj
def sources_disable(watch: OfficialWatch, name: str) -> None:
    """Disable a source without deleting it."""
    try:
        watch.set_enabled(name, False)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"disabled {name}")


@sources.command("enable")
@click.argument("name")
@click.pass_obj
def sources_enable(watch: OfficialWatch, name: str) -> None:
    """Re-enable a disabled source."""
    try:
        watch.set_enabled(name, True)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"enabled {name}")


# run ----------------------------------------------------------------------------------


@main.command()
@click.option("--force", is_flag=True, help="Poll every enabled source even if not yet due.")
@click.option("--source", "names", multiple=True, help="Only these sources (repeatable).")
@click.option(
    "--verbose", "-v", is_flag=True, help="Also print a summary line when nothing is new."
)
@click.pass_obj
def run(watch: OfficialWatch, force: bool, names: tuple[str, ...], verbose: bool) -> None:
    """Poll enabled sources that are due, capture new items, scan for alerts.

    Quiet unless something is new, matched or failed; suitable for launchd every 30 minutes.
    """
    try:
        summary = watch.run(list(names) or None, force=force)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    for item in summary.new_items:
        flag = "" if item["status"] == "captured" else f" [{item['status']}]"
        click.echo(
            f"NEW  {item['source']:<22} {item['title'] or '(untitled)'}{flag}\n     {item['url']}"
        )
    for a in summary.alerts:
        click.echo(f"ALERT `{a['pattern']}` in {a['source']}: {a['title'] or '(untitled)'}")
        click.echo(f"     > {a['sentence']}\n     {a['url']}")
    for name, error in summary.failures:
        click.echo(f"FAIL {name}: {error}")
    if verbose or not summary.quiet:
        archived = (
            f"{summary.archived} archived"
            if summary.archiver_available
            else "archiver not installed"
        )
        click.echo(
            f"run {summary.run_id}: {len(summary.sources_run)} sources polled, "
            f"{len(summary.new_items)} new, {len(summary.alerts)} alerts, "
            f"{len(summary.failures)} failures, {archived}, "
            f"{len(summary.skipped_not_due)} not due"
        )


# alerts -------------------------------------------------------------------------------


@main.group()
def alerts() -> None:
    """Keyword and regex alert rules."""


@alerts.command("add")
@click.argument("pattern")
@click.option("--lang", type=click.Choice(["zh", "en", "any"]), default="any", show_default=True)
@click.pass_obj
def alerts_add(watch: OfficialWatch, pattern: str, lang: str) -> None:
    """Add a keyword (case-insensitive substring) or /regex/ rule. Idempotent."""
    try:
        row = watch.add_alert(pattern, lang)
    except (ValueError, re.error) as exc:
        raise click.ClickException(f"bad pattern: {exc}") from exc
    click.echo(f"rule #{row['id']} `{row['pattern']}` lang={row['lang']}")


@alerts.command("show")
@click.option("--hits", is_flag=True, help="Also show recent matches.")
@click.option("--since", default="7d", show_default=True, help="Window for --hits.")
@click.pass_obj
def alerts_show(watch: OfficialWatch, hits: bool, since: str) -> None:
    """Show alert rules (and, with --hits, recent matches)."""
    rules = watch.alerts()
    if not rules:
        click.echo('no alert rules; add one with: ttw-watch alerts add "<keyword>" --lang zh')
    for r in rules:
        click.echo(f"#{r['id']:<3} `{r['pattern']}` lang={r['lang']} since {r['created_at']}")
    if hits:
        for h in watch.alert_hits(since_seconds=parse_interval(since)):
            click.echo(f"{h['created_at']} `{h['pattern']}` {h['source']}: {h['title']}")
            click.echo(f"    > {h['sentence']}\n    {h['url']}")


@alerts.command("remove")
@click.argument("rule_id", type=int)
@click.pass_obj
def alerts_remove(watch: OfficialWatch, rule_id: int) -> None:
    """Remove a rule and its recorded matches."""
    watch.remove_alert(rule_id)
    click.echo(f"removed rule #{rule_id}")


# pair check ---------------------------------------------------------------------------


def _echo_pair(pr: PairResult) -> None:
    if len(pr.langs) != 2:
        have = ", ".join(pr.langs) or "none"
        click.echo(f"pair {pr.pair_key}: needs items in two languages (have: {have})")
        return
    click.echo(
        f"pair {pr.pair_key}: from {pr.overlap_start}, {pr.matched} matched, {len(pr.gaps)} gaps, "
        f"{len(pr.pending)} pending, {pr.skipped_outside_overlap} older than overlap, "
        f"{len(pr.unparsed)} unparsed"
    )
    for g in pr.gaps:
        click.echo(f"GAP missing in {g.missing_in_lang}: {g.item['title']}")
        click.echo(f"    {g.reason}\n    {g.item['url']}")
    for g in pr.pending:
        click.echo(f"pending ({g.missing_in_lang}): {g.item['title']}\n    {g.reason}")


@main.command("pair-check")
@click.option("--pair", "pair_key", default=None, help="Pair key, e.g. mfa. Default: every pair.")
@click.pass_obj
def pair_check(watch: OfficialWatch, pair_key: str | None) -> None:
    """Compare zh and en editions of a paired source and list edition gaps."""
    keys = [pair_key] if pair_key else watch.pairs()
    if not keys:
        click.echo("no paired sources")
    for key in keys:
        _echo_pair(watch.pair_check(key))


# digest -------------------------------------------------------------------------------


@main.command()
@click.option("--since", default="24h", show_default=True, help="Window, e.g. 24h, 3d.")
@click.option("--stdout", "to_stdout", is_flag=True, help="Print the digest instead of writing it.")
@click.pass_obj
def digest(watch: OfficialWatch, since: str, to_stdout: bool) -> None:
    """Write a Markdown digest: new items, alert hits, edition gaps, failed sources."""
    try:
        seconds = parse_interval(since)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if to_stdout:
        body, _, _ = watch.digest_markdown(seconds)
        click.echo(body)
        return
    click.echo(f"wrote {watch.write_digest(seconds)}")


if __name__ == "__main__":
    main()
