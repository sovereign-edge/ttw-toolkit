"""What each section reports for a window, from a database seeded across every tool."""

from datetime import timedelta

from ttw_brief.core import Brief
from ttw_brief.sections import Link, changed_excerpt

from ttw_core import store

from .conftest import NOW, POST_UP


def rows(data, key: str, title: str) -> list[list]:
    block = next(b for b in data.section(key).blocks if b.title.startswith(title))
    return block.rows


def test_signals_are_the_rare_events(brief):
    data = brief.collect("24h")
    assert data.signals == [
        ("Page edits", "1 tracked page changed text: Example story"),
        ("Official sources", "1 official alert hit on `notification mechanism`"),
        ("Telegram", "1 Telegram post edited in @examplenewsdesk"),
        ("Telegram", "1 Telegram post no longer shown in @examplenewsdesk"),
        ("Domains", "1 infrastructure change on 1 domain: desk.example"),
    ]


def test_problems_are_about_collection(brief):
    data = brief.collect("24h")
    assert data.problems == [
        ("Page edits", "1 capture refused: https://news.example/story-b"),
        ("Official sources", "1 official source failing: ministry-example"),
        ("Telegram", "1 Telegram channel unreadable: @privatechan"),
        ("Domains", "2 ct lookups failed across 2 domains (HTTP 502)"),
        (
            "Collection health",
            "the opsec gate held the network steps back in 1 run "
            "(fail: egress 203.0.113.9; exit network expected: is the VPN on?)",
        ),
        ("Collection health", "1 runner step failed: search-index (RuntimeError: boom)"),
        ("Collection health", "1 web app job failed: archiver run-due (job 7)"),
        ("Collection health", "captures were stored in the window but no evidence manifest was written"),
    ]


def test_counts_per_area(brief):
    data = brief.collect("24h")
    assert data.section("archiver").counts == {"captures": 2, "pages changed": 1, "refused": 1, "errors": 0}
    assert data.section("watch").counts == {"new items": 2, "alert hits": 1, "sources failing": 1}
    assert data.section("bsky").counts == {"new posts": 1, "term matches": 1, "posts gaining engagement": 1}
    assert data.section("telegram").counts == {"new posts": 1, "term matches": 1, "edited": 1, "no longer shown": 1}
    assert data.section("reddit").counts == {"threads with new readings": 1, "new comments": 2}
    assert data.section("domains").counts == {"lookups": 3, "changes": 1, "failed lookups": 2}
    assert data.section("tracers").counts == {"new candidates": 3, "new citation edges": 1}
    assert data.section("collection").counts == {
        "captures": 2, "runs": 1, "failed steps": 1, "gate holds": 1, "failed app jobs": 1,
    }
    assert [s.key for s in data.shown] == [
        "archiver", "watch", "bsky", "telegram", "reddit", "domains", "tracers", "collection",
    ]


def test_an_edit_is_listed_once_against_its_nearest_predecessor(brief):
    data = brief.collect("24h")
    changes = rows(data, "archiver", "Text changes")
    assert len(changes) == 1
    when, page, added, removed = changes[0]
    assert (when, added, removed) == ("2026-11-05T08:00:00Z", 40, 12)
    assert page == Link("Example story", "https://news.example/story-a", "/archiver/1/diff?from_id=2&to_id=3")
    refusal = rows(data, "archiver", "Refusals")[0]
    assert refusal[2:] == ["refusal", 403, "refused: robots.txt disallows"]


def test_movers_compare_with_the_reading_that_opens_the_window(brief):
    data = brief.collect("24h")
    bsky = rows(data, "bsky", "Movers")
    assert bsky == [[
        Link("@desk.example", "https://bsky.app/profile/desk.example/post/3up"),
        "The boarding story is moving", "+26", 4, 30, "2026-11-05T08:00:00Z",
    ]]
    tg = rows(data, "telegram", "Movers")
    # post 10 has both readings inside the window; post 8 is compared with the one before it
    assert [(r[0].text, r[2], r[3], r[4], r[5]) for r in tg] == [
        ("examplenewsdesk/10", "+800", 100, 900, "2026-11-05T08:00:00Z"),
        ("examplenewsdesk/8", "+200", 5000, 5200, "2026-11-04T11:00:00Z"),
    ]
    assert tg[0][0].url == "https://t.me/examplenewsdesk/10"
    thread = rows(data, "reddit", "Tracked threads")[0]
    assert thread[0].url == "https://www.reddit.com/r/examplenews/comments/abc/thread/"
    assert thread[1:] == ["r/examplenews", "10 to 50 (+40)", "3 to 9 (+6)", 2]


