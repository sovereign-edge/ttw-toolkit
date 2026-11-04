from click.testing import CliRunner
from ttw_telegram import cli
from ttw_telegram.core import TelegramCollector

from .conftest import CH, RU, make_collector


def run(col: TelegramCollector, *args: str):
    runner = CliRunner()
    return runner.invoke(cli.main, list(args), obj=col, catch_exceptions=False)


def test_cli_round_trip(data_dir, routes):
    col = make_collector(data_dir, routes)
    r = run(col, "watchlist", "show")
    assert r.output.strip() == "watchlist is empty"
    r = run(col, "watchlist", "add-channel", f"https://t.me/s/{CH}", "--set", "ship-story")
    assert r.exit_code == 0 and r.output.startswith(f"channel #1 in set ship-story: @{CH}  Example News Desk")
    r = run(col, "watchlist", "add-channel", "privatechan", "--set", "ship-story")
    assert "error: no public web preview" in r.output
    r = run(col, "watchlist", "add-channel", "not a handle", "--set", "ship-story")
    assert r.exit_code != 0 and "not a Telegram channel handle" in r.output
    r = run(col, "watchlist", "add-term", '"AI hotline"', "--set", "ship-story")
    assert r.output.strip() == 'term #1 in set ship-story: "AI hotline"'
    r = run(col, "watchlist", "show")
    assert f"channel #1   @{CH}  Example News Desk" in r.output and 'term    #1   "AI hotline"' in r.output
    assert "channel #2   @privatechan  error: no public web preview" in r.output
    r = run(col, "pull", "--set", "ship-story", "--since", "24h")
    assert r.output.startswith("new=2 seen_again=7 edited=0 missing=0 matches=3 channels=1 requests=3 errors=1")
    assert "error: privatechan: no public web preview" in r.output
    r = run(col, "pull", "--since", "soon")
    assert r.exit_code != 0 and "bad interval" in r.output
    r = run(col, "search", CH, "AI hotline")
    assert r.output.startswith(f"@{CH} 'AI hotline': posts=3 new=1 requests=1 errors=0")
    r = run(col, "post", f"{CH}/1016")
    assert r.output.strip() == f"{CH}/1016: seen before (capture 7)"
    r = run(col, "post", f"{CH}/999999")
    assert r.exit_code != 0 and "not shown by the preview" in r.output
    r = run(col, "channels")
    assert f"@{CH}" in r.output and "posts=10" in r.output and "subscribers=12.4K" in r.output
    assert "@privatechan" in r.output and "error: no public web preview" in r.output
    r = run(col, "watchlist", "remove-channel", "2")
    assert r.output.strip() == "removed channel #2"
    r = run(col, "watchlist", "remove-term", "1")
    assert r.output.strip() == "removed term #1"
    r = run(col, "digest", "--set", "ship-story", "--since", "24h")
    assert r.output.startswith("wrote ") and r.output.strip().endswith("2026-11-04_digest-ship-story.md")
    assert RU not in r.output
