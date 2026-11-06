import json

import httpx
from ttw_bsky import xrpc

from ttw_core.testing import json_response

from .conftest import (
    ALICE_POST,
    BC_POST,
    BELLINGCAT_DID,
    BOB_REPLY,
    CMP_POST,
    NOW,
    TERM_HOTLINE,
    TERM_SHIP,
    TERM_WAR,
    feed_url,
    fx,
    html_403,
    make_monitor,
    search_url,
)


def _count(mon, table):
    return mon.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_pull_stores_posts_engagement_matches_and_evidence(watched, data_dir):
    s = watched.pull("ship-story", since_seconds=7 * 86400)
    # search: alice, bellingcat, bob (war) + bellingcat (ship; old post filtered)
    # feeds: bellingcat workshop post (bc post already known; repost and old post skipped), cmp
    assert s.new_posts == 5 and s.updated_posts == 0
    assert s.accounts_pulled == 2 and s.errors == []
    assert s.requests == 5  # three searches, two feeds; handles were resolved on add
    assert _count(watched, "bsky_posts") == 5
    assert _count(watched, "bsky_engagement") == 5  # one row per post per pull time
    # war term matched three posts from search; ship term matched the bellingcat post;
    # cmp's feed post mentions "notification mechanism" only, which is not a term here;
    # bob's reply mentions "almost started a war" but arrived via search already.
    matches = watched.conn.execute(
        "SELECT m.post_uri, t.query FROM bsky_matches m JOIN bsky_watch_terms t ON t.id = m.term_id"
    ).fetchall()
    pairs = {(r["post_uri"], r["query"]) for r in matches}
    assert (BC_POST, TERM_WAR) in pairs and (BC_POST, TERM_SHIP) in pairs
    assert (ALICE_POST, TERM_WAR) in pairs and (BOB_REPLY, TERM_WAR) in pairs
    assert s.matches == 4 and len(pairs) == 4
    assert not any(q == TERM_HOTLINE for _, q in pairs)
    row = watched.conn.execute("SELECT * FROM bsky_posts WHERE uri = ?", (BC_POST,)).fetchone()
    assert row["author_handle"] == "bellingcat.com" and row["author_did"] == BELLINGCAT_DID
    assert row["created_at"] == "2026-09-22T09:15:07Z" and row["lang"] == "en"
    assert row["first_seen_at"] == "2026-09-23T12:00:00Z"
    assert json.loads(row["raw_json"])["record"]["createdAt"] == "2026-09-22T09:15:07.509Z"
    assert "gizmodo.com" in row["embed_json"]
    eng = watched.conn.execute("SELECT * FROM bsky_engagement WHERE uri = ?", (BC_POST,)).fetchone()
    assert (eng["likes"], eng["reposts"], eng["replies"], eng["quotes"]) == (140, 52, 9, 6)
    assert eng["snapshot_at"] == "2026-09-23T12:00:00Z" and eng["capture_id"] is not None
    # evidence: every API response is a capture with the raw JSON on disk
    caps = watched.conn.execute(
        "SELECT * FROM captures WHERE tool = 'bsky-monitor' ORDER BY id"
    ).fetchall()
    assert len(caps) == 2 + 5
    search_cap = [c for c in caps if c["note"].startswith("searchPosts " + TERM_WAR)][0]
    assert search_cap["requested_url"] == search_url(TERM_WAR)
    assert (data_dir / search_cap["raw_path"]).read_bytes() == fx(
        "search_almost_started_a_war.json"
    )
    assert "bob-watches-ships.example.social" in (data_dir / search_cap["text_path"]).read_text()
    assert search_cap["note"] == f"searchPosts {TERM_WAR} page 1"


def test_repeated_pull_does_not_duplicate_rows(watched):
    watched.pull("ship-story", since_seconds=7 * 86400)
    s2 = watched.pull("ship-story", since_seconds=7 * 86400)
    assert s2.new_posts == 0 and s2.updated_posts == 5 and s2.matches == 0
    assert _count(watched, "bsky_posts") == 5
    assert _count(watched, "bsky_matches") == 4
    # same pull time (injected clock), so the engagement time series does not grow either
    assert _count(watched, "bsky_engagement") == 5
    # captures are evidence of each request and are kept as a series
    assert _count(watched, "captures") == 2 + 10


def test_pull_window_filters_by_created_at(watched):
    s = watched.pull("ship-story", since_seconds=86400)
    uris = {r[0] for r in watched.conn.execute("SELECT uri FROM bsky_posts")}
    # the fixture answers the same posts for the 24h window; only those created after
    # 2026-09-22T12:00Z survive the local filter
    assert uris == {ALICE_POST, f"at://{BELLINGCAT_DID}/app.bsky.feed.post/3mw7bc2"}
    assert s.new_posts == 2


