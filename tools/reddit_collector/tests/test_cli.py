from click.testing import CliRunner
from ttw_reddit import cli

from .conftest import CD, FIXTURES, QUERY, WN


def invoke(*args):
    return CliRunner().invoke(cli.main, ["--fixtures", str(FIXTURES), *args])


def test_cli_fixture_run_end_to_end(data_dir, monkeypatch):
    r = invoke(
        "search", QUERY, "--subs", "r/CredibleDefense,r/worldnews,r/technology", "--since", "7d"
    )
    assert r.exit_code == 0, r.stdout
    lines = r.stdout.strip().splitlines()
    assert lines[0].startswith(f"{WN:<8} score=3400") and len(lines) == 3
    assert "3 result(s) stored" in r.stderr
    r = invoke("track", CD, "--every", "6h")
    assert r.exit_code == 0 and r.stdout.startswith(f"tracking {CD} every 6h: r/CredibleDefense")
    r = invoke("list")
    assert "every=6h" in r.stdout and CD in r.stdout
    r = invoke("run")
    assert r.exit_code == 0 and r.stdout == ""  # nothing due yet
    r = invoke("thread", f"https://redd.it/{CD}")
    assert r.exit_code == 0 and "28 comment(s) stored" in r.stderr  # second snapshot
    r = invoke("report", CD)
    assert r.exit_code == 0 and r.stdout.startswith("wrote ") and r.stdout.rstrip().endswith(".md")
    r = invoke("report", CD, "--anonymise")
    assert r.exit_code == 0 and r.stdout.rstrip().endswith("-anon.md")
    r = invoke("digest", "--since", "6d")
    assert r.exit_code == 0 and r.stdout.rstrip().endswith("_digest.md")
    r = invoke("digest", "--no-anonymise")
    assert r.stdout.rstrip().endswith("_digest-named.md")
    r = invoke("untrack", CD)
    assert r.exit_code == 0 and r.stdout.strip() == f"untracked {CD}"
    r = invoke("report", "zzzz99")
    assert r.exit_code == 1 and "post not stored" in r.stderr
    r = invoke("thread", "https://www.reddit.com/r/OSINT/")
    assert r.exit_code == 1 and "not a Reddit post id or URL" in r.stderr


def test_cli_request_cap_stops_cleanly(data_dir):
    r = CliRunner().invoke(
        cli.main, ["--fixtures", str(FIXTURES), "--request-cap", "1", "thread", CD]
    )
    assert r.exit_code == 0, r.stdout
    assert "stopped cleanly: request cap reached (1 of 1" in r.stderr
    assert "0 comment(s) stored" in r.stderr


def test_cli_without_credentials_exits_with_one_line(data_dir):
    runner = CliRunner()
    for args in (["search", QUERY], ["thread", CD], ["track", CD]):
        r = runner.invoke(cli.main, args)
        assert r.exit_code == 1, args
        assert r.exception is None or isinstance(r.exception, SystemExit)
        err = r.stderr.strip().splitlines()
        assert len(err) == 1 and err[0].startswith(
            "Error: Reddit credentials missing: set REDDIT_CLIENT_ID"
        )
        assert "https://www.reddit.com/prefs/apps" in err[0]
    # read-only commands still work
    r = runner.invoke(cli.main, ["list"])
    assert r.exit_code == 0 and r.stdout.strip() == "nothing tracked"
    r = runner.invoke(cli.main, ["digest"])
    assert r.exit_code == 0 and "wrote" in r.stdout
    r = runner.invoke(cli.main, ["run"])
    assert r.exit_code == 0 and r.stdout == ""
