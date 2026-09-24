import json

import pytest
from ttw_reddit.client import CredentialsMissing, FixtureClient, RequestCounter
from ttw_reddit.core import RedditCollector

from ttw_core import store

from .conftest import CD, FIXTURES, GEO, NOW, QUERY, SUBS, WN


def count(rc, table, where="1=1", args=()):
    return rc.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0]


def test_search_stores_posts_stats_and_raw_snapshots(rc, data_dir):
    rows = rc.search(QUERY, SUBS, since_seconds=7 * 86400, limit=100)
    assert [r["id"] for r in rows] == [WN, "1nkm5rt", CD, GEO, "1nkw3pz"]
    assert [r["score"] for r in rows] == [3400, 1520, 412, 231, 96]
    assert (
        rows[2]["subreddit"] == "CredibleDefense"
        and rows[2]["latest_snapshot_at"] == "2026-09-23T12:00:00Z"
    )
    assert rows[3]["is_self"] == 1 and rows[3]["selftext"].startswith("CNN reported")
    assert count(rc, "reddit_posts") == 5 and count(rc, "reddit_post_stats") == 5
    assert count(rc, "reddit_comments") == 0
    # evidence: one raw JSON per result, hashed, dated by capture time, linked to the post
    caps = rc.captures_for(CD)
    assert len(caps) == 1 and caps[0]["kind"] == "search"
    cap = caps[0]
    raw = data_dir / cap["raw_path"]
    assert cap["raw_path"].startswith("raw/reddit-collector/2026/09/23/") and raw.suffix == ".json"
    body = raw.read_bytes()
    assert store.sha256_hex(body) == cap["sha256"] == raw.stem
    doc = json.loads(body)
    assert doc["submission"]["id"] == CD and "comments" not in doc
    assert body == json.dumps(doc, sort_keys=True, ensure_ascii=False).encode()
    assert cap["captured_at"] == "2026-09-23T12:00:00Z"
    assert (
        cap["final_url"]
        == "https://www.reddit.com/r/CredibleDefense/comments/1nkq7xa/cnn_us_military_nearly_boarded_a_chinese_ship_afte/"
    )
    assert cap["requested_url"].startswith("fixture://")
    assert "x-ttw-source" in cap["headers_json"]
    assert (data_dir / cap["text_path"]).read_text().startswith("CNN: US military nearly boarded")
    post = rc.post(CD)
    assert (
        post["created_utc"] == "2026-09-18T18:42:11Z"
        and post["first_seen_at"] == "2026-09-23T12:00:00Z"
    )
    assert json.loads(post["raw_json"])["name"] == "t3_1nkq7xa"


def test_search_respects_since_and_subreddits(rc):
    assert [r["id"] for r in rc.search(QUERY, None, since_seconds=30 * 86400)] == [
        WN,
        "1nkm5rt",
        CD,
        GEO,
        "1n9x2ab",
        "1nkw3pz",
        "1nkp2qq",
    ]
    assert [r["id"] for r in rc.search(QUERY, ["OSINT"], since_seconds=7 * 86400)] == ["1nkw3pz"]
    assert rc.search("no such thing anywhere", SUBS) == []


def test_search_twice_appends_stats_but_not_posts(rc, clock):
    rc.search(QUERY, SUBS)
    clock.advance(hours=1)
    rc.search(QUERY, SUBS)
    assert count(rc, "reddit_posts") == 5
    assert count(rc, "reddit_post_stats") == 10
    assert count(rc, "captures") == 10
    assert rc.post(CD)["first_seen_at"] == "2026-09-23T12:00:00Z"
    # same instant again: the stats row is the same snapshot, so nothing is appended
    rc.search(QUERY, SUBS)
    assert count(rc, "reddit_post_stats") == 10


