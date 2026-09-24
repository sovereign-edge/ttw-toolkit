import pytest
from ttw_bsky import xrpc

from ttw_core.testing import json_response

from .conftest import BOB_REPLY, CARA_ROOT, fx, url


def _stored_uris(mon):
    return [r[0] for r in mon.conn.execute("SELECT uri FROM bsky_posts ORDER BY created_at")]


def test_thread_stores_parents_post_and_replies(mon, data_dir):
    t = mon.thread(BOB_REPLY)
    assert t.root_uri == CARA_ROOT and t.posts_stored == 3 and t.requests == 1
    assert _stored_uris(mon) == [
        CARA_ROOT,
        BOB_REPLY,
        "at://did:plc:carak2p3q4r5s6t7u8v9w0x2/app.bsky.feed.post/3mw7ca2",
    ]
    reply = mon.conn.execute("SELECT * FROM bsky_posts WHERE uri = ?", (BOB_REPLY,)).fetchone()
    assert reply["reply_root"] == CARA_ROOT and reply["reply_parent"] == CARA_ROOT
    cap = mon.conn.execute("SELECT * FROM captures ORDER BY id DESC LIMIT 1").fetchone()
    assert cap["note"] == f"getPostThread {BOB_REPLY}"
    assert (data_dir / cap["raw_path"]).read_bytes() == fx("thread_bob_reply.json")
    # idempotent
    t2 = mon.thread(BOB_REPLY)
    assert t2.posts_stored == 3
    assert mon.conn.execute("SELECT COUNT(*) FROM bsky_posts").fetchone()[0] == 3
    assert mon.conn.execute("SELECT COUNT(*) FROM bsky_engagement").fetchone()[0] == 3


def test_thread_accepts_bsky_url_and_resolves_handle(mon, routes):
    routes[url(xrpc.RESOLVE_HANDLE, {"handle": "bob-watches-ships.example.social"})] = (
        json_response(b'{"did": "did:plc:b0bzk2p3q4r5s6t7u8v9w0x1"}')
    )
    t = mon.thread("https://bsky.app/profile/bob-watches-ships.example.social/post/3mw7bo1")
    assert t.root_uri == CARA_ROOT and t.requests == 2


def test_thread_errors_are_lookup_errors(mon, routes):
    with pytest.raises(ValueError):
        mon.thread("https://example.com/nope")
    with pytest.raises(LookupError):
        mon.thread("https://bsky.app/profile/unknown.example/post/3k")
    routes[url(xrpc.POST_THREAD, {"uri": BOB_REPLY, "depth": 100, "parentHeight": 100})] = (
        json_response(
            b'{"thread": {"$type": "app.bsky.feed.defs#notFoundPost", "uri": "x", "notFound": true}}'
        )
    )
    with pytest.raises(LookupError, match="notFoundPost"):
        mon.thread(BOB_REPLY)
