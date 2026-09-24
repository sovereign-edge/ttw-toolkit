import json
from datetime import UTC, datetime, timedelta

from ttw_bsky import digest, xrpc

from ttw_core.testing import json_response

from .conftest import (
    ALICE_POST,
    BC_POST,
    BOB_REPLY,
    CMP_POST,
    NOW,
    TERM_SHIP,
    TERM_WAR,
    fx,
    make_monitor,
    url,
)


def test_sparkline_scales_to_max():
    assert digest.sparkline([]) == ""
    assert digest.sparkline([0, 0]) == "  "
    assert digest.sparkline([1, 2, 4, 8]) == "▁▂▄█"
    assert digest.sparkline([8, 0, 1]) == "█ ▁"


def test_hourly_counts_and_labels():
    start = datetime(2026, 9, 23, 9, 30, tzinfo=UTC)
    end = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)
    times = [
        "2026-09-23T09:45:00Z",
        "2026-09-23T10:10:00Z",
        "2026-09-23T10:59:59Z",
        "bad",
        None,
        "2026-09-23T08:00:00Z",
    ]
    assert digest.hourly_counts(times, start, end) == [1, 2, 0, 0]
    line = digest.hourly_sparkline(times, start, end)
    assert line == "2026-09-23T09:00:00Z |▄█  | 2026-09-23T13:00:00Z  (max 2 per hour)"


def test_posts_returns_latest_engagement_and_terms(watched):
    watched.pull("ship-story", since_seconds=7 * 86400)
    rows = watched.posts("ship-story", since_seconds=7 * 86400)
    assert [r["uri"] for r in rows][:2] == [
        "at://did:plc:sb54dpdfefflykmf5bcfvr7t/app.bsky.feed.post/3mw7bc2",
        ALICE_POST,
    ]
    by = {r["uri"]: r for r in rows}
    assert by[BC_POST]["terms"].split("\n") == [TERM_WAR, TERM_SHIP]
    assert by[BC_POST]["likes"] == 140 and by[BC_POST]["engagement_at"] == "2026-09-23T12:00:00Z"
    assert by[CMP_POST]["terms"] is None  # watched account, no term matched
    # a thread post that belongs to no set is invisible to the set view but not to the API
    watched.thread(BOB_REPLY)
    assert len(watched.posts("ship-story", since_seconds=7 * 86400)) == 5
    assert len(watched.posts(since_seconds=7 * 86400)) == 7
    assert len(watched.posts("ship-story", since_seconds=86400)) == 2
    assert len(watched.posts(limit=3)) == 3
    # latest snapshot wins
    later = make_monitor(watched.data_dir, {}, now=NOW + timedelta(hours=6))
    later.conn.execute(
        "INSERT INTO bsky_engagement(uri, snapshot_at, likes, reposts, replies, quotes) "
        "VALUES (?,?,?,?,?,?)",
        (BC_POST, "2026-09-23T18:00:00Z", 200, 60, 10, 7),
    )
    later.conn.commit()
    assert {r["uri"]: r["likes"] for r in watched.posts("ship-story")}[BC_POST] == 200