def test_pull_all_sets_and_unknown_set(watched):
    assert watched.pull("nope").new_posts == 0
    watched.add_term(TERM_HOTLINE, "second")
    s = watched.pull(since_seconds=7 * 86400)
    assert s.new_posts == 5 and s.requests == 6


def test_search_pages_with_until_and_feeds_with_cursor(data_dir, routes):
    # search: a page that comes with a cursor is followed by the same query with
    # until=<oldest createdAt of the page>, never the cursor; the overlap is dropped
    mon = make_monitor(data_dir, routes)
    mon.add_term(TERM_WAR, "s")
    mon.add_account("bellingcat.com", "s")
    page1 = json.loads(fx("search_almost_started_a_war.json"))
    page1["cursor"] = "should-not-be-used"
    routes[search_url(TERM_WAR)] = json_response(json.dumps(page1))
    until_url = search_url(TERM_WAR, until="2026-09-21T19:05:41.000Z")
    calls = []
    routes[until_url] = lambda req: (
        calls.append(str(req.url)),
        json_response(fx("search_ai_chinese_ship.json")),  # bc post again + old post
    )[1]
    cursor_calls = []
    routes[search_url(TERM_WAR, limit=3) + "&cursor=should-not-be-used"] = lambda req: (
        cursor_calls.append(1),
        json_response(fx("search_empty.json")),
    )[1]
    # feed: cursor paging, second page holds only posts outside the window
    feed1 = json.loads(fx("feed_bellingcat.json"))
    feed1["cursor"] = "f1"
    routes[feed_url(BELLINGCAT_DID)] = json_response(json.dumps(feed1))
    feed_calls = []
    routes[feed_url(BELLINGCAT_DID) + "&cursor=f1"] = lambda req: (
        feed_calls.append(1),
        json_response(fx("feed_chinamediaproject.json")),
    )[1]
    s = mon.pull("s", since_seconds=7 * 86400)
    assert s.errors == [] and cursor_calls == []
    assert len(calls) == 1 and "until=2026-09-21T19%3A05%3A41.000Z" in calls[0]
    # the feed's first page ends with a post outside the window, so no second page
    assert feed_calls == []
    assert s.requests == 2 + 1
    notes = [
        r[0]
        for r in mon.conn.execute(
            "SELECT note FROM captures WHERE note LIKE ? ORDER BY id", (f"searchPosts {TERM_WAR}%",)
        )
    ]
    assert notes == [f"searchPosts {TERM_WAR} page 1", f"searchPosts {TERM_WAR} page 2"]
    assert s.new_posts == 3 + 1  # search page 1, plus the bc workshop post from the feed
    assert s.matches == 3  # the old post from page 2 is outside the window


def test_edge_403_on_public_appview_falls_back_and_records_both(watched, routes, data_dir):
    routes[search_url(TERM_WAR)] = html_403()
    routes[search_url(TERM_WAR, base=xrpc.FALLBACK_APPVIEW)] = json_response(
        fx("search_almost_started_a_war.json")
    )
    public_hits = []
    for term, fixture in (
        (TERM_SHIP, "search_ai_chinese_ship.json"),
        (TERM_HOTLINE, "search_empty.json"),
    ):
        routes[search_url(term)] = lambda req: (public_hits.append(1), html_403())[1]
        routes[search_url(term, base=xrpc.FALLBACK_APPVIEW)] = json_response(fx(fixture))
    s = watched.pull("ship-story", since_seconds=7 * 86400)
    assert s.errors == [] and s.new_posts == 5
    assert public_hits == []  # searchPosts is routed to the fallback after the first refusal
    assert s.requests == 2 + 2 + 2
    caps = watched.conn.execute(
        "SELECT * FROM captures WHERE note LIKE ? ORDER BY id", (f"searchPosts {TERM_WAR}%",)
    ).fetchall()
    assert [c["status"] for c in caps] == [403, 200]
    assert caps[0]["raw_path"].endswith(".html") and caps[0]["text_path"] is None
    assert (data_dir / caps[0]["raw_path"]).read_bytes() == fx("search_403.html")
    assert caps[1]["requested_url"].startswith("https://api.bsky.app/xrpc/")
    assert caps[1]["note"].endswith("page 1 (fallback appview)")


