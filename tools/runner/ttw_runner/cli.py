"""ttw-run command line: a thin wrapper over ttw_runner.core.Runner."""

from __future__ import annotations

from pathlib import Path

import click

from ttw_core import paths
from ttw_core.timeutil import parse_interval
from ttw_runner import __version__, envfile, launchd
from ttw_runner.core import GATE_POLICIES, Runner, RunnerBusy, render_run

BUSY_EXIT = 3
# A run that finished but had failed steps, or network steps the opsec gate held back.
ATTENTION_EXIT = 4


def _finish(result) -> None:
    click.echo(render_run(result))
    if result.needs_attention:
        raise SystemExit(ATTENTION_EXIT)


@click.group()
@click.version_option(__version__, prog_name="ttw-run")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Run the toolkit's periodic steps on a schedule, behind an opsec gate."""
    if ctx.obj is None:
        envfile.load_repo_env()
        ctx.obj = Runner()


@main.command()
@click.pass_obj
def steps(runner: Runner) -> None:
    """List the steps in run order with interval, state and last outcome."""
    click.echo(f"opsec gate: {runner.gate()}")
    if runner.offline():
        click.echo("TTW_OFFLINE is set: runs skip the network steps (they stay due) and the check")
    for s in runner.steps():
        state = "on " if s["enabled"] else "off"
        flag = "due" if s["due"] else "   "
        kind = "net  " if s["network"] else "local"
        last = s["last_started_at"] or "never"
        outcome = f"{s['last_status']}: {s['last_result']}" if s["last_status"] else ""
        args = " ".join(f"{k}={v}" for k, v in s["args"].items())
        click.echo(
            f"{s['name']:<20} {state} {kind} every {s['every']:<4} {flag} last {last:<20} "
            f"{args:<10} {outcome}".rstrip()
        )


@main.command("set")
@click.argument("step")
@click.option("--every", default=None, help="Interval, e.g. 30m, 6h, 1d.")
@click.option("--enable/--disable", "enabled", default=None)
@click.option("--arg", "args", multiple=True, help="Step argument as key=value, e.g. since=48h.")
@click.pass_obj
def set_step(
    runner: Runner, step: str, every: str | None, enabled: bool | None, args: tuple[str, ...]
) -> None:
    """Change a step's interval, switch it on or off, or set its arguments."""
    parsed: dict | None = None
    if args:
        parsed = {}
        for item in args:
            if "=" not in item:
                raise click.BadParameter(f"{item!r} is not key=value")
            k, v = item.split("=", 1)
            parsed[k.strip()] = v.strip()
    try:
        s = runner.set(
            step,
            every_seconds=parse_interval(every) if every else None,
            enabled=enabled,
            args=parsed,
        )
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    args_text = " ".join(f"{k}={v}" for k, v in s["args"].items())
    click.echo(
        f"{s['name']}: {'on' if s['enabled'] else 'off'}, every {s['every']}"
        + (f", {args_text}" if args_text else "")
    )


@main.command()
@click.argument("policy", required=False, type=click.Choice(GATE_POLICIES))
@click.pass_obj
def gate(runner: Runner, policy: str | None) -> None:
    """Show or set the opsec gate: fail (hold the network back on a failing check),
    warn (hold it back on a warning too), off (no check)."""
    if policy:
        runner.set_gate(policy)
    click.echo(f"opsec gate: {runner.gate()}")


@main.command()
@click.option("--dry-run", is_flag=True, help="Only list what is due.")
@click.pass_obj
def due(runner: Runner, dry_run: bool) -> None:
    """Run the steps that are due. This is what the scheduler calls."""
    if dry_run:
        names = runner.due()
        click.echo("due: " + (", ".join(names) if names else "nothing"))
        return
    try:
        result = runner.run(trigger="schedule")
    except RunnerBusy as exc:
        click.echo(str(exc))
        raise SystemExit(BUSY_EXIT) from exc
    _finish(result)


@main.command()
@click.argument("names", nargs=-1)
@click.option("--all", "run_all", is_flag=True, help="Every enabled step, due or not.")
@click.pass_obj
def now(runner: Runner, names: tuple[str, ...], run_all: bool) -> None:
    """Run the named steps now, or every enabled step with --all."""
    if not names and not run_all:
        raise click.ClickException("name one or more steps, or pass --all")
    try:
        result = runner.run(list(names) or None, force=run_all, trigger="manual")
    except RunnerBusy as exc:
        click.echo(str(exc))
        raise SystemExit(BUSY_EXIT) from exc
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc
    _finish(result)


@main.command()
@click.option("--limit", default=10, show_default=True)
@click.pass_obj
def history(runner: Runner, limit: int) -> None:
    """Recent runs with what each step did."""
    rows = runner.runs(limit)
    if not rows:
        click.echo("no runs yet")
        return
    for r in rows:
        finished = r["finished_at"] or "unfinished"
        click.echo(
            f"run {r['id']} ({r['trigger']}) {r['started_at']} to {finished}: "
            f"{r['ok']} ok, {r['failed']} failed, {r['skipped']} skipped"
            + (f"; opsec {r['opsec']}" if r["opsec"] else "")
        )
        for s in runner.step_runs(r["id"]):
            click.echo(f"  [{s['status']}] {s['step']}: {s['result'] or s['error'] or ''}")


@main.command("launchd")
@click.option("--every", default="30m", show_default=True, help="How often launchd starts a run.")
@click.option(
    "--write",
    "write_to",
    default=None,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write the plist to this file instead of printing it.",
)
@click.pass_obj
def launchd_cmd(runner: Runner, every: str, write_to: Path | None) -> None:
    """Print (or write to a file) a LaunchAgent plist that runs `ttw-run due`.

    Nothing is installed: the output ends with the commands to load it yourself.
    """
    try:
        seconds = parse_interval(every)
        root = paths.repo_root() or Path.cwd()
        text = launchd.plist(seconds, root, runner.data_dir)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if write_to is not None:
        write_to.parent.mkdir(parents=True, exist_ok=True)
        write_to.write_text(text, encoding="utf-8")
        click.echo(f"wrote {write_to}")
    else:
        click.echo(text.rstrip())
    click.echo("")
    click.echo(launchd.instructions(write_to, seconds, root, data_dir=runner.data_dir))


if __name__ == "__main__":
    main()
