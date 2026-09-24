import json

import pytest
from ttw_bsky import xrpc

from .conftest import BOB_REPLY, CARA_ROOT, fx


def test_xrpc_url_encodes_query_and_drops_none():
    u = xrpc.xrpc_url(
        xrpc.PUBLIC_APPVIEW,
        xrpc.SEARCH_POSTS,
        {"q": '"AI" "Chinese ship"', "limit": 100, "since": None},
    )
    assert u == (
        "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts"
        "?q=%22AI%22%20%22Chinese%20ship%22&limit=100"
    )
    assert xrpc.method_of(u) == "app.bsky.feed.searchPosts"
    multi = xrpc.xrpc_url("https://x/xrpc", xrpc.GET_POSTS, {"uris": ["at://a/b/c", "at://d/e/f"]})
    assert multi.endswith("getPosts?uris=at%3A%2F%2Fa%2Fb%2Fc&uris=at%3A%2F%2Fd%2Fe%2Ff")


def test_parse_post_ref_accepts_uri_and_url():
    assert xrpc.parse_post_ref(BOB_REPLY) == ("did:plc:b0bzk2p3q4r5s6t7u8v9w0x1", "3mw7bo1")
    assert xrpc.parse_post_ref("https://bsky.app/profile/bellingcat.com/post/3mw742xvqas2v") == (
        "bellingcat.com",
        "3mw742xvqas2v",
    )
    assert xrpc.parse_post_ref(" https://bsky.app/profile/did:plc:abc/post/3k?x=1 ") == (
        "did:plc:abc",
        "3k",
    )
    with pytest.raises(ValueError):
        xrpc.parse_post_ref("at://did:plc:abc/app.bsky.feed.like/3k")
    with pytest.raises(ValueError):
        xrpc.parse_post_ref("https://example.com/post/3k")
    assert xrpc.post_uri("did:plc:abc", "3k") == "at://did:plc:abc/app.bsky.feed.post/3k"
    assert xrpc.post_url("bellingcat.com", BOB_REPLY) == (
        "https://bsky.app/profile/bellingcat.com/post/3mw7bo1"
    )


def test_flatten_post_and_engagement():
    data = json.loads(fx("search_almost_started_a_war.json"))
    reply = [p for p in data["posts"] if p["uri"] == BOB_REPLY][0]
    f = xrpc.flatten_post(reply)
    assert f["author_handle"] == "bob-watches-ships.example.social"
    assert f["created_at"] == "2026-09-21T19:05:41Z" and f["lang"] == "en"
    assert f["reply_root"] == CARA_ROOT and f["reply_parent"] == CARA_ROOT
    assert f["embed_json"] is None
    assert json.loads(f["raw_json"]) == reply
    assert xrpc.engagement_of(reply) == {"likes": 4, "reposts": 0, "replies": 1, "quotes": 0}
    with_embed = [p for p in data["posts"] if p["author"]["handle"] == "bellingcat.com"][0]
    assert "gizmodo.com" in xrpc.flatten_post(with_embed)["embed_json"]


def test_thread_posts_walks_parents_then_replies():
    uris = [p["uri"] for p in xrpc.thread_posts(json.loads(fx("thread_bob_reply.json")))]
    assert uris[0] == CARA_ROOT and uris[1] == BOB_REPLY and len(uris) == 3


def test_plain_text_extraction_covers_all_shapes():
    assert "bellingcat.com  2026-09-22T09:15:07Z" in xrpc.plain_text(
        json.loads(fx("search_ai_chinese_ship.json"))
    )
    assert "likes=65" in xrpc.plain_text(json.loads(fx("feed_bellingcat.json")))
    assert xrpc.plain_text(json.loads(fx("thread_bob_reply.json"))).count("\n\n") >= 2
    assert xrpc.plain_text(json.loads(fx("resolve_bellingcat.json"))).startswith("did:plc:")
    assert xrpc.plain_text({"unexpected": 1}) == ""


def test_query_matching():
    assert xrpc.query_tokens('"AI" "Chinese ship" nuclear') == ["ai", "chinese ship", "nuclear"]
    assert xrpc.matches_query("An AI report about a Chinese SHIP", '"AI" "Chinese ship"')
    assert not xrpc.matches_query("An AI report about a ship from China", '"AI" "Chinese ship"')
    assert xrpc.matches_query("the ai hotline", '"AI hotline" from:someone')
    assert not xrpc.matches_query("anything", "from:someone")


def test_edge_refusal_detection():
    assert xrpc.is_edge_refusal(403, "text/html")
    assert xrpc.is_edge_refusal(401, None)
    assert not xrpc.is_edge_refusal(403, "application/json; charset=utf-8")
    assert not xrpc.is_edge_refusal(200, "text/html")
