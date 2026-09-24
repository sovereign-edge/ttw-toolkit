"""ttw-bsky command line: a thin wrapper over ttw_bsky.core.BskyMonitor."""

from __future__ import annotations

import click

from ttw_bsky import __version__
from ttw_bsky.core import BskyMonitor
from ttw_core.timeutil import parse_interval


def _since(text: str) -> int:
    try:
        return parse_interval(text)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc


@click.group()
@click.version_option(__version__, prog_name="ttw-bsky")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Watch Bluesky for keyword sets and accounts; store posts with engagement over time."""
    ctx.obj = BskyMonitor()


@main.group()
def watchlist() -> None:
    """Manage keyword sets and watched accounts."""


@watchlist.command("add-term")
@click.argument("query")
@click.option("--set", "set_name", required=True, help="Name of the keyword set.")
@click.pass_obj
def add_term(mon: BskyMonitor, query: str, set_name: str) -> None:
    """Add a search query (Bluesky search syntax) to a named set."""
    row = mon.add_term(query, set_name)
    click.echo(f"term #{row['id']} in set {row['set_name']}: {row['query']}")


@watchlist.command("add-account")
@click.argument("handle")
@click.option("--set", "set_name", required=True, help="Name of the set.")
@click.pass_obj
def add_account(mon: BskyMonitor, handle: str, set_name: str) -> None:
    """Add an account (handle or DID) to a named set."""
    row = mon.add_account(handle, set_name)
    did = row["did"] or "unresolved (will retry on pull)"
    click.echo(f"account #{row['id']} in set {row['set_name']}: {row['handle']} did={did}")


@watchlist.command("remove-term")
@click.argument("term_id", type=int)
@click.pass_obj
def remove_term(mon: BskyMonitor, term_id: int) -> None:
    """Remove a term by id (its matches go too; posts stay)."""
    mon.remove_term(term_id)
    click.echo(f"removed term #{term_id}")


@watchlist.command("remove-account")
@click.argument("account_id", type=int)
@click.pass_obj
def remove_account(mon: BskyMonitor, account_id: int) -> None:
    """Remove an account by id (posts stay)."""
    mon.remove_account(account_id)
    click.echo(f"removed account #{account_id}")


@watchlist.command("show")
@click.pass_obj
def show(mon: BskyMonitor) -> None:
    """List every set with its terms and accounts."""
    wl = mon.watchlist()
    if not wl:
        click.echo("watchlist is empty")
        return
    for name, parts in wl.items():
        click.echo(f"set {name}")
        for t in parts["terms"]:
            click.echo(f"  term    #{t['id']:<3} {t['query']}")
        for a in parts["accounts"]:
            click.echo(f"  account #{a['id']:<3} {a['handle']}  did={a['did'] or '-'}")


@main.command()
@click.option("--set", "set_name", default=None, help="Only this set (default: all sets).")
@click.option("--since", default="24h", show_default=True, help="Window, e.g. 6h, 24h, 7d.")
@click.pass_obj
def pull(mon: BskyMonitor, set_name: str | None, since: str) -> None:
    """Fetch posts matching the terms and the watched accounts' feeds; store them."""
    s = mon.pull(set_name, since_seconds=_since(since))
    click.echo(
        f"new={s.new_posts} updated={s.updated_posts} matches={s.matches} "
        f"accounts={s.accounts_pulled} requests={s.requests} errors={len(s.errors)}"
    )
    for e in s.errors:
        click.echo(f"  error: {e}")


@main.command()
@click.option(
    "--days", default=7, show_default=True, help="Re-read posts created in the last N days."
)
@click.pass_obj
def snapshot(mon: BskyMonitor, days: int) -> None:
    """Re-read engagement counts for stored posts and append a snapshot row per post."""
    n = mon.snapshot(days=days)
    click.echo(f"engagement rows written: {n}")
    for e in mon.last_errors:
        click.echo(f"  error: {e}")


@main.command()
@click.argument("ref")
@click.pass_obj
def thread(mon: BskyMonitor, ref: str) -> None:
    """Capture a full thread around a post (at:// URI or bsky.app URL)."""
    try:
        t = mon.thread(ref)
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"root {t.root_uri}\nposts stored: {t.posts_stored} (requests {t.requests})")


@main.command()
@click.option("--set", "set_name", default=None, help="Only this set (default: all sets).")
@click.option("--since", default="24h", show_default=True, help="Window, e.g. 6h, 24h, 7d.")
@click.pass_obj
def digest(mon: BskyMonitor, set_name: str | None, since: str) -> None:
    """Write the Markdown digest under data/reports/bsky-monitor/."""
    path = mon.write_digest(set_name, since_seconds=_since(since))
    click.echo(f"wrote {path}")


if __name__ == "__main__":
    main()
