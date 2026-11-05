from click.testing import CliRunner
from ttw_domain import cli

from .conftest import DESK, MIRROR, make_intel


def run(intel, *args):
    return CliRunner().invoke(cli.main, list(args), obj=intel, catch_exceptions=False)


def test_cli_round_trip(data_dir, routes):
    intel = make_intel(data_dir, routes, env={"TTW_OPSEC_EXPECT": "Proton"})
    assert run(intel, "list").output.strip() == "no domains under watch"
    r = run(intel, "add", f"https://www.{DESK}/x", MIRROR, "--label", "case")
    assert r.output == f"{DESK}  label=case\n{MIRROR}  label=case\n"
    r = run(intel, "add", "not a domain")
    assert r.exit_code != 0 and "not a valid domain" in r.output
    r = run(intel, "add-trace", "nope")
    assert r.exit_code != 0 and "no propagation cases" in r.output
    r = run(intel, "run", "--label", "case", "--no-ct")
    assert r.output.startswith("domains=2 lookups=17 changes=0 errors=0")
    r = run(intel, "list")
    assert f"{DESK:<28} label=case" in r.output and "registrar=Example Registrar LLC" in r.output
    assert "A=192.0.2.10, 192.0.2.11" in r.output
    r = run(intel, "show", DESK)
    assert r.output.startswith(f"## {DESK}") and "| registrar | Example Registrar LLC |" in r.output
    r = run(intel, "show", "unknown.example")
    assert r.exit_code != 0 and "not under watch" in r.output
    assert run(intel, "changes").output.strip() == "no changes recorded"
    r = run(intel, "changes", "--since", "soon")
    assert r.exit_code != 0 and "bad interval" in r.output
    r = run(intel, "shared", "--label", "case")
    assert r.output.startswith("ip          192.0.2.10") and f"{DESK}, {MIRROR}" in r.output
    assert run(intel, "shared", DESK).output.startswith("nothing in common")
    r = run(intel, "report", "--label", "case")
    assert r.output.startswith("wrote ") and r.output.strip().endswith("2026-11-05_domains-case.md")
    r = run(intel, "opsec", "check")
    assert r.exit_code == 0 and r.output.startswith("# Opsec check 2026-11-05T09:00:00Z: PASS")
    r = run(intel, "opsec", "check", "--expect", "M247")
    assert r.exit_code == 2 and ": FAIL" in r.output
    r = run(intel, "opsec", "checklist")
    assert r.output.startswith("# Operator opsec checklist")
    assert run(intel, "remove", MIRROR).output.strip() == "removed"
    assert run(intel, "remove", MIRROR).output.strip() == "not under watch"
