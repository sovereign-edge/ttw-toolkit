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
    assert (row["signals"], row["problems"]) == (5, 8)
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
    assert counts == {"signals": 5, "collection problems": 8, "areas in use": 8, "captures stored": 2}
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
    assert lines[0] == "5 signals, 8 collection problems"
    assert lines[1] == "  signal: Page edits: 1 tracked page changed text: Example story"
    assert lines[-1].startswith("  problem: Collection health: captures were stored")


def test_cli(brief, data_dir):
    runner = CliRunner()
    shown = runner.invoke(main, ["show", "--since", "24h"], obj=brief)
    assert shown.exit_code == 0 and "## Needs attention" in shown.output
    assert not (data_dir / "reports").exists()
    assert runner.invoke(main, ["history"], obj=brief).output == "No brief written yet.\n"
    written = runner.invoke(main, ["write"], obj=brief)
    assert written.exit_code == 0
    assert written.output.splitlines()[0].endswith("reports/brief/2026-11-05_brief-1200.md")
    assert "5 signals, 8 collection problems" in written.output
    history = runner.invoke(main, ["history"], obj=brief).output
    assert history.startswith("2026-11-05T12:00:00Z  2026-11-04T12:00:00Z to 2026-11-05T12:00:00Z  5 signals, 8 problems")
    bad = runner.invoke(main, ["show", "--since", "yesterday"], obj=brief)
    assert bad.exit_code == 2 and "or 'last'" in bad.output


def test_a_second_brief_in_the_same_minute_keeps_the_first(brief, seeded, data_dir):
    first = brief.write("24h")
    kept = first.path.read_text(encoding="utf-8")
    again = Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(seconds=20)).write("last")
    assert again.path.name == "2026-11-05_brief-1200-2.md" and again.data.signals == []
    assert first.path.read_text(encoding="utf-8") == kept
    third = Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(seconds=40)).write("last")
    assert third.path.name == "2026-11-05_brief-1200-3.md"
