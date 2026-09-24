from ttw_bsky import xrpc

from .conftest import BELLINGCAT_DID, CMP_DID, TERM_SHIP, TERM_WAR, url


def test_add_term_is_idempotent_and_grouped_by_set(mon):
    t1 = mon.add_term(TERM_WAR, "ship-story")
    t2 = mon.add_term(TERM_WAR, "ship-story")
    t3 = mon.add_term(TERM_WAR, "other")
    assert t1["id"] == t2["id"] and t3["id"] != t1["id"]
    assert t1["created_at"] == "2026-09-23T12:00:00Z"
    assert mon.conn.execute("SELECT COUNT(*) FROM bsky_watch_terms").fetchone()[0] == 2
    assert mon.sets() == ["other", "ship-story"]


def test_add_account_resolves_did_once_and_captures_the_lookup(mon, data_dir):
    a1 = mon.add_account("@Bellingcat.com", "ship-story")
    assert a1["handle"] == "bellingcat.com" and a1["did"] == BELLINGCAT_DID
    a2 = mon.add_account("bellingcat.com", "ship-story")
    assert a2["id"] == a1["id"]
    caps = mon.conn.execute("SELECT * FROM captures WHERE tool = 'bsky-monitor'").fetchall()
    assert len(caps) == 1  # the second add did not look the handle up again
    cap = caps[0]
    assert cap["requested_url"] == url(xrpc.RESOLVE_HANDLE, {"handle": "bellingcat.com"})
    assert cap["status"] == 200 and cap["captured_at"] == "2026-09-23T12:00:00Z"
    assert cap["raw_path"].startswith("raw/bsky-monitor/2026/09/23/") and cap["raw_path"].endswith(
        ".json"
    )
    assert (data_dir / cap["raw_path"]).read_bytes().startswith(b'{"did"')
    assert (data_dir / cap["text_path"]).read_text() == BELLINGCAT_DID
    assert cap["note"] == "resolveHandle bellingcat.com"


def test_add_account_without_resolution_stores_null_did(mon, routes):
    routes.pop(url(xrpc.RESOLVE_HANDLE, {"handle": "chinamediaproject.bsky.social"}))
    a = mon.add_account("chinamediaproject.bsky.social", "ship-story")
    assert a["did"] is None
    # once the lookup works, a repeated add fills the did in without a new row
    routes[url(xrpc.RESOLVE_HANDLE, {"handle": "chinamediaproject.bsky.social"})] = __import__(
        "ttw_core.testing", fromlist=["json_response"]
    ).json_response(b'{"did": "%s"}' % CMP_DID.encode())
    b = mon.add_account("chinamediaproject.bsky.social", "ship-story")
    assert b["id"] == a["id"] and b["did"] == CMP_DID


def test_add_account_accepts_a_did(mon):
    a = mon.add_account(CMP_DID, "x")
    assert a["did"] == CMP_DID and a["handle"] == CMP_DID
    assert mon.conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0] == 0


def test_watchlist_and_removal(watched):
    wl = watched.watchlist()
    assert list(wl) == ["ship-story"]
    assert [t["query"] for t in wl["ship-story"]["terms"]][:2] == [TERM_WAR, TERM_SHIP]
    assert [a["handle"] for a in wl["ship-story"]["accounts"]] == [
        "bellingcat.com",
        "chinamediaproject.bsky.social",
    ]
    watched.remove_term(wl["ship-story"]["terms"][0]["id"])
    watched.remove_account(wl["ship-story"]["accounts"][0]["id"])
    wl = watched.watchlist()
    assert len(wl["ship-story"]["terms"]) == 2 and len(wl["ship-story"]["accounts"]) == 1
