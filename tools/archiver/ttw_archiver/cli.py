"""ttw-archive command line."""

from __future__ import annotations

from pathlib import Path

import click

from ttw_archiver import __version__
from ttw_archiver.core import Archiver, CaptureOutcome
from ttw_core.browser import availability as browser_availability
from ttw_core.timeutil import format_interval, parse_interval


def _echo_outcome(o: CaptureOutcome) -> None:
    status = o.status if o.status is not None else "-"
    line = f"[{o.kind}] capture {o.capture_id} status={status} sha={o.sha256[:12]} {o.url}"
    if o.changed is not None:
        line += "  changed=" + ("YES" if o.changed else "no")
    if o.note:
        line += f"  ({o.note})"
    click.echo(line)
    if o.instruction:
        click.echo(o.instruction)


@click.group()
@click.version_option(__version__, prog_name="ttw-archive")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Archive web pages, diff their text over time, and submit them to the Wayback Machine."""
    ctx.obj = Archiver()


@main.command()
@click.argument("url")
@click.option("--label", default=None, help="Short label used in listings and report filenames.")
@click.option("--every", default=None, help="Re-capture interval for 'run', e.g. 6h, 30m, 2d.")
@click.option(
    "--browser",
    is_flag=True,
    help="Render in a headless browser now and on every scheduled capture (client-side sites).",
)
@click.pass_obj
def add(arch: Archiver, url: str, label: str | None, every: str | None, browser: bool) -> None:
    """Register a URL, capture it now, and record its earliest Wayback snapshot."""
    if every:
        parse_interval(every)
    tracked, outcome, earliest = arch.add(url, label=label, every=every, browser=browser)
    click.echo(
        f"tracked #{tracked['id']} {url}"
        + (f" every {every}" if every else "")
        + (" (browser)" if tracked["browser"] else "")
    )
    _echo_outcome(outcome)
    if earliest:
        click.echo(f"earliest wayback: {earliest.archived_at} {earliest.archive_url}")
    else:
        click.echo("earliest wayback: none found")


@main.command()
@click.argument("ref")
@click.pass_obj
@click.option(
    "--browser/--no-browser",
    default=None,
    help="Render in a headless browser for this capture (default: the URL's own setting).",
)
def capture(arch: Archiver, ref: str, browser: bool | None) -> None:
    """Capture a tracked URL (by URL or id) now."""
    _echo_outcome(arch.capture(ref, browser=browser))


@main.command()
def browser() -> None:
    """Say whether headless browser captures can run here, and how to enable them."""
    a = browser_availability()
    click.echo(f"headless browser: {a}")
    if not a.ok:
        raise SystemExit(1)


@main.command()
@click.pass_obj
def run(arch: Archiver) -> None:
    """Capture every tracked URL whose interval has elapsed. Safe to call from cron or launchd."""
    outcomes = arch.run()
    if not outcomes:
        return
    for o in outcomes:
        _echo_outcome(o)


@main.command()
@click.argument("ref")
@click.option("--from", "from_id", type=int, default=None, help="Earlier capture id.")
@click.option("--to", "to_id", type=int, default=None, help="Later capture id.")
@click.pass_obj
def diff(arch: Archiver, ref: str, from_id: int | None, to_id: int | None) -> None:
    """Show the text diff between two captures (default: previous vs latest)."""
    try:
        d = arch.diff(ref, from_id, to_id)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    flag = "CHANGED" if d["changed"] else "no material change"
    click.echo(
        f"captures {d['from_capture']} -> {d['to_capture']}: {flag} "
        f"(+{d['added_chars']} / -{d['removed_chars']} chars)"
    )
    click.echo(d["unified_diff"] or "(identical text)")


@main.command("list")
@click.option("--changed", is_flag=True, help="Only URLs with at least one material text change.")
@click.pass_obj
def list_cmd(arch: Archiver, changed: bool) -> None:
    """List tracked URLs."""
    rows = arch.list_tracked(changed_only=changed)
    if not rows:
        click.echo("nothing tracked" + (" with changes" if changed else ""))
        return
    for r in rows:
        every = format_interval(r["interval_seconds"]) if r["interval_seconds"] else "manual"
        click.echo(
            f"#{r['id']:<3} {r['url']}\n"
            f"     label={r['label'] or '-'} every={every} captures={r['n_captures']} "
            f"changed={r['n_changed']} last={r['last_capture_at'] or '-'} "
            f"last_kind={r['last_kind'] or '-'}"
        )


@main.command()
@click.argument("ref")
@click.pass_obj
def wayback(arch: Archiver, ref: str) -> None:
    """Submit the URL to Save Page Now and record the archive URL."""
    snap, result = arch.wayback_save(ref)
    if snap:
        click.echo(f"saved: {snap.archived_at} {snap.archive_url}")
    else:
        status = result.status if result.status is not None else "no response"
        raise click.ClickException(
            f"Save Page Now did not return an archive URL (status {status}). "
            f"{result.error or result.reason or ''}".strip()
        )


@main.command("import")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--url", required=True, help="The URL the file was saved from.")
@click.option(
    "--captured-at", default=None, help="When the copy was saved (ISO 8601 UTC). Default: now."
)
@click.option("--label", default=None)
@click.pass_obj
def import_cmd(
    arch: Archiver, file: Path, url: str, captured_at: str | None, label: str | None
) -> None:
    """Import a browser-saved HTML file as a manual capture of URL."""
    _echo_outcome(arch.import_file(file, url, captured_at=captured_at, label=label))


@main.command()
@click.argument("ref")
@click.pass_obj
def report(arch: Archiver, ref: str) -> None:
    """Write a Markdown timeline of captures, diffs and Wayback snapshots for one URL."""
    try:
        path = arch.write_report(ref)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"wrote {path}")


if __name__ == "__main__":
    main()
