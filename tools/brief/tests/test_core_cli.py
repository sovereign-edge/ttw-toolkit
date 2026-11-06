"""Windows, rendering, writing and the command line."""

from datetime import timedelta

import pytest
from click.testing import CliRunner
from ttw_brief.cli import main
from ttw_brief.core import Brief

from .conftest import NOW

EM_DASH = chr(0x2014)


def test_windows(brief):
    start, end, label = brief.window("24h")
    assert (end - start, label) == (timedelta(days=1), "1d")
    assert brief.window("7d")[2] == "1w" and brief.window(3600)[2] == "1h"
    start, end, label = brief.window("last")
    assert end - start == timedelta(days=1) and label == "24h (no earlier brief)"
    with pytest.raises(ValueError):
        brief.window("yesterday")


def test_since_last_starts_where_the_previous_brief_ended(brief, seeded, data_dir):
    first = brief.write("last")
    assert first.path == data_dir / "reports" / "brief" / "2026-11-05_brief-1200.md"
    row = brief.last()
    assert (row["window_start"], row["window_end"]) == ("2026-11-04T12:00:00Z", "2026-11-05T12:00:00Z")
    assert (row["signals"], row["problems"], row["since"]) == (5, 7, "last")
    assert row["report_path"] == "reports/brief/2026-11-05_brief-1200.md"

    next_day = Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(hours=25))
    start, end, label = next_day.window("last")
    assert start == NOW and label == "since the last brief"
    second = next_day.write("last")
    # nothing from the first window is reported again
    assert second.data.signals == []
    assert second.path.name == "2026-11-06_brief-1300.md"
    assert [r["id"] for r in next_day.history()] == [second.run_id, first.run_id]

    much_later = Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(days=30))
    start, end, label = much_later.window("last")
    assert end - start == timedelta(days=7) and label.startswith("1w (the last brief is older")


def test_markdown(brief):
    body, params, counts, data = brief.markdown("24h")
    assert params == {
        "window": "1d",
        "window start": "2026-11-04T12:00:00Z",
        "window end": "2026-11-05T12:00:00Z",
    }
    assert counts == {"signals": 5, "collection problems": 7, "areas in use": 8, "captures stored": 2}
    assert body.startswith("## Needs attention\n\n### Signals\n\n- **Page edits**: 1 tracked page changed text")
    assert "### Collection problems\n\n- **Page edits**: 1 capture refused" in body
    assert "| Page edits | captures 2, pages changed 1, refused 1, errors 0 |" in body
    assert "| 2026-11-05T08:00:00Z | [Example story](https://news.example/story-a) | 40 | 12 |" in body
    assert "[examplenewsdesk/8](https://t.me/examplenewsdesk/8)" in body
    assert "| 2026-11-05T08:00:00Z | desk.example | dns A | addresses | 192.0.2.10 | 198.51.100.20 |" in body
    order = [body.index(f"## {t}\n") for t in ("Page edits", "Official sources", "Bluesky", "Telegram", "Reddit", "Domains", "Propagation and citations", "Collection health")]
    assert order == sorted(order)
    assert "Not in use" not in body and EM_DASH not in body
    text = brief.text("24h")
    assert text.startswith("# Brief: 2026-11-04T12:00:00Z to 2026-11-05T12:00:00Z\n")
    assert "- Tool: `brief`" in text and "  - signals: 5" in text


def test_a_quiet_window_says_so(conn, data_dir):
    quiet = Brief(conn=conn, data_dir=data_dir, now=NOW)
    body = quiet.markdown("24h")[0]
    assert "- (none: no tracked page changed, no alert rule hit" in body
    assert "### Collection problems\n\n- (none)" in body
    assert "Not in use (nothing on a watchlist, nothing stored): Page edits, Official sources" in body
    assert "## Page edits" not in body and "## Collection health" in body
    assert quiet.collect("24h").attention_text() == "0 signals, 0 collection problems"
    result = quiet.write("24h")
    assert result.path.read_text(encoding="utf-8").count("## ") >= 3


