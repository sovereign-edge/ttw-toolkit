"""Offline fixtures: one database with every tool's tables, seeded by plain SQL with
invented pages, channels and domains. The brief only reads, so no transport is needed."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import ttw_app
import ttw_archiver
import ttw_bsky
import ttw_cite
import ttw_domain
import ttw_evidence
import ttw_reddit
import ttw_runner
import ttw_telegram
import ttw_trace
import ttw_watch
from ttw_brief.core import Brief

from ttw_core import store

NOW = datetime(2026, 11, 5, 12, 0, 0, tzinfo=UTC)
IN = "2026-11-05T08:00:00Z"  # inside the default 24h window
IN2 = "2026-11-05T09:30:00Z"
EDGE = "2026-11-04T11:00:00Z"  # an hour before the window opens
OLD = "2026-11-02T08:00:00Z"
POST_UP = "at://did:plc:aaaa/app.bsky.feed.post/3up"
POST_FLAT = "at://did:plc:bbbb/app.bsky.feed.post/3flat"

MIGRATION_DIRS = [
    Path(pkg.__file__).parent / "migrations"
    for pkg in (
        ttw_archiver,
        ttw_bsky,
        ttw_telegram,
        ttw_watch,
        ttw_reddit,
        ttw_trace,
        ttw_cite,
        ttw_domain,
        ttw_runner,
        ttw_evidence,
        ttw_app,
    )
]


def run(conn, sql: str, rows: list[tuple]) -> None:
    conn.executemany(sql, rows)


def capture(conn, cid: int, tool: str, url: str, at: str, status: int | None = 200, text: bool = True) -> None:
    conn.execute(
        "INSERT INTO captures(id, tool, requested_url, final_url, status, captured_at, sha256, "
        "raw_path, text_path) VALUES (?,?,?,?,?,?,?,?,?)",
        (cid, tool, url, url, status, at, f"{cid:064x}", f"raw/{tool}/{cid}.html",
         f"text/{tool}/{cid}.txt" if text and status == 200 else None),
    )


def seed(conn) -> None:
    a, b = "https://news.example/story-a", "https://news.example/story-b"
    # archiver: story A edited inside the window, story B refused; an older edit outside it
    run(
        conn,
        "INSERT INTO tracked_urls(id, url, label, interval_seconds, created_at) VALUES (?,?,?,?,?)",
        [(1, a, "Example story", 3600, OLD), (2, b, None, 3600, OLD)],
    )
    for cid, url, at, status in (
        (1, a, "2026-11-01T08:00:00Z", 200),
        (2, a, OLD, 200),
        (3, a, IN, 200),
        (4, b, IN, 403),
    ):
        capture(conn, cid, "archiver", url, at, status)
    conn.execute("UPDATE captures SET note = 'refused: robots.txt disallows' WHERE id = 4")
    run(
        conn,
        "INSERT INTO archiver_captures(capture_id, tracked_id, kind) VALUES (?,?,?)",
        [(1, 1, "fetch"), (2, 1, "fetch"), (3, 1, "fetch"), (4, 2, "refusal")],
    )
    run(
        conn,
        "INSERT INTO text_diffs(tracked_id, from_capture, to_capture, changed, added_chars, "
        "removed_chars, unified_diff, created_at) VALUES (?,?,?,?,?,?,?,?)",
        [
            (1, 1, 2, 1, 5, 5, "@@", OLD),  # outside the window
            (1, 2, 3, 1, 40, 12, "@@", IN),  # the edit
            (1, 1, 3, 1, 45, 17, "@@", IN),  # the same capture against an older one
        ],
    )
    # official watch: one alert hit, two new items, one failing source
    run(
        conn,
        "INSERT INTO watch_sources(name, enabled, last_run_at, last_status, last_error) "
        "VALUES (?,?,?,?,?)",
        [("ministry-example", 1, IN, 503, "HTTP 503"), ("agency-example", 1, IN, 200, None),
         ("stale-example", 1, OLD, 500, "HTTP 500")],
    )
    run(
        conn,
        "INSERT INTO watch_items(id, source, url, title, first_seen_at, status) VALUES (?,?,?,?,?,?)",
        [
            (1, "agency-example", "https://agency.example/1", "Briefing on a notification mechanism", IN, "captured"),
            (2, "agency-example", "https://agency.example/2", "Routine notice", IN2, "captured"),
            (3, "agency-example", "https://agency.example/0", "Old notice", OLD, "captured"),
        ],
    )
    conn.execute(
        "INSERT INTO watch_alert_rules(id, pattern, lang, created_at) VALUES (1, 'notification mechanism', 'any', ?)",
        (OLD,),
    )
    conn.execute(
        "INSERT INTO watch_alerts(item_id, rule_id, sentence, created_at) VALUES (1, 1, ?, ?)",
        ("Both sides may set up a notification mechanism.", IN),
    )
    # bluesky: one new matching post that gained engagement, one with a single reading
    conn.execute("INSERT INTO bsky_watch_terms(id, set_name, query, created_at) VALUES (1, 'ship', 'boarding', ?)", (OLD,))
    run(
        conn,
        "INSERT INTO bsky_posts(uri, cid, author_did, author_handle, text, first_seen_at, raw_json) "
        "VALUES (?,?,?,?,?,?,?)",
        [
            (POST_UP, "c1", "did:plc:aaaa", "desk.example", "The boarding story is moving", IN, "{}"),
            (POST_FLAT, "c2", "did:plc:bbbb", "other.example", "Unrelated", OLD, "{}"),
        ],
    )
    conn.execute("INSERT INTO bsky_matches(post_uri, term_id) VALUES (?, 1)", (POST_UP,))
    run(
        conn,
        "INSERT INTO bsky_engagement(uri, snapshot_at, likes, reposts, replies, quotes) VALUES (?,?,?,?,?,?)",
        [(POST_UP, IN, 1, 1, 1, 1), (POST_UP, IN2, 20, 6, 3, 1), (POST_FLAT, IN, 5, 0, 0, 0)],
    )
    # telegram: an edit, a removal, a mover, a matching new post and an unreadable channel
    run(
        conn,
        "INSERT INTO telegram_watch_channels(set_name, username, created_at) VALUES (?,?,?)",
        [("ship", "examplenewsdesk", OLD), ("ship", "privatechan", OLD)],
    )
    conn.execute("INSERT INTO telegram_watch_terms(id, set_name, query, created_at) VALUES (1, 'ship', 'vessel', ?)", (OLD,))
    run(
        conn,
        "INSERT INTO telegram_channels(username, title, first_seen_at, last_seen_at, last_error) VALUES (?,?,?,?,?)",
        [("examplenewsdesk", "Example News Desk", OLD, IN, None),
         ("privatechan", None, OLD, OLD, "no public web preview")],
    )
    run(
        conn,
        "INSERT INTO telegram_posts(ref, channel, post_id, posted_at, text, first_seen_at, "
        "last_seen_at, missing_since) VALUES (?,?,?,?,?,?,?,?)",
        [
            ("examplenewsdesk/8", "examplenewsdesk", 8, OLD, "The vessel was never boarded", OLD, IN, None),
            ("examplenewsdesk/9", "examplenewsdesk", 9, OLD, "Unconfirmed claim about the crew", OLD, OLD, IN),
            ("examplenewsdesk/10", "examplenewsdesk", 10, IN, "New vessel update", IN, IN2, None),
        ],
    )
    conn.execute(
        "INSERT INTO telegram_post_edits(ref, seen_at, old_text, new_text) VALUES (?,?,?,?)",
        ("examplenewsdesk/8", IN, "The vessel was boarded", "The vessel was never boarded"),
    )
    conn.execute("INSERT INTO telegram_matches(ref, term_id) VALUES ('examplenewsdesk/10', 1)")
    run(
        conn,
        "INSERT INTO telegram_views(ref, snapshot_at, views, views_raw) VALUES (?,?,?,?)",
        [("examplenewsdesk/10", IN, 100, "100"), ("examplenewsdesk/10", IN2, 900, "900"),
         ("examplenewsdesk/8", EDGE, 5000, "5K"), ("examplenewsdesk/8", IN, 5200, "5.2K")],
    )
    # reddit: one tracked thread read before and inside the window
    conn.execute(
        "INSERT INTO reddit_posts(id, subreddit, title, created_utc, permalink, first_seen_at, raw_json) "
        "VALUES ('abc', 'examplenews', 'Thread about the ship', ?, '/r/examplenews/comments/abc/thread/', ?, '{}')",
        (OLD, OLD),
    )
    conn.execute("INSERT INTO reddit_tracked(post_id, interval_seconds, created_at) VALUES ('abc', 21600, ?)", (OLD,))
    run(
        conn,
        "INSERT INTO reddit_post_stats(post_id, snapshot_at, score, num_comments) VALUES (?,?,?,?)",
        [("abc", EDGE, 10, 3), ("abc", IN, 50, 9)],
    )
    run(
        conn,
        "INSERT INTO reddit_comments(id, post_id, parent_id, created_utc, body, first_seen_at, raw_json) "
        "VALUES (?,?,?,?,?,?,?)",
        [("c1", "abc", "t3_abc", IN, "x", IN, "{}"), ("c2", "abc", "t3_abc", IN, "y", IN, "{}"),
         ("c0", "abc", "t3_abc", OLD, "z", OLD, "{}")],
    )
    # domains: an address change, and certificate lookups that failed twice
    conn.execute("INSERT INTO domain_domains(domain, added_at, last_run_at) VALUES ('desk.example', ?, ?)", (OLD, IN))
    run(
        conn,
        "INSERT INTO domain_runs(id, domain, source, target, ran_at, status, error) VALUES (?,?,?,?,?,?,?)",
        [(1, "desk.example", "dns", "A", IN, "ok", None),
         (2, "desk.example", "ct", "desk.example", IN, "error", "HTTP 502"),
         (3, "other.example", "ct", "other.example", IN, "error", "HTTP 502"),
         (4, "desk.example", "ct", "desk.example", OLD, "error", "HTTP 502")],
    )
    run(
        conn,
        "INSERT INTO domain_changes(domain, source, target, field, old_value, new_value, noticed_at, run_id) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [("desk.example", "dns", "A", "addresses", "192.0.2.10", "198.51.100.20", IN, 1),
         ("desk.example", "rdap", "desk.example", "registrar", "Old Registrar", "New Registrar", OLD, None)],
    )
    # tracers: a propagation pickup and a citation candidate with an edge
    conn.execute("INSERT INTO trace_cases(id, slug, origin_url, created_at) VALUES (1, 'ship-story', ?, ?)", (a, OLD))
    run(
        conn,
        "INSERT INTO trace_pickups(case_id, url, source_provider, created_at, relevant) VALUES (?,?,?,?,?)",
        [(1, "https://blog.example/1", "gdelt", IN, 1), (1, "https://blog.example/2", "gdelt", IN, 0),
         (1, "https://blog.example/0", "gdelt", OLD, 1)],
    )
    conn.execute("INSERT INTO cite_cases(id, slug, title, created_at) VALUES (1, 'ship-citations', 'Ship', ?)", (OLD,))
    conn.execute(
        "INSERT INTO cite_candidates(id, case_id, url, url_norm, source_provider, added_at, relevant) "
        "VALUES (1, 1, 'https://blog.example/3', 'blog.example/3', 'local', ?, 1)",
        (IN,),
    )
    conn.execute(
        "INSERT INTO cite_edges(case_id, candidate_id, target_kind, target_id, kind, confidence, created_at) "
        "VALUES (1, 1, 'origin', 1, 'link', 1.0, ?)",
        (IN,),
    )
    # runner: a scheduled run whose gate failed, one held-back step and one failed step
    conn.execute("INSERT INTO runner_runs(id, trigger, started_at, finished_at) VALUES (1, 'schedule', ?, ?)", (IN, IN))
    run(
        conn,
        "INSERT INTO runner_step_runs(run_id, step, started_at, finished_at, status, result, error) "
        "VALUES (?,?,?,?,?,?,?)",
        [(1, "opsec-gate", IN, IN, "failed", "fail: egress 203.0.113.9; exit network expected: is the VPN on?", None),
         (1, "telegram-pull", IN, IN, "skipped", "held back by the opsec gate (fail)", None),
         (1, "search-index", IN, IN, "failed", None, "RuntimeError: boom"),
         (1, "evidence-manifest", IN, IN, "ok", "manifest 2026-11-05: 4 files, written", None)],
    )
    conn.execute(
        "INSERT INTO domain_opsec_runs(ran_at, egress_ip, country, network, verdict, result_json) "
        "VALUES (?, '203.0.113.9', 'ZZ', 'Home ISP Example', 'fail', '{}')",
        (IN,),
    )
    conn.execute(
        "INSERT INTO app_jobs(id, tool, name, status, created_at, finished_at) "
        "VALUES (7, 'archiver', 'run-due', 'failed', ?, ?)",
        (IN, IN),
    )
    conn.execute(
        "INSERT INTO evidence_manifests(date, path, sha256, generated_at) "
        "VALUES ('2026-11-02', 'manifests/2026-11-02.sha256', 'ab', ?)",
        (OLD,),
    )
    conn.commit()


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


@pytest.fixture
def conn(data_dir):
    c = store.connect(data_dir / "ttw.db")
    store.migrate(c, MIGRATION_DIRS)
    yield c
    c.close()


@pytest.fixture
def seeded(conn):
    seed(conn)
    return conn


@pytest.fixture
def brief(seeded, data_dir) -> Brief:
    return Brief(conn=seeded, data_dir=data_dir, now=NOW)
