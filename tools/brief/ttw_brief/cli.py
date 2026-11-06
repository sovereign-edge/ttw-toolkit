"""ttw-brief: one cross-tool page for a window of time."""

from __future__ import annotations

import click

from ttw_brief.core import DEFAULT_SINCE, LAST, Brief
from ttw_brief.sections import plural
from ttw_core.timeutil import parse_interval

SINCE_HELP = "Window: an interval such as 24h, 48h or 7d, or 'last' for since the last brief."


def _since(ctx: click.Context, param: click.Parameter, value: str) -> str:
    text = value.strip().lower()
    if text != LAST:
        try:
            parse_interval(text)
        except ValueError as exc:
            raise click.BadParameter(f"{exc}, or 'last'") from exc
    return text


@click.group()
@click.pass_context
def main(ctx: click.Context) -> None:
    """Brief: what changed across every tool, and whether collection is healthy."""
    if ctx.obj is None:
        ctx.obj = Brief()


@main.command()
@click.option("--since", default=DEFAULT_SINCE, show_default=True, callback=_since,
              help=SINCE_HELP)
@click.pass_obj
def show(brief: Brief, since: str) -> None:
    """Print the brief as Markdown. Writes nothing."""
    click.echo(brief.text(since), nl=False)


@main.command()
@click.option("--since", default=LAST, show_default=True, callback=_since, help=SINCE_HELP)
@click.pass_obj
def write(brief: Brief, since: str) -> None:
    """Write the brief to data/reports/brief and record its window."""
    result = brief.write(since)
    click.echo(f"wrote {result.path}")
    click.echo(result.data.attention_text())


@main.command()
@click.option("--limit", default=20, show_default=True)
@click.pass_obj
def history(brief: Brief, limit: int) -> None:
    """Briefs written so far, newest first."""
    rows = brief.history(limit)
    if not rows:
        click.echo("No brief written yet.")
        return
    for r in rows:
        click.echo(
            f"{r['generated_at']}  {r['window_start']} to {r['window_end']}  "
            f"{plural(r['signals'], 'signal')}, {plural(r['problems'], 'problem')}  "
            f"{r['report_path'] or ''}"
        )