def test_attention_text(brief):
    lines = brief.collect("24h").attention_text().splitlines()
    assert lines[0] == "5 signals, 7 collection problems"
    assert lines[1] == "  signal: Page edits: 1 tracked page changed text: Example story"
    assert lines[-1] == "  problem: Collection health: 1 web app job failed: archiver run-due (job 7)"


def test_cli(brief, data_dir):
    runner = CliRunner()
    shown = runner.invoke(main, ["show", "--since", "24h"], obj=brief)
    assert shown.exit_code == 0 and "## Needs attention" in shown.output
    assert not (data_dir / "reports").exists()
    assert runner.invoke(main, ["history"], obj=brief).output == "No brief written yet.\n"
    written = runner.invoke(main, ["write"], obj=brief)
    assert written.exit_code == 0
    assert written.output.splitlines()[0].endswith("reports/brief/2026-11-05_brief-1200.md")
    assert "5 signals, 7 collection problems" in written.output
    history = runner.invoke(main, ["history"], obj=brief).output
    assert history.startswith("2026-11-05T12:00:00Z  2026-11-04T12:00:00Z to 2026-11-05T12:00:00Z  5 signals, 7 problems")
    bad = runner.invoke(main, ["show", "--since", "yesterday"], obj=brief)
    assert bad.exit_code == 2 and "or 'last'" in bad.output


def test_a_second_brief_in_the_same_minute_keeps_the_first(brief, seeded, data_dir):
    first = brief.write("last")
    kept = first.path.read_text(encoding="utf-8")
    again = Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(seconds=20)).write("last")
    assert again.path.name == "2026-11-05_brief-1200-2.md" and again.data.signals == []
    assert first.path.read_text(encoding="utf-8") == kept
    third = Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(seconds=40)).write("last")
    assert third.path.name == "2026-11-05_brief-1200-3.md"


def test_a_one_off_brief_does_not_open_a_gap_in_the_chain(seeded, data_dir):
    """A 'last' brief ends on the 1st; three days later someone writes a 24 h brief. The
    next 'last' brief must still start on the 1st, or two days are never briefed."""
    def at(days: float) -> Brief:
        return Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(days=days))

    at(0).write("last")
    one_off = at(3).write("24h")
    assert one_off.data.since == "1d"
    start, end, label = at(3.5).window("last")
    assert start == NOW and label == "since the last brief"
    chained = at(3.5).write("last")
    assert [r["since"] for r in at(4).history()] == ["last", "24h", "last"]
    assert at(4).window("last")[0] == chained.data.end


def test_last_asked_twice_in_one_second_or_with_a_clock_set_back(brief, seeded, data_dir):
    brief.write("last")
    start, end, label = brief.window("last")
    # nothing can have happened since: an empty window, not the whole day again
    assert start == end == NOW and label == "since the last brief (written this second)"
    assert brief.collect("last").signals == []
    earlier = Brief(conn=seeded, data_dir=data_dir, now=NOW - timedelta(minutes=5))
    start, end, label = earlier.window("last")
    assert end - start == timedelta(days=1) and label == "24h (the last brief is dated later than now)"
    with pytest.raises(ValueError, match="at most ten years"):
        brief.window("200000w")


def test_text_from_a_watched_party_stays_text_in_the_report(seeded, data_dir):
    seeded.execute(
        "UPDATE telegram_post_edits SET new_text = ? WHERE ref = 'examplenewsdesk/8'",
        ("![.](https://collector.example/p.png) and [official text](https://phish.example/login) *now*",),
    )
    seeded.execute("UPDATE watch_alerts SET sentence = 'A `quoted` <b>sentence</b> with_underscores'")
    seeded.commit()
    body = Brief(conn=seeded, data_dir=data_dir, now=NOW).markdown("24h")[0]
    assert "!\\[.\\](https://collector.example/p.png)" in body
    assert "\\[official text\\](https://phish.example/login) \\*now\\*" in body
    assert "A \\`quoted\\` \\<b\\>sentence\\</b\\> with\\_underscores" in body
    # the links the brief itself makes are still links
    assert "[examplenewsdesk/8](https://t.me/examplenewsdesk/8)" in body