def test_thread_stores_comment_forest_in_tree_order(rc, data_dir):
    row = rc.thread(f"https://www.reddit.com/r/CredibleDefense/comments/{CD}/whatever/")
    assert row["id"] == CD and row["score"] == 412 and row["num_comments"] == 23
    comments = rc.comments(CD)
    assert len(comments) == 23
    ids = [c["id"] for c in comments]
    # top level by score desc, children directly after their parent
    assert ids[0] == "nlq1c4d" and ids[1] == "nlq1f7e"
    assert ids.index("nlq2n2s") == ids.index("nlq2l0r") + 1
    assert comments[0]["score"] == 188 and comments[0]["depth"] == 0
    assert max(c["depth"] for c in comments) == 4
    assert comments[0]["parent_id"] == f"t3_{CD}"
    assert all(c["first_seen_at"] == "2026-09-23T12:00:00Z" for c in comments)
    assert count(rc, "reddit_comment_stats") == 23
    caps = rc.captures_for(CD)
    assert [c["kind"] for c in caps] == ["thread"]
    doc = json.loads((data_dir / caps[0]["raw_path"]).read_bytes())
    assert len(doc["comments"]) == 23
    text = (data_dir / caps[0]["text_path"]).read_text()
    assert "fires_and_effects (188)" in text and "    quarterdeck_qm (41)" in text
    assert rc.stats_history(CD)[0]["upvote_ratio"] == 0.96


def test_thread_depth_limit(rc):
    rc.thread(CD, depth=1)
    assert max(c["depth"] for c in rc.comments(CD)) == 1
    assert len(rc.comments(CD)) == 14


def test_second_snapshot_appends_stats_updates_bodies_keeps_first_seen(rc, clock, data_dir):
    rc.thread(CD)
    clock.advance(hours=14)
    rc.thread(CD)
    hist = rc.stats_history(CD)
    assert [(h["snapshot_at"], h["score"], h["num_comments"]) for h in hist] == [
        ("2026-09-23T12:00:00Z", 412, 23),
        ("2026-09-24T02:00:00Z", 468, 28),
    ]
    comments = {c["id"]: c for c in rc.comments(CD)}
    assert len(comments) == 28
    assert comments["nlq1c4d"]["score"] == 215  # latest score
    assert comments["nlq1c4d"]["first_seen_at"] == "2026-09-23T12:00:00Z"
    assert comments["nlq9b1b"]["first_seen_at"] == "2026-09-24T02:00:00Z"
    assert "Edit: two of the three gaps" in comments["nlq2c3n"]["body"]
    scores = rc.conn.execute(
        "SELECT score FROM reddit_comment_stats WHERE comment_id = 'nlq1c4d' ORDER BY snapshot_at"
    ).fetchall()
    assert [s[0] for s in scores] == [188, 215]
    assert count(rc, "reddit_comment_stats") == 23 + 28
    # two raw files with different hashes, both intact
    caps = rc.captures_for(CD)
    assert len(caps) == 2 and caps[0]["sha256"] != caps[1]["sha256"]
    for c in caps:
        assert store.sha256_hex((data_dir / c["raw_path"]).read_bytes()) == c["sha256"]


def test_stats_are_never_updated_or_deleted(rc, clock):
    rc.thread(CD)
    first = dict(rc.stats_history(CD)[0])
    clock.advance(hours=14)
    rc.thread(CD)
    rc.track(CD)
    rc.run()
    assert dict(rc.stats_history(CD)[0]) == first
    assert len(rc.stats_history(CD)) == 2


def test_track_is_idempotent_and_fetches_once(rc, client):
    t = rc.track(f"https://redd.it/{CD}", every="6h")
    assert t["post_id"] == CD and t["interval_seconds"] == 21600
    assert t["last_run_at"] == "2026-09-23T12:00:00Z" and t["created_at"] == "2026-09-23T12:00:00Z"
    assert t["score"] == 412 and t["title"].startswith("CNN:")
    used = client.counter.count
    t2 = rc.track(CD, every="1h")
    assert t2["interval_seconds"] == 3600 and client.counter.count == used
    assert count(rc, "reddit_tracked") == 1 and count(rc, "captures") == 1
    assert [r["post_id"] for r in rc.tracked()] == [CD]
    rc.untrack(CD)
    assert rc.tracked() == [] and rc.post(CD) is not None


def test_track_after_search_fetches_the_thread(rc):
    rc.search(QUERY, SUBS)
    assert rc.comments(CD) == []
    rc.track(CD)
    assert len(rc.comments(CD)) == 23
    assert [c["kind"] for c in rc.captures_for(CD)] == ["search", "thread"]


