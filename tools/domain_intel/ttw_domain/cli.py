"""ttw-domain command line: a thin wrapper over ttw_domain.core.DomainIntel."""

from __future__ import annotations

import click

from ttw_core import envfile
from ttw_core.timeutil import parse_interval
from ttw_domain import __version__, opsec
from ttw_domain.core import AddSummary, DomainIntel, profile_markdown


def _since(text: str) -> int:
    try:
        return parse_interval(text)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc


def _echo_add(s: AddSummary) -> None:
    click.echo(
        f"added={len(s.added)} already={len(s.already)} skipped={len(s.skipped)}"
        + (": " + ", ".join(s.added) if s.added else "")
    )
    for x in s.skipped:
        click.echo(f"  skipped (not a domain): {x}")


@click.group()
@click.version_option(__version__, prog_name="ttw-domain")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Domain intelligence for the outlets in a case, and an operator opsec check."""
    if ctx.obj is None:
        # TTW_OPSEC_EXPECT and TTW_OPSEC_FORBID may live in the repo's .env
        envfile.load_repo_env()
        ctx.obj = DomainIntel()


@main.command()
@click.argument("domains", nargs=-1, required=True)
@click.option("--label", default=None, help="Group label, for example a case slug.")
@click.pass_obj
def add(intel: DomainIntel, domains: tuple[str, ...], label: str | None) -> None:
    """Put domains (bare names or URLs) under watch. Nothing is looked up yet."""
    for text in domains:
        try:
            row = intel.add(text, label)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"{row['domain']}  label={row['label'] or '-'}")


@main.command("add-trace")
@click.argument("slug")
@click.pass_obj
def add_trace(intel: DomainIntel, slug: str) -> None:
    """Add every domain of a propagation case (origin and pickups), labelled trace:<slug>."""
    try:
        _echo_add(intel.add_from_trace(slug))
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc


@main.command("add-cite")
@click.argument("slug")
@click.pass_obj
def add_cite(intel: DomainIntel, slug: str) -> None:
    """Add every domain of a citation case (origins and candidates), labelled cite:<slug>."""
    try:
        _echo_add(intel.add_from_cite(slug))
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc


@main.command("add-story")
@click.argument("slug")
@click.pass_obj
def add_story(intel: DomainIntel, slug: str) -> None:
    """Add every domain among a story's links, labelled story:<slug>."""
    try:
        _echo_add(intel.add_from_story(slug))
    except LookupError as exc:
        raise click.ClickException(str(exc)) from exc


@main.command()
@click.argument("domain")
@click.pass_obj
def remove(intel: DomainIntel, domain: str) -> None:
    """Take a domain off the watchlist (its lookups and changes stay)."""
    try:
        ok = intel.remove(domain)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("removed" if ok else "not under watch")


@main.command("list")
@click.option("--label", default=None)
@click.pass_obj
def list_domains(intel: DomainIntel, label: str | None) -> None:
    """Domains under watch with their registrar, addresses and change counts."""
    import json

    rows = intel.domains(label)
    if not rows:
        click.echo("no domains under watch")
        return
    for r in rows:
        rdap = json.loads(r["rdap_json"]) if r["rdap_json"] else {}
        a = json.loads(r["a_json"]) if r["a_json"] else {}
        last = r["last_run_at"] or "never"
        click.echo(
            f"{r['domain']:<28} label={r['label'] or '-':<18} last={last:<20} "
            f"changes={r['changes']:<3} registrar={rdap.get('registrar') or '?'}  "
            f"A={', '.join(a.get('records') or []) or '?'}"
        )


@main.command()
@click.argument("domains", nargs=-1)
@click.option("--label", default=None, help="Only domains with this label.")
@click.option("--no-ct", is_flag=True, help="Skip certificate transparency (crt.sh is slow).")
@click.pass_obj
def run(intel: DomainIntel, domains: tuple[str, ...], label: str | None, no_ct: bool) -> None:
    """Look up RDAP, DNS, address networks and certificates; record what changed."""
    try:
        s = intel.run(list(domains) or None, label=label, ct=not no_ct)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"domains={s.domains} lookups={s.lookups} changes={s.changes} errors={len(s.errors)}"
    )
    for e in s.errors:
        click.echo(f"  error: {e}")


@main.command()
@click.argument("domain")
@click.pass_obj
def show(intel: DomainIntel, domain: str) -> None:
    """Everything known about one domain from its latest lookups, as Markdown."""
    try:
        p = intel.profile(domain)
    except (LookupError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("\n".join(profile_markdown(p)).rstrip())


@main.command()
@click.option("--since", default=None, help="Window, e.g. 7d (default: everything).")
@click.option("--label", default=None)
@click.pass_obj
def changes(intel: DomainIntel, since: str | None, label: str | None) -> None:
    """Fields that changed between runs, newest first."""
    rows = intel.changes(since_seconds=_since(since) if since else None, label=label)
    if not rows:
        click.echo("no changes recorded")
        return
    for c in rows:
        click.echo(
            f"{c['noticed_at']}  {c['domain']:<24} {c['source']} {c['target']} {c['field']}: "
            f"{c['old_value'] or '(none)'} -> {c['new_value'] or '(none)'}"
        )


@main.command()
@click.argument("domains", nargs=-1)
@click.option("--label", default=None)
@click.pass_obj
def shared(intel: DomainIntel, domains: tuple[str, ...], label: str | None) -> None:
    """Infrastructure two or more domains have in common (prompts, not findings)."""
    rows = intel.shared(label=label, domains=list(domains) or None)
    if not rows:
        click.echo("nothing in common (or fewer than two domains with lookups)")
        return
    for x in rows:
        click.echo(f"{x['kind']:<11} {x['value']:<40} {', '.join(x['domains'])}")


@main.command()
@click.argument("domains", nargs=-1)
@click.option("--label", default=None)
@click.pass_obj
def report(intel: DomainIntel, domains: tuple[str, ...], label: str | None) -> None:
    """Write the Markdown report under data/reports/domain-intel/."""
    path = intel.write_report(label=label, domains=list(domains) or None)
    click.echo(f"wrote {path}")


@main.group(name="opsec")
def opsec_group() -> None:
    """Operator opsec: what the network sees of this machine."""


@opsec_group.command("check")
@click.option(
    "--expect", default=None, help="Comma-separated substrings expected in the exit network."
)
@click.option("--forbid", default=None, help="Comma-separated substrings that must not appear.")
@click.pass_obj
def opsec_check(intel: DomainIntel, expect: str | None, forbid: str | None) -> None:
    """Read the egress address, its network and the local resolvers; compare with expectations."""
    result = intel.opsec_check(
        expect=[x.strip() for x in expect.split(",") if x.strip()] if expect else None,
        forbid=[x.strip() for x in forbid.split(",") if x.strip()] if forbid else None,
    )
    click.echo(opsec.render_result(result))
    if result["verdict"] == opsec.FAIL:
        raise SystemExit(2)


@opsec_group.command("checklist")
def opsec_checklist() -> None:
    """Print the operator checklist."""
    click.echo(opsec.checklist().rstrip())


if __name__ == "__main__":
    main()
