"""What each section reports for a window, from a database seeded across every tool."""

from datetime import timedelta

from ttw_brief.core import Brief
from ttw_brief.sections import Link, changed_excerpt

from ttw_core import store

from .conftest import IN, IN2, NOW, OLD, POST_UP, capture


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
    ]


def test_counts_per_area(brief):
    data = brief.collect("24h")
    assert data.section("archiver").counts == {"captures": 2, "pages changed": 1, "refused": 1, "errors": 0}
    assert data.section("watch").counts == {"new items": 2, "alert hits": 1, "sources failing": 1, "items not captured": 0}
    assert data.section("bsky").counts == {"new posts": 1, "term matches": 1, "posts gaining engagement": 1}
    assert data.section("telegram").counts == {"new posts": 1, "term matches": 1, "edited": 1, "no longer shown": 1}
    assert data.section("reddit").counts == {"threads with new readings": 1, "new comments": 2}
    assert data.section("domains").counts == {"lookups": 3, "changes": 1, "address rotations": 0, "failed lookups": 2}
    assert data.section("tracers").counts == {"new candidates": 3, "citation edges on new candidates": 1}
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
    assert edit[2:] == ["text", "The vessel was boarded", "The vessel was never boarded"]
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


def test_a_comparison_against_an_older_capture_is_not_an_edit_in_the_window(conn, data_dir):
    """The edit happened days ago, between captures 1 and 2. Capture 3 is new and equal
    to 2. An operator comparing 1 with 3 stores a 'changed' row for that pair."""
    url = "https://news.example/story-a"
    conn.execute("INSERT INTO tracked_urls(id, url, label, created_at) VALUES (1, ?, 'Example story', ?)", (url, OLD))
    for cid, at in ((1, "2026-11-01T08:00:00Z"), (2, OLD), (3, IN)):
        capture(conn, cid, "archiver", url, at)
        conn.execute("INSERT INTO archiver_captures(capture_id, tracked_id, kind) VALUES (?, 1, 'fetch')", (cid,))
    conn.executemany(
        "INSERT INTO text_diffs(tracked_id, from_capture, to_capture, changed, added_chars, removed_chars, unified_diff, created_at) "
        "VALUES (1, ?, ?, ?, 5, 5, '@@', ?)",
        [(1, 2, 1, OLD), (2, 3, 0, IN), (1, 3, 1, IN)],
    )
    conn.commit()
    data = Brief(conn=conn, data_dir=data_dir, now=NOW).collect("24h")
    assert data.signals == [] and data.section("archiver").counts["pages changed"] == 0
    # a backdated import slots in by its capture time, not by its id
    capture(conn, 4, "archiver", url, "2026-11-04T20:00:00Z")
    conn.execute("INSERT INTO archiver_captures(capture_id, tracked_id, kind) VALUES (4, 1, 'manual_import')")
    conn.execute(
        "INSERT INTO text_diffs(tracked_id, from_capture, to_capture, changed, added_chars, removed_chars, unified_diff, created_at) "
        "VALUES (1, 4, 3, 1, 9, 2, '@@', ?)", (IN,)
    )
    conn.commit()
    change = rows(Brief(conn=conn, data_dir=data_dir, now=NOW).collect("24h"), "archiver", "Text changes")[0]
    assert change[1].app == "/archiver/1/diff?from_id=4&to_id=3" and change[2:] == [9, 2]


def test_a_hold_under_the_warn_policy_is_still_a_hold(conn, data_dir):
    conn.execute("INSERT INTO runner_runs(id, trigger, started_at, finished_at, opsec) VALUES (1, 'schedule', ?, ?, 'warn')", (IN, IN))
    conn.executemany(
        "INSERT INTO runner_step_runs(run_id, step, started_at, finished_at, status, result) VALUES (1, ?, ?, ?, ?, ?)",
        [("opsec-gate", IN, IN, "ok", "warn: egress 198.51.100.7; local resolvers: not on a tunnel"),
         ("telegram-pull", IN, IN, "skipped", "held back by the opsec gate (warn)"),
         ("bsky-pull", IN, IN, "skipped", "held back by the opsec gate (warn)"),
         ("reddit-run", IN, IN, "skipped", "no Reddit research credentials in the environment")],
    )
    conn.commit()
    health = Brief(conn=conn, data_dir=data_dir, now=NOW).collect("24h").section("collection")
    assert health.counts["gate holds"] == 1 and health.counts["failed steps"] == 0
    assert health.problems == [
        "the opsec gate held the network steps back in 1 run "
        "(warn: egress 198.51.100.7; local resolvers: not on a tunnel)"
    ]