def test_digest_renders_from_fixtures(watched, routes, data_dir):
    watched.pull("ship-story", since_seconds=7 * 86400)
    uris = [r[0] for r in watched.conn.execute("SELECT uri FROM bsky_posts ORDER BY created_at")]
    routes[url(xrpc.GET_POSTS, {"uris": uris})] = json_response(fx("get_posts_later.json"))
    later = make_monitor(data_dir, routes, now=NOW + timedelta(hours=6))
    assert later.snapshot(days=7) == 3
    body, params, counts = later.digest_markdown("ship-story", since_seconds=7 * 86400)
    assert params["set"] == "ship-story" and params["window"] == "1w"
    assert params["window start"] == "2026-09-16T18:00:00Z"
    assert counts == {"sets": 1, "posts in window": 5, "posts matching a term": 3, "movers": 2}
    assert body.startswith("## Set: ship-story")
    assert "### Posts per hour" in body
    assert "2026-09-16T18:00:00Z |" in body and "| 2026-09-23T19:00:00Z  (max 1 per hour)" in body
    assert f"#### `{TERM_WAR}` (3)" in body and f"#### `{TERM_SHIP}` (1)" in body
    assert '#### `"AI hotline"` (0)\n\n- (no posts)' in body
    assert "### Top 10 by engagement" in body
    top = body.split("### Top 10 by engagement")[1].split("###")[0]
    assert top.lstrip().startswith("1. **@bellingcat.com** 2026-09-22T09:15:07Z")
    assert "total 281" in top  # 190 + 70 + 12 + 9 from the later snapshot
    assert "[link](https://bsky.app/profile/bellingcat.com/post/3mw7bc1)" in body
    watched_section = body.split("### Watchlist accounts posting about a term")[1].split("###")[0]
    assert "@bellingcat.com" in watched_section and "@chinamediaproject" not in watched_section
    assert "@osint-alice" not in watched_section
    movers = body.split("### Movers")[1]
    assert "+74 since 2026-09-23T12:00:00Z (was 207, now 281)" in movers
    assert movers.index("@bellingcat.com") < movers.index("@osint-alice")
    assert "—" not in body


def test_digest_all_sets_and_empty(mon):
    body, params, counts = mon.digest_markdown()
    assert "No sets on the watchlist" in body and counts["sets"] == 0
    mon.add_term(TERM_WAR, "a")
    mon.add_term(TERM_SHIP, "b")
    body, params, counts = mon.digest_markdown(since_seconds=3600)
    assert params["set"] == "all sets" and counts["sets"] == 2
    assert "## Set: a" in body and "## Set: b" in body
    assert "- (no post has two snapshots yet" in body


def test_write_digest_path_and_header(watched, data_dir):
    watched.pull("ship-story", since_seconds=7 * 86400)
    path = watched.write_digest("ship-story", since_seconds=7 * 86400)
    assert path == data_dir / "reports" / "bsky-monitor" / "2026-09-23_digest-ship-story.md"
    text = path.read_text()
    assert text.startswith("# Bluesky digest: ship-story\n\n- Tool: `bsky-monitor`")
    assert "- Run at: 2026-09-23T12:00:00Z, which is" in text and "(local)" in text
    assert "  - posts in window: 5" in text
    assert "—" not in text
    assert json.dumps(text) and "## Set: ship-story" in text
    assert watched.write_digest(since_seconds=86400).name == "2026-09-23_digest-all.md"


def test_movers_skip_snapshots_less_than_an_hour_apart(watched):
    watched.pull("ship-story", since_seconds=7 * 86400)  # snapshot at 12:00, total 207
    for at, likes in (("2026-09-23T12:30:00Z", 150), ("2026-09-23T18:00:00Z", 190)):
        watched.conn.execute(
            "INSERT INTO bsky_engagement(uri, snapshot_at, likes, reposts, replies, quotes) "
            "VALUES (?,?,?,?,?,?)",
            (BC_POST, at, likes, 52, 9, 6),
        )
    watched.conn.commit()
    rows = watched.posts("ship-story", since_seconds=7 * 86400)
    m = {x["uri"]: x for x in watched.movers(rows)}
    # 18:00 is compared with 12:30 (the newest snapshot at least an hour older), not 12:00
    assert m[BC_POST]["previous_at"] == "2026-09-23T12:30:00Z" and m[BC_POST]["delta"] == 40
    # with only two snapshots a minute apart, the earlier one is used
    watched.conn.execute(
        "INSERT INTO bsky_engagement(uri, snapshot_at, likes, reposts, replies, quotes) "
        "VALUES (?,?,?,?,?,?)",
        (ALICE_POST, "2026-09-23T12:01:00Z", 20, 3, 1, 0),
    )
    watched.conn.commit()
    m = {x["uri"]: x for x in watched.movers(rows)}
    assert m[ALICE_POST]["previous_at"] == "2026-09-23T12:00:00Z" and m[ALICE_POST]["delta"] == 8