def test_refusal_on_both_appviews_is_retried_then_reported(data_dir, routes):
    sleeps = []
    mon = make_monitor(data_dir, routes, sleep=sleeps.append)
    mon.add_term(TERM_WAR, "s")
    mon.add_term(TERM_SHIP, "s")
    routes[search_url(TERM_WAR)] = html_403()
    routes[search_url(TERM_WAR, base=xrpc.FALLBACK_APPVIEW)] = html_403()
    routes[search_url(TERM_SHIP)] = html_403()
    ship_calls = []
    routes[search_url(TERM_SHIP, base=xrpc.FALLBACK_APPVIEW)] = lambda req: (
        ship_calls.append(1),
        json_response(fx("search_ai_chinese_ship.json")),
    )[1]
    s = mon.pull("s", since_seconds=7 * 86400)
    assert len(s.errors) == 1 and "api.bsky.app" in s.errors[0] and "403" in s.errors[0]
    assert s.new_posts == 1  # the other term still worked
    # public 403, then three fallback attempts with 5 s and 15 s pauses; the second
    # term skips the public edge because searchPosts is known to be refused there
    assert sleeps == [5.0, 15.0]
    assert s.requests == 4 + 1 and ship_calls == [1]
    notes = [r[0] for r in mon.conn.execute("SELECT note FROM captures ORDER BY id")]
    assert notes == [
        f"searchPosts {TERM_WAR} page 1",
        f"searchPosts {TERM_WAR} page 1 (fallback appview)",
        f"searchPosts {TERM_WAR} page 1 (fallback appview) retry 1",
        f"searchPosts {TERM_WAR} page 1 (fallback appview) retry 2",
        f"searchPosts {TERM_SHIP} page 1 (fallback appview)",
    ]


def test_network_error_is_reported(watched, routes):
    routes[feed_url(BELLINGCAT_DID)] = httpx.ConnectError("no route")
    routes[feed_url(BELLINGCAT_DID, base=xrpc.FALLBACK_APPVIEW)] = httpx.ConnectError("no route")
    s = watched.pull("ship-story", since_seconds=7 * 86400)
    assert any("ConnectError" in e for e in s.errors)
    assert s.accounts_pulled == 1
    assert CMP_POST in {r[0] for r in watched.conn.execute("SELECT uri FROM bsky_posts")}


def test_auth_required_uses_research_session_from_env(data_dir, routes, monkeypatch):
    seen_headers = []
    routes[search_url(TERM_WAR)] = json_response(fx("auth_missing.json"), status=401)
    routes[search_url(TERM_WAR, base=xrpc.DEFAULT_PDS)] = lambda req: (
        seen_headers.append(req.headers.get("authorization")),
        json_response(fx("search_almost_started_a_war.json")),
    )[1]
    logins = []

    def fake_login(pds, handle, password):
        logins.append((pds, handle, password))
        return "TOKEN"

    monkeypatch.setenv("BSKY_RESEARCH_HANDLE", "research.example.social")
    monkeypatch.setenv("BSKY_RESEARCH_APP_PASSWORD", "app-pass")
    mon = make_monitor(data_dir, routes, login=fake_login)
    mon.add_term(TERM_WAR, "s")
    s = mon.pull("s", since_seconds=7 * 86400)
    assert s.errors == [] and s.new_posts == 3
    assert logins == [(xrpc.DEFAULT_PDS, "research.example.social", "app-pass")]
    assert seen_headers == ["Bearer TOKEN"]
    # the token is never written to the evidence store
    for c in mon.conn.execute("SELECT headers_json, raw_path FROM captures"):
        assert "TOKEN" not in (c["headers_json"] or "")
        assert b"TOKEN" not in (data_dir / c["raw_path"]).read_bytes()
    assert [r[0] for r in mon.conn.execute("SELECT status FROM captures ORDER BY id")] == [401, 200]


def test_auth_required_without_session_is_an_error(data_dir, routes):
    routes[search_url(TERM_WAR)] = json_response(fx("auth_missing.json"), status=401)
    mon = make_monitor(data_dir, routes)
    mon.add_term(TERM_WAR, "s")
    s = mon.pull("s", since_seconds=7 * 86400)
    assert len(s.errors) == 1
    assert "AuthMissing" in s.errors[0] and "no research session configured" in s.errors[0]
    assert s.requests == 1


def test_unresolved_account_is_resolved_on_pull(data_dir, routes):
    key = xrpc.xrpc_url(xrpc.PUBLIC_APPVIEW, xrpc.RESOLVE_HANDLE, {"handle": "bellingcat.com"})
    saved = routes.pop(key)
    mon = make_monitor(data_dir, routes, now=NOW)
    a = mon.add_account("bellingcat.com", "s")
    assert a["did"] is None
    routes[key] = saved
    s = mon.pull("s", since_seconds=7 * 86400)
    assert s.accounts_pulled == 1 and s.new_posts == 2
    assert mon.watchlist()["s"]["accounts"][0]["did"] == BELLINGCAT_DID


def test_no_request_goes_out_while_a_write_is_open(watched):
    """A request can wait on the rate limiter and the network; an open write would lock
    the web app and the scheduled run out of the database for that long."""
    fetch = watched.fetcher.get
    open_writes = []

    def get(url, *args, **kwargs):
        open_writes.append(watched.conn.in_transaction)
        return fetch(url, *args, **kwargs)

    watched.fetcher.get = get
    watched.pull(None)
    watched.snapshot(days=7)
    assert len(open_writes) >= 3 and not any(open_writes)
