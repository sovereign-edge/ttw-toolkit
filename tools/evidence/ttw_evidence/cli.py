"""ttw-evidence command line."""

from __future__ import annotations

from pathlib import Path

import click

from ttw_evidence import __version__
from ttw_evidence.core import Evidence


def _ev(ctx: click.Context) -> Evidence:
    if ctx.obj is None:
        ctx.obj = Evidence()
    return ctx.obj


@click.group()
@click.version_option(__version__, prog_name="ttw-evidence")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Evidence provenance: WARC records, daily manifests, trusted timestamps, bundles."""


@main.group()
def warc() -> None:
    """WARC records for every capture."""


@warc.command("sync")
@click.pass_context
def warc_sync(ctx: click.Context) -> None:
    """Backfill WARC records for captures without one whose raw file exists."""
    r = _ev(ctx).warc_sync()
    click.echo(
        f"scanned {r.scanned}, written {r.written}, skipped (raw missing) {r.skipped_missing}, "
        f"failed {r.failed}"
    )
    for cid, err in r.errors:
        click.echo(f"  capture {cid}: {err}")


@warc.command("verify")
@click.option("--since", default=None, help="Only captures newer than this, e.g. 7d.")
@click.pass_context
def warc_verify(ctx: click.Context, since: str | None) -> None:
    """Check every referenced WARC record's payload against the captures row."""
    checks = _ev(ctx).warc_verify(since)
    bad = 0
    for c in checks:
        if c.result != "ok":
            bad += 1
        line = f"{c.result:<8} capture {c.capture_id} {c.warc_path} {c.record_id}"
        click.echo(line + (f"  ({c.detail})" if c.detail else ""))
    click.echo(f"{len(checks)} records checked, {bad} not ok")
    if bad:
        ctx.exit(1)


@main.command()
@click.option("--date", default=None, help="UTC day YYYY-MM-DD (default: today).")
@click.pass_context
def manifest(ctx: click.Context, date: str | None) -> None:
    """Write data/manifests/<date>.sha256 for that day's raw, text and WARC files."""
    r = _ev(ctx).manifest(date)
    state = "written" if r.changed else "unchanged"
    click.echo(f"{state}: {r.path} ({r.lines} files, sha256 {r.sha256[:12]}, manifest #{r.id})")
    if r.superseded_path:
        click.echo(f"previous manifest kept as {r.superseded_path}")
    for m in r.missing:
        click.echo(f"  missing on disk, not listed: {m}")


@main.command()
@click.option("--date", default=None, help="UTC day YYYY-MM-DD (default: today).")
@click.option(
    "--tsa-url", default=None, help="RFC 3161 endpoint (default: TTW_TSA_URL or freetsa)."
)
@click.option("--no-ots", is_flag=True, help="Skip OpenTimestamps even if 'ots' is installed.")
@click.pass_context
def timestamp(ctx: click.Context, date: str | None, tsa_url: str | None, no_ots: bool) -> None:
    """Obtain a trusted timestamp for the day's manifest."""
    try:
        results = _ev(ctx).timestamp(date, tsa_url=tsa_url, ots=not no_ots)
    except (LookupError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    failed = False
    for r in results:
        if r.error:
            failed = failed or r.method == "rfc3161"
            click.echo(f"{r.method}: failed, {r.error}")
        else:
            state = "verified" if r.verified else "stored, not verified"
            click.echo(f"{r.method}: {state} {r.timestamp_utc or ''} token {r.token_path}")
        for n in r.notes:
            click.echo(f"  note: {n}")
    if failed:
        ctx.exit(1)


@main.command()
@click.option("--date", default=None, help="UTC day YYYY-MM-DD (default: today).")
@click.pass_context
def verify(ctx: click.Context, date: str | None) -> None:
    """Recompute the manifest hashes and check the RFC 3161 token."""
    try:
        lines = _ev(ctx).verify(date)
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    bad = 0
    for line in lines:
        bad += line.result != "ok"
        click.echo(
            f"{line.result:<8} {line.kind:<9} {line.path}"
            + (f"  ({line.detail})" if line.detail else "")
        )
    click.echo(f"{len(lines)} checks, {bad} not ok")
    if bad:
        ctx.exit(1)


@main.command()
@click.option("--url", default=None, help="Tracked URL (archiver) or its id.")
@click.option("--tool", default=None, help="Every capture by this tool (with --since).")
@click.option("--since", default=None, help="With --tool: only captures newer than, e.g. 7d.")
@click.option("--capture", "captures", multiple=True, type=int, help="Capture id (repeatable).")
@click.option("--story", default=None, help="Story slug (needs ttw-story).")
@click.option("--out", required=True, type=click.Path(dir_okay=False, path_type=Path))
@click.pass_context
def export(
    ctx: click.Context,
    url: str | None,
    tool: str | None,
    since: str | None,
    captures: tuple[int, ...],
    story: str | None,
    out: Path,
) -> None:
    """Write a zip bundle: raw and text files, WARC records, rows, manifests and tokens."""
    if not (url or tool or captures or story):
        raise click.UsageError("select captures with --url, --tool, --capture or --story")
    try:
        r = _ev(ctx).export(
            out, url=url, tool=tool, since=since, capture_ids=list(captures), story=story
        )
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"wrote {r.path}: {len(r.capture_ids)} captures, {len(r.files)} files, "
        f"proofs for {', '.join(r.manifest_dates) or 'no day'}, sha256 {r.sha256}"
    )


@main.command()
@click.pass_context
def manifests(ctx: click.Context) -> None:
    """List manifests."""
    for m in _ev(ctx).manifests():
        flag = " superseded" if m["superseded"] else ""
        click.echo(
            f"#{m['id']} {m['date']} {m['path']} {m['sha256'][:12]} {m['generated_at']}{flag}"
        )


@main.command()
@click.pass_context
def timestamps(ctx: click.Context) -> None:
    """List timestamps."""
    for t in _ev(ctx).timestamps():
        state = "verified" if t["verified"] else (t["error"] or "unverified")
        click.echo(
            f"#{t['id']} {t['date']} {t['method']} {t['timestamp_utc'] or '-'} "
            f"{t['token_path'] or '-'} {state}"
        )
