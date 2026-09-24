from __future__ import annotations

from click.testing import CliRunner
from ttw_story.cli import search_main, story_main

from .conftest import CNN, GIZMODO


def run(cmd, *args):
    return CliRunner().invoke(cmd, list(args))


def test_search_cli_index_query_and_errors(data_dir):
    r = run(search_main, "index")
    assert r.exit_code == 0, r.output
    assert "| total | 17 | 0 | 0 | 17 |" in r.output and "Indexed in" in r.output
    r = run(search_main, "index", "--full")
    assert r.exit_code == 0 and "| total | 17 | 0 | 0 | 17 |" in r.output
    r = run(search_main, "index")
    assert "| total | 0 | 0 | 17 | 17 |" in r.output

    r = run(search_main, "通报机制")
    assert r.exit_code == 0, r.output
    assert "| watch_item |" in r.output and "**通报机制**" in r.output and "/watch" in r.output
    r = run(search_main, "almost started a war", "--kind", "bsky_post", "--limit", "2")
    assert r.exit_code == 0 and r.output.count("| bsky_post |") == 2
    r = run(search_main, "query", "almost", "started", "--tool", "archiver")
    assert r.exit_code == 0 and "| capture |" in r.output and "bsky_post" not in r.output
    r = run(search_main, "ab")
    assert r.exit_code == 2 and "at least 3 characters" in r.output
    r = run(search_main, "nothing here matches")
    assert r.exit_code == 0 and "No hits." in r.output
    r = run(search_main, "almost started", "--since", "soon")
    assert r.exit_code == 2 and "bad interval" in r.output
    r = run(search_main, "almost started", "--since", "1d")
    assert r.exit_code == 0  # the window is measured from the real clock; only the shape is stable
    r = run(search_main, "almost started", "--since", "1000w")
    assert r.exit_code == 0 and "| capture |" in r.output


def test_story_cli_flow(data_dir):
    run(search_main, "index")
    r = run(story_main, "new", "ai-ship", "--title", "AI ship", "--notes", "n")
    assert r.exit_code == 0 and r.output.startswith("Story #1 ai-ship: AI ship")
    r = run(story_main, "new", "ai-ship", "--title", "AI ship")
    assert r.exit_code == 2 and "already exists" in r.output
    r = run(story_main, "link", "ai-ship", "tracked_url", "1")
    assert r.exit_code == 0 and r.output.startswith("Linked tracked_url 1: cnn-ai-ship")
    r = run(story_main, "link", "ai-ship", "tracked_url", "1")
    assert "Already linked" in r.output
    r = run(story_main, "link", "ai-ship", "watch_item", "999")
    assert r.exit_code == 2 and "No watch_item" in r.output
    r = run(story_main, "link", "ai-ship", "trace_case", "ai-ship", "--note", "case")
    assert r.exit_code == 0
    r = run(story_main, "auto", "ai-ship")
    assert r.exit_code == 2 and "at least one" in r.output
    r = run(
        story_main,
        "auto",
        "ai-ship",
        "--url",
        CNN,
        "--url",
        GIZMODO,
        "--term",
        "almost started a war",
        "--term",
        "通报机制",
    )
    assert r.exit_code == 0, r.output
    assert "linked bsky_post at://did:plc:aaaa" in r.output and "linked watch_item 2" in r.output
    assert "linked, 1 already linked" in r.output and "6 queries" in r.output
    r = run(story_main, "show", "ai-ship")
    assert r.exit_code == 0 and r.output.startswith("# AI ship") and "| bsky_post |" in r.output
    assert "| tracked_url | 1 | cnn-ai-ship | manual |" in r.output
    r = run(
        story_main, "unlink", "ai-ship", "bsky_post", "at://did:plc:dddd/app.bsky.feed.post/3mwd1"
    )
    assert r.output.startswith("Unlinked bsky_post")
    r = run(
        story_main, "unlink", "ai-ship", "bsky_post", "at://did:plc:dddd/app.bsky.feed.post/3mwd1"
    )
    assert "was not linked" in r.output
    r = run(story_main, "timeline", "ai-ship")
    assert r.exit_code == 0 and "## Timeline (UTC)" in r.output and "-timeline.md and" in r.output
    assert (data_dir / "reports/story").glob("*_ai-ship-timeline.csv")
    r = run(story_main, "report", "ai-ship")
    assert r.exit_code == 0 and r.output.startswith("Written to ")
    r = run(story_main, "list")
    assert r.exit_code == 0 and "| ai-ship | AI ship |" in r.output
    r = run(story_main, "show", "missing")
    assert r.exit_code == 2 and "No story" in r.output
    r = run(story_main, "timeline", "missing")
    assert r.exit_code == 2
    r = run(story_main, "report", "missing")
    assert r.exit_code == 2


def test_story_cli_list_empty(data_dir):
    r = run(story_main, "list")
    assert r.exit_code == 0 and r.output.strip() == "No stories."