def test_detail_tables(brief):
    data = brief.collect("24h")
    assert rows(data, "watch", "Alert hits")[0][1:3] == ["notification mechanism", "agency-example"]
    assert rows(data, "watch", "New items")[0] == ["agency-example", 2]
    assert rows(data, "watch", "Sources failing") == [["ministry-example", "2026-11-05T08:00:00Z", 503, "HTTP 503"]]
    edit = rows(data, "telegram", "Edited posts")[0]
    assert edit[2:] == ["The vessel was boarded", "The vessel was never boarded"]
    gone = rows(data, "telegram", "Posts no longer shown")[0]
    assert gone[1].text == "examplenewsdesk/9" and gone[3] == "Unconfirmed claim about the crew"
    change = rows(data, "domains", "Changes")[0]
    assert change[1] == Link("desk.example", None, "/domains/desk.example")
    assert change[2:] == ["dns A", "addresses", "192.0.2.10", "198.51.100.20"]
    cases = rows(data, "tracers", "Cases")
    assert [[c[0].text, *c[1:]] for c in cases] == [
        ["ship-story", "propagation", 2, 1, ""],
        ["ship-citations", "citation", 1, 1, 1],
    ]
    health = data.section("collection")
    assert rows(data, "collection", "Skipped steps") == [["telegram-pull", "held back by the opsec gate (fail)", 1]]
    assert rows(data, "collection", "Latest opsec check")[0][1:] == ["fail", "203.0.113.9", "Home ISP Example", "ZZ"]
    assert [b.title for b in health.blocks][0] == "Captures stored by tool"


def test_a_short_window_leaves_the_morning_out(brief):
    data = brief.collect("1h")
    assert data.signals == []
    # the sources, channels and jobs that are still broken stay visible; events do not
    assert [t for t, _ in data.problems] == ["Telegram"]
    assert data.section("archiver").counts["pages changed"] == 0
    assert data.section("collection").counts == {
        "captures": 0, "runs": 0, "failed steps": 0, "gate holds": 0, "failed app jobs": 0,
    }


def test_a_silent_schedule_is_a_problem(seeded, data_dir):
    later = Brief(conn=seeded, data_dir=data_dir, now=NOW + timedelta(days=3))
    problems = [text for _, text in later.collect("24h").problems]
    silent = "no run has started since 2026-11-05T08:00:00Z (is the schedule still loaded?)"
    assert silent in problems
    # a day of silence, not the width of the window, is what raises it
    assert silent in [text for _, text in later.collect("1h").problems]
    # runs that were only ever started by hand do not raise it
    seeded.execute("UPDATE runner_runs SET trigger = 'manual'")
    assert not any("no run has started" in text for _, text in later.collect("24h").problems)


def test_tools_with_nothing_configured_are_listed_not_detailed(conn, data_dir):
    data = Brief(conn=conn, data_dir=data_dir, now=NOW).collect("24h")
    assert [s.key for s in data.shown] == ["collection"]
    assert [s.title for s in data.quiet] == [
        "Page edits", "Official sources", "Bluesky", "Telegram", "Reddit", "Domains",
        "Propagation and citations",
    ]
    assert data.signals == [] and data.problems == []


def test_a_database_with_only_the_core_tables(data_dir):
    conn = store.connect(data_dir / "ttw.db")
    data = Brief(conn=conn, data_dir=data_dir, now=NOW).collect("24h")
    assert [s.key for s in data.sections] == ["collection"]
    assert data.section("collection").counts == {"captures": 0}


def test_a_reader_that_breaks_becomes_a_problem_line(seeded, data_dir):
    seeded.execute("ALTER TABLE text_diffs RENAME COLUMN added_chars TO added")
    data = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h")
    broken = data.section("archiver")
    assert broken.problems[0].startswith("Page edits could not be read (OperationalError")
    assert data.section("telegram").signals  # the other areas still report


def test_long_lists_are_capped(seeded, data_dir):
    seeded.executemany(
        "INSERT INTO domain_changes(domain, source, target, field, old_value, new_value, noticed_at) "
        "VALUES (?, 'dns', 'A', 'addresses', 'a', 'b', '2026-11-05T10:00:00Z')",
        [(f"d{i}.example",) for i in range(40)],
    )
    data = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h")
    block = data.section("domains").blocks[0]
    assert len(block.rows) == 25 and block.more == 16
    assert data.section("domains").signals == [
        "41 infrastructure changes on 41 domains: d39.example, d38.example, d37.example and 38 more"
    ]


def test_post_up_is_the_only_bluesky_mover(brief):
    data = brief.collect("7d")
    assert [r[0].url.rsplit("/", 1)[-1] for r in rows(data, "bsky", "Movers")] == [POST_UP.rsplit("/", 1)[-1]]


def test_an_edit_deep_in_a_long_post_is_shown_at_the_difference():
    opening = "Statement from the desk. " * 12
    was, now = changed_excerpt(opening + "The crew was detained.", opening + "The crew was released on Tuesday.")
    assert was == "...t from the desk. The crew was detained."
    assert now == "...t from the desk. The crew was released on Tuesday."
    assert changed_excerpt("short  text", "short text") == ("short text", "(same words; only spacing or markup changed)")
    was, now = changed_excerpt("a" * 400, "b" + "a" * 399)
    assert was == "a" * 160 + "..." and now == "b" + "a" * 159 + "..."
