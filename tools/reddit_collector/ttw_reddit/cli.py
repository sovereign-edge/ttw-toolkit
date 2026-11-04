"""ttw-reddit command line: a thin wrapper over RedditCollector."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

import click

from ttw_core.timeutil import format_interval, parse_interval
from ttw_reddit import __version__
from ttw_reddit.client import DEFAULT_REQUEST_CAP, CredentialsMissing, FixtureClient
from ttw_reddit.core import RedditCollector


def _split_subs(text: str | None) -> list[str] | None:
    if not text:
        return None
    return [s.strip() for s in text.split(",") if s.strip()]


def _echo_post(r: sqlite3.Row) -> None:
    score = "-" if r["score"] is None else r["score"]
    n = "-" if r["num_comments"] is None else r["num_comments"]
    click.echo(f"{r['id']:<8} score={score:<6} comments={n:<5} r/{r['subreddit']:<20} {r['title']}")


def _echo_cap(rc: RedditCollector) -> None:
    if rc.cap_hit is not None:
        click.echo(f"stopped cleanly: {rc.cap_hit}. Run again later to continue.", err=True)


def _guarded(fn: Callable[[], None]) -> None:
    """Run a command; a missing-credentials error becomes a one-line message, exit 1."""
    try:
        fn()
    except CredentialsMissing as exc:
        raise click.ClickException(str(exc)) from exc
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@click.group()
@click.version_option(__version__, prog_name="ttw-reddit")
@click.option(
    "--fixtures",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    envvar="TTW_REDDIT_FIXTURES",
    help="Serve submissions from a directory of JSON fixtures instead of the Reddit API.",
)
@click.option(
    "--request-cap",
    type=int,
    default=DEFAULT_REQUEST_CAP,
    show_default=True,
    help="Hard cap on API requests for this invocation; the run stops cleanly when reached.",
)
@click.pass_context
def main(ctx: click.Context, fixtures: Path | None, request_cap: int) -> None:
    """Collect Reddit threads and searches with score snapshots and anonymised reports."""
    client = FixtureClient(fixtures) if fixtures else None
    now = client.now if client is not None else None  # fixture mode runs on its own clock
    rc = RedditCollector(client=client, request_cap=request_cap, now=now)
    if client is not None:
        # fixture snapshots advance per fetch; carry the count across invocations
        client.prime(rc.thread_capture_counts())
    ctx.obj = rc


@main.command()
@click.argument("query")
@click.option("--subs", default=None, help="Comma-separated subreddits, e.g. r/OSINT,r/worldnews.")
@click.option("--since", default="7d", show_default=True, help="Window, e.g. 24h, 7d, 4w.")
@click.option("--limit", default=100, show_default=True, type=int)
@click.pass_obj
def search(rc: RedditCollector, query: str, subs: str | None, since: str, limit: int) -> None:
    """Search Reddit, store each result with a score snapshot, list them by score."""

    def go() -> None:
        rows = rc.search(query, _split_subs(subs), parse_interval(since), limit)
        for r in rows:
            _echo_post(r)
        click.echo(f"{len(rows)} result(s) stored", err=True)
        _echo_cap(rc)

    _guarded(go)


@main.command()
@click.argument("ref")
@click.option("--depth", default="all", show_default=True, help="'all' or a maximum depth.")
@click.pass_obj
def thread(rc: RedditCollector, ref: str, depth: str) -> None:
    """Fetch a submission and its full comment tree; store one snapshot."""

    def go() -> None:
        d: str | int = "all" if depth == "all" else int(depth)
        row = rc.thread(ref, d)
        _echo_post(row)
        click.echo(f"{len(rc.comments(row['id']))} comment(s) stored", err=True)
        _echo_cap(rc)

    _guarded(go)


@main.command()
@click.argument("ref")
@click.option("--every", default="12h", show_default=True, help="Re-snapshot interval for 'run'.")
@click.pass_obj
def track(rc: RedditCollector, ref: str, every: str) -> None:
    """Track a thread so 'run' re-snapshots its scores and new comments."""

    def go() -> None:
        parse_interval(every)
        t = rc.track(ref, every)
        click.echo(
            f"tracking {t['post_id']} every {format_interval(t['interval_seconds'])}: "
            f"r/{t['subreddit']} {t['title']}"
        )
        _echo_cap(rc)

    _guarded(go)


@main.command()
@click.argument("ref")
@click.pass_obj
def untrack(rc: RedditCollector, ref: str) -> None:
    """Stop tracking a thread. Stored data is kept."""
    _guarded(lambda: rc.untrack(ref))
    click.echo(f"untracked {rc.resolve(ref)}")


@main.command()
@click.pass_obj
def run(rc: RedditCollector) -> None:
    """Snapshot every tracked thread whose interval has elapsed. Safe for cron or launchd."""

    def go() -> None:
        if not rc.due():
            return
        done = rc.run()
        for pid in done:
            _echo_post(rc.post(pid))
        _echo_cap(rc)

    _guarded(go)


@main.command("list")
@click.pass_obj
def list_cmd(rc: RedditCollector) -> None:
    """List tracked threads with their latest scores."""
    rows = rc.tracked()
    if not rows:
        click.echo("nothing tracked")
        return
    for t in rows:
        click.echo(
            f"{t['post_id']:<8} every={format_interval(t['interval_seconds']):<4} "
            f"score={t['score']:<6} comments={t['num_comments']:<5} "
            f"last={t['last_run_at'] or '-'} r/{t['subreddit']} {t['title']}"
        )


@main.command()
@click.argument("ref")
@click.option("--anonymise", is_flag=True, help="Replace usernames with user_1, user_2, ...")
@click.pass_obj
def report(rc: RedditCollector, ref: str, anonymise: bool) -> None:
    """Write a Markdown report: post, score history, top comments, claims to check."""

    def go() -> None:
        click.echo(f"wrote {rc.write_report(ref, anonymise=anonymise)}")

    _guarded(go)


@main.command()
@click.option("--since", default="24h", show_default=True, help="Window, e.g. 24h, 3d.")
@click.option(
    "--no-anonymise", is_flag=True, help="Keep real usernames (the digest anonymises by default)."
)
@click.pass_obj
def digest(rc: RedditCollector, since: str, no_anonymise: bool) -> None:
    """Write a Markdown digest across all tracked threads."""

    def go() -> None:
        path = rc.write_digest(parse_interval(since), anonymise=not no_anonymise)
        click.echo(f"wrote {path}")

    _guarded(go)


if __name__ == "__main__":
    main()