def test_run_snapshots_only_due_threads(rc, clock):
    rc.track(CD, every="12h")
    rc.track(GEO, every="1d")
    assert rc.run() == []
    clock.advance(hours=12)
    assert rc.run() == [CD]
    assert rc.post(CD)["score"] == 468
    assert rc.tracked()[0]["last_run_at"] == "2026-09-24T00:00:00Z"
    clock.advance(hours=12)
    assert rc.run() == [CD, GEO]
    assert len(rc.stats_history(CD)) == 3 and len(rc.stats_history(GEO)) == 2


def test_request_cap_stops_run_cleanly(rc, clock, client):
    for pid in (CD, GEO, WN):
        rc.track(pid, every="1h")
    clock.advance(hours=2)
    # a fresh run with room for exactly one thread (submission + comments = 2 requests)
    capped = RedditCollector(
        conn=rc.conn,
        client=client,
        data_dir=rc.data_dir,
        now=clock,
        request_cap=client.counter.count + 2,
    )
    done = capped.run()
    assert done == [WN]  # due order is created_at then post id
    assert capped.cap_hit is not None and capped.cap_hit.cap == client.counter.cap
    assert "request cap reached" in str(capped.cap_hit)
    tracked = {t["post_id"]: t for t in rc.tracked()}
    assert tracked[WN]["last_run_at"] == "2026-09-23T14:00:00Z"
    assert tracked[CD]["last_run_at"] == "2026-09-23T12:00:00Z"
    assert len(rc.stats_history(CD)) == 1
    # nothing half-written: the second thread has no new capture
    assert len(rc.captures_for(CD)) == 1
    # a later run with a fresh cap finishes the rest
    later = RedditCollector(
        conn=rc.conn, client=client, data_dir=rc.data_dir, now=clock, request_cap=500
    )
    assert later.run() == [CD, GEO] and later.cap_hit is None


def test_request_cap_mid_thread_keeps_partial_comments(rc, client):
    client.counter.cap = 1
    rc.thread(CD)  # submission fetched, comment fetch refused
    assert rc.cap_hit is not None
    assert rc.post(CD)["score"] == 412 and rc.comments(CD) == []


def test_search_cap_returns_what_was_stored(data_dir, clock):
    conn = store.connect(data_dir / "ttw.db")
    client = FixtureClient(FIXTURES, counter=RequestCounter(), now=clock)
    rc = RedditCollector(conn=conn, client=client, data_dir=data_dir, now=clock, request_cap=0)
    assert rc.search(QUERY, SUBS) == [] and rc.cap_hit is not None
    conn.close()


def test_resolve_and_require(rc):
    assert rc.resolve("t3_1NKQ7XA") == CD
    with pytest.raises(LookupError):
        rc.require(CD)
    assert rc.post(CD) is None


def test_posts_listing_joins_latest_stats(rc, clock):
    rc.search(QUERY, SUBS)
    clock.advance(hours=1)
    rc.thread(WN)
    rows = rc.posts(limit=3)
    # a search result does not advance the fixture snapshot, so the first thread fetch
    # sees snapshot 1 again; the listing shows the latest snapshot time either way
    assert [(r["id"], r["score"]) for r in rows] == [(WN, 3400), ("1nkm5rt", 1520), (CD, 412)]
    assert rows[0]["latest_snapshot_at"] == "2026-09-23T13:00:00Z"
    assert rows[1]["latest_snapshot_at"] == "2026-09-23T12:00:00Z"


def test_credentials_missing_raises_only_for_network_commands(data_dir):
    conn = store.connect(data_dir / "ttw.db")
    rc = RedditCollector(conn=conn, data_dir=data_dir, now=NOW)
    present, reason = rc.credentials_status()
    assert not present and "REDDIT_CLIENT_ID" in reason
    with pytest.raises(CredentialsMissing) as exc:
        rc.search(QUERY, SUBS)
    assert "https://www.reddit.com/prefs/apps" in str(exc.value)
    with pytest.raises(CredentialsMissing):
        rc.thread(CD)
    with pytest.raises(CredentialsMissing):
        rc.track(CD)
    # read-only commands work without credentials
    assert rc.posts() == [] and rc.tracked() == [] and rc.run() == []
    body, params, counts = rc.digest_markdown()
    assert "No tracked threads" in body and counts["tracked threads"] == 0
    conn.close()


def test_fixture_client_status_is_reported(rc):
    present, reason = rc.credentials_status()
    assert present and reason.startswith("fixture client:")
