"""Offline tests for the search and story MCP tools against a temp data dir."""

from __future__ import annotations

import pytest
from ttw_mcp import tools


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    (d / "reports" / "archiver").mkdir(parents=True)
    (d / "reports" / "archiver" / "2026-09-24_x.md").write_text(
        "# Archive timeline\n\n- Run at: 2026-09-24T07:00:00Z\n\nThe AI report almost started a war.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


def test_search_index_and_query(data_dir):
    assert "No hits" in tools.search("almost started a war")
    out = tools.search_index()
    assert "| report | 1 | 0 | 0 | 1 |" in out and "1 documents in the index." in out
    out = tools.search("almost started a war")
    assert "| report |" in out and "**almost started a war**" in out
    assert "/reports/archiver/2026-09-24_x.md" in out
    assert "No hits" in tools.search("almost started a war", kind="capture")
    assert "at least 3 characters" in tools.search("ab")
    assert "bad interval" in tools.search("almost", since="soon")
    assert "Bad FTS5 query" in tools.search('"unbalanced AND (')


def test_story_tools_flow(data_dir):
    assert tools.story_list() == "No stories."
    assert tools.story_new("ai-ship", "AI ship", notes="n").startswith("Story #1 ai-ship: AI ship")
    assert "already exists" in tools.story_new("ai-ship", "again")
    assert "No story" in tools.story_show("missing")
    assert tools.story_link("ai-ship", "report", "archiver/2026-09-24_x.md").startswith(
        "Linked report archiver/2026-09-24_x.md: Archive timeline"
    )
    assert "Already linked" in tools.story_link("ai-ship", "report", "archiver/2026-09-24_x.md")
    assert "No watch_item" in tools.story_link("ai-ship", "watch_item", "9")
    assert "Unknown kind" in tools.story_link("ai-ship", "unicorn", "9")
    show = tools.story_show("ai-ship")
    assert show.startswith("# AI ship") and "| report | archiver/2026-09-24_x.md |" in show
    assert "| ai-ship | AI ship | 1 |" in tools.story_list()
    assert "Give at least one" in tools.story_auto_link("ai-ship")
    out = tools.story_auto_link("ai-ship", terms="almost started a war\nab")
    assert "0 linked, 0 already linked" in out and "note: term 'ab' skipped" in out
    assert "No story" in tools.story_auto_link("missing", terms="xyz")
    tl = tools.story_timeline("ai-ship")
    assert tl.startswith("## Timeline (UTC)") and "Written to" in tl and "-timeline.csv" in tl
    assert "No story" in tools.story_timeline("missing")
    rep = tools.story_report("ai-ship")
    assert rep.startswith("# Story report: AI ship") and "## Reports linked" in rep
    assert "Archive timeline (`archiver/2026-09-24_x.md`" in rep and "Written to" in rep
    assert (data_dir / "reports" / "story" / "2026-09-24_ai-ship.md").exists() or list(
        (data_dir / "reports" / "story").glob("*_ai-ship.md")
    )
    assert "No story" in tools.story_report("missing")
