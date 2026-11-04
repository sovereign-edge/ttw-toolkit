"""ttw-telegram command line: a thin wrapper over ttw_telegram.core.TelegramCollector."""

from __future__ import annotations

import click

from ttw_core.timeutil import parse_interval
from ttw_telegram import __version__
from ttw_telegram.core import TelegramCollector


def _since(text: str) -> int:
    try:
        return parse_interval(text)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc


@click.group()
@click.version_option(__version__, prog_name="ttw-telegram")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Watch public Telegram channels through t.me/s previews; store posts, views over
    time, edits and removals."""
    if ctx.obj is None:
        ctx.obj = TelegramCollector()


@main.group()
def watchlist() -> None:
    """Manage watched channels and keyword sets."""


@watchlist.command("add-channel")
@click.argument("channel")
@click.option("--set", "set_name", required=True, help="Name of the set.")
@click.pass_obj
def add_channel(col: TelegramCollector, channel: str, set_name: str) -> None:
    """Add a channel (@name, name or t.me URL) to a named set; its preview is read once."""
    try:
        row = col.add_channel(channel, set_name)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    state = row["title"] or "(no title read)"
    if row["last_error"]:
        state += f"; error: {row['last_error']}"
    click.echo(f"channel #{row['id']} in set {row['set_name']}: @{row['username']}  {state}")


@watchlist.command("add-term")
@click.argument("query")
@click.option("--set", "set_name", required=True, help="Name of the set.")
@click.pass_obj
def add_term(col: TelegramCollector, query: str, set_name: str) -> None:
    """Add a keyword query (quoted phrases and words, all must occur) to a named set."""
    row = col.add_term(query, set_name)
    click.echo(f"term #{row['id']} in set {row['set_name']}: {row['query']}")


@watchlist.command("remove-channel")
@click.argument("channel_id", type=int)
@click.pass_obj
def remove_channel(col: TelegramCollector, channel_id: int) -> None:
    """Remove a watched channel by id (its posts stay)."""
    col.remove_channel(channel_id)
    click.echo(f"removed channel #{channel_id}")


@watchlist.command("remove-term")
@click.argument("term_id", type=int)
@click.pass_obj
def remove_term(col: TelegramCollector, term_id: int) -> None:
    """Remove a term by id (its matches go too; posts stay)."""
    col.remove_term(term_id)
    click.echo(f"removed term #{term_id}")


@watchlist.command("show")
@click.pass_obj
def show(col: TelegramCollector) -> None:
    """List every set with its channels and terms."""
    wl = col.watchlist()
    if not wl:
        click.echo("watchlist is empty")
        return
    for name, parts in wl.items():
        click.echo(f"set {name}")
        for c in parts["channels"]:
            bits = [c["title"] or ""]
            if c["last_error"]:
                bits.append(f"error: {c['last_error']}")
            note = "  ".join(b for b in bits if b)
            click.echo(f"  channel #{c['id']:<3} @{c['username']}" + (f"  {note}" if note else ""))
        for t in parts["terms"]:
            click.echo(f"  term    #{t['id']:<3} {t['query']}")


@main.command()
@click.option("--set", "set_name", default=None, help="Only this set (default: all sets).")
@click.option("--since", default="24h", show_default=True, help="Window, e.g. 6h, 24h, 7d.")
@click.pass_obj
def pull(col: TelegramCollector, set_name: str | None, since: str) -> None:
    """Read the watched channels' previews back to the window start; store everything."""
    s = col.pull(set_name, since_seconds=_since(since))
    click.echo(
        f"new={s.new_posts} seen_again={s.seen_again} edited={s.edited_posts} "
        f"missing={s.missing_posts} matches={s.matches} channels={s.channels_pulled} "
        f"requests={s.requests} errors={len(s.errors)}"
    )
    for e in s.errors:
        click.echo(f"  error: {e}")


@main.command()
@click.argument("channel")
@click.argument("query")
@click.option("--pages", default=1, show_default=True, help="Result pages to read (20 posts each).")
@click.pass_obj
def search(col: TelegramCollector, channel: str, query: str, pages: int) -> None:
    """Search inside one channel with the preview's own search (?q=) and store the hits."""
    try:
        s = col.search(channel, query, pages=pages)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"@{s.channel} {s.query!r}: posts={s.posts_seen} new={s.new_posts} "
        f"requests={s.requests} errors={len(s.errors)}"
    )
    for e in s.errors:
        click.echo(f"  error: {e}")


@main.command()
@click.argument("ref")
@click.pass_obj
def post(col: TelegramCollector, ref: str) -> None:
    """Capture one post (channel/123 or a t.me URL) through its embed view."""
    try:
        p = col.post(ref)
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    state = "new" if p.new else ("edited since last seen" if p.edited else "seen before")
    click.echo(f"{p.ref}: {state} (capture {p.capture_id})")


@main.command()
@click.pass_obj
def channels(col: TelegramCollector) -> None:
    """Every channel read so far with its latest subscriber count and stored posts."""
    rows = col.channels()
    if not rows:
        click.echo("no channels read yet")
        return
    for c in rows:
        subs = c["subscribers_raw"] or "?"
        line = f"@{c['username']:<24} posts={c['posts']:<5} subscribers={subs}"
        if c["title"]:
            line += f"  {c['title']}"
        if c["last_error"]:
            line += f"  error: {c['last_error']}"
        click.echo(line)


@main.command()
@click.option("--set", "set_name", default=None, help="Only this set (default: all sets).")
@click.option("--since", default="24h", show_default=True, help="Window, e.g. 6h, 24h, 7d.")
@click.pass_obj
def digest(col: TelegramCollector, set_name: str | None, since: str) -> None:
    """Write the Markdown digest under data/reports/telegram-collector/."""
    path = col.write_digest(set_name, since_seconds=_since(since))
    click.echo(f"wrote {path}")


if __name__ == "__main__":
    main()