def test_official_items_that_could_not_be_captured_are_a_problem(seeded, data_dir):
    seeded.executemany(
        "INSERT INTO watch_items(source, url, title, first_seen_at, status) VALUES (?,?,?,?,?)",
        [("ministry-example", "https://ministry.example/9", "Statement nine", IN2, "error"),
         ("agency-example", "https://agency.example/8", "Notice eight", IN2, "refused")],
    )
    seeded.commit()
    watch = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h").section("watch")
    assert watch.counts["items not captured"] == 2 and watch.counts["new items"] == 4
    line = next(x for x in watch.problems if "could not be captured" in x)
    assert line.startswith("2 new official items could not be captured (")
    assert "alert rules were not checked against them" in line
    lost = next(b for b in watch.blocks if b.title.startswith("New items that could not"))
    assert {r[3] for r in lost.rows} == {"error", "refused"}


def test_a_reading_without_a_count_is_not_the_baseline(seeded, data_dir):
    seeded.execute(
        "INSERT INTO telegram_views(ref, snapshot_at, views, views_raw) VALUES ('examplenewsdesk/10', '2026-11-04T10:00:00Z', NULL, '')"
    )
    seeded.commit()
    tg = rows(Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h"), "telegram", "Movers")
    assert ("examplenewsdesk/10", "+800", 100, 900) == (tg[0][0].text, *tg[0][2:5])


def test_an_edit_of_the_link_only_shows_the_addresses(seeded, data_dir):
    seeded.execute(
        "UPDATE telegram_post_edits SET old_text = 'Read more', new_text = 'Read more', what = 'links', "
        "old_links_json = ?, new_links_json = ?",
        ('[{"url": "https://a.example/1"}]', '[{"url": "https://b.example/2"}]'),
    )
    seeded.commit()
    edit = rows(Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h"), "telegram", "Edited posts")[0]
    assert edit[2:] == ["links", "links: https://a.example/1", "links: https://b.example/2"]
    # a database whose Telegram tables predate the detail columns still reads
    for col in ("what", "old_links_json", "new_links_json", "old_media_json", "new_media_json"):
        seeded.execute(f"ALTER TABLE telegram_post_edits DROP COLUMN {col}")
    data = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h")
    assert rows(data, "telegram", "Edited posts")[0][2] == "text" and data.section("telegram").problems == [
        "1 Telegram channel unreadable: @privatechan"
    ]


def test_addresses_rotating_inside_one_network_are_counted_not_signalled(seeded, data_dir):
    seeded.execute(
        "INSERT INTO domain_changes(domain, source, target, field, old_value, new_value, noticed_at) "
        "VALUES ('cdn.example', 'dns', 'A', 'records (rotation within the same network)', '192.0.2.1', '192.0.2.2', ?)",
        (IN2,),
    )
    seeded.commit()
    d = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h").section("domains")
    assert d.counts["changes"] == 1 and d.counts["address rotations"] == 1
    assert d.signals == ["1 infrastructure change on 1 domain: desk.example"]


def test_reanalysing_a_case_does_not_make_its_old_edges_new(seeded, data_dir):
    # the analysis rewrote every edge of the case just now, for a candidate found long ago
    seeded.execute("UPDATE cite_candidates SET added_at = ?", (OLD,))
    seeded.commit()
    t = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h").section("tracers")
    assert t.counts == {"new candidates": 2, "citation edges on new candidates": 0}


def test_screenshots_are_not_counted_as_requests_without_an_answer(seeded, data_dir):
    capture(seeded, 50, "archiver", "https://news.example/story-a", IN2, status=None)
    seeded.execute("INSERT INTO archiver_captures(capture_id, tracked_id, kind, parent_capture_id) VALUES (50, 1, 'screenshot', 3)")
    seeded.commit()
    data = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h")
    assert rows(data, "collection", "Captures stored by tool") == [["archiver", 2, 1]]


def test_only_tracked_reddit_threads_are_listed(seeded, data_dir):
    seeded.execute(
        "INSERT INTO reddit_posts(id, subreddit, title, created_utc, permalink, first_seen_at, raw_json) "
        "VALUES ('zzz', 'examplenews', 'A search result nobody tracks', ?, '/r/examplenews/comments/zzz/x/', ?, '{}')",
        (IN, IN),
    )
    seeded.execute("INSERT INTO reddit_post_stats(post_id, snapshot_at, score, num_comments) VALUES ('zzz', ?, 1, 0)", (IN,))
    seeded.execute("INSERT INTO reddit_post_stats(post_id, snapshot_at, score, num_comments) VALUES ('zzz', ?, 1, 0)", (IN2,))
    seeded.commit()
    data = Brief(conn=seeded, data_dir=data_dir, now=NOW).collect("24h")
    assert [r[0].text for r in rows(data, "reddit", "Tracked threads")] == ["Thread about the ship"]
    assert data.section("reddit").counts["threads with new readings"] == 1


def test_a_days_captures_must_be_in_a_manifest_written_after_them(conn, data_dir):
    def manifest(date: str, generated: str) -> None:
        conn.execute(
            "INSERT INTO evidence_manifests(date, path, sha256, generated_at) VALUES (?,?,?,?)",
            (date, f"manifests/{date}-{generated}.sha256", "ab", generated),
        )

    def problems() -> list[str]:
        return Brief(conn=conn, data_dir=data_dir, now=NOW).collect("7d").section("collection").problems

    capture(conn, 1, "archiver", "https://news.example/a", "2026-11-03T08:00:00Z")
    manifest("2026-11-03", "2026-11-03T09:00:00Z")
    capture(conn, 2, "archiver", "https://news.example/b", "2026-11-03T15:00:00Z")  # after its day's manifest
    capture(conn, 3, "archiver", "https://news.example/c", "2026-11-05T08:00:00Z")  # today: not due yet
    conn.commit()
    assert problems() == []  # no later run has had the chance to go back for the 3rd
    manifest("2026-11-04", "2026-11-04T09:00:00Z")  # a later run that did not redo the 3rd
    conn.commit()
    assert problems() == [
        "captures of 2026-11-03 are in no evidence manifest: the manifest for that day was "
        "written before them (or never) and later runs did not redo it"
    ]
    conn.execute("UPDATE evidence_manifests SET superseded = 1 WHERE date = '2026-11-03'")
    manifest("2026-11-03", "2026-11-04T09:00:01Z")  # the run went back for it
    conn.commit()
    assert problems() == []


def test_runs_skipped_for_ttw_offline_are_a_problem(conn, data_dir):
    conn.execute("INSERT INTO runner_runs(id, trigger, started_at, finished_at) VALUES (1, 'schedule', ?, ?)", (IN, IN))
    conn.executemany(
        "INSERT INTO runner_step_runs(run_id, step, started_at, finished_at, status, result) VALUES (1, ?, ?, ?, 'skipped', ?)",
        [("telegram-pull", IN, IN, "skipped: TTW_OFFLINE is set; network steps stay due"),
         ("bsky-pull", IN, IN, "skipped: TTW_OFFLINE is set; network steps stay due")],
    )
    conn.commit()
    health = Brief(conn=conn, data_dir=data_dir, now=NOW).collect("24h").section("collection")
    assert health.problems == [
        "TTW_OFFLINE was set: 1 run skipped every network step, so nothing was collected by them"
    ]
    assert health.counts["gate holds"] == 0
