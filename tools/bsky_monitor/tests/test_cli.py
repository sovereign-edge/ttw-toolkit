from click.testing import CliRunner
from ttw_bsky import cli

from .conftest import BOB_REPLY, TERM_WAR


def test_cli_smoke(watched, monkeypatch):
    monkeypatch.setattr(cli, "BskyMonitor", lambda: watched)
    run = CliRunner()
    r = run.invoke(cli.main, ["watchlist", "add-term", TERM_WAR, "--set", "ship-story"])
    assert r.exit_code == 0 and r.output == f"term #1 in set ship-story: {TERM_WAR}\n"
    r = run.invoke(cli.main, ["watchlist", "add-account", "bellingcat.com", "--set", "ship-story"])
    assert r.exit_code == 0 and "did=did:plc:sb54dpdfefflykmf5bcfvr7t" in r.output
    r = run.invoke(cli.main, ["watchlist", "show"])
    assert r.exit_code == 0 and "set ship-story" in r.output
    assert "term    #1   " + TERM_WAR in r.output and "account #2   chinamediaproject" in r.output
    r = run.invoke(cli.main, ["pull", "--set", "ship-story", "--since", "7d"])
    assert r.exit_code == 0, r.output
    assert r.output == "new=5 updated=0 matches=4 accounts=2 requests=5 errors=0\n"
    r = run.invoke(cli.main, ["pull", "--since", "7x"])
    assert r.exit_code != 0 and "bad interval" in r.output
    r = run.invoke(cli.main, ["snapshot", "--days", "7"])
    assert r.exit_code == 0 and r.output.startswith("engagement rows written: 0")
    r = run.invoke(cli.main, ["thread", BOB_REPLY])
    assert r.exit_code == 0 and "posts stored: 3" in r.output
    r = run.invoke(cli.main, ["thread", "https://example.com/x"])
    assert r.exit_code != 0 and "not a Bluesky post reference" in r.output
    r = run.invoke(cli.main, ["digest", "--set", "ship-story", "--since", "7d"])
    assert r.exit_code == 0 and "wrote " in r.output and "digest-ship-story.md" in r.output
    r = run.invoke(cli.main, ["watchlist", "remove-term", "1"])
    assert r.exit_code == 0
    r = run.invoke(cli.main, ["watchlist", "remove-account", "1"])
    assert r.exit_code == 0
    r = run.invoke(cli.main, ["watchlist", "show"])
    assert TERM_WAR not in r.output and "bellingcat.com" not in r.output
