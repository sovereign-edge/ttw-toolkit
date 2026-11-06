from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from ttw_bsky import xrpc
from ttw_bsky.core import BskyMonitor

from ttw_core import store
from ttw_core.testing import FakeSleep, json_response, make_fetcher

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)
SINCE_7D = "2026-09-16T12:00:00Z"
SINCE_24H = "2026-09-22T12:00:00Z"

BELLINGCAT_DID = "did:plc:sb54dpdfefflykmf5bcfvr7t"
CMP_DID = "did:plc:cmp7hx3wq2rj5lz6d4kfa2mp"
BC_POST = f"at://{BELLINGCAT_DID}/app.bsky.feed.post/3mw7bc1"
ALICE_POST = "at://did:plc:a1icexk2p3q4r5s6t7u8v9w0/app.bsky.feed.post/3mw7al1"
BOB_REPLY = "at://did:plc:b0bzk2p3q4r5s6t7u8v9w0x1/app.bsky.feed.post/3mw7bo1"
CARA_ROOT = "at://did:plc:carak2p3q4r5s6t7u8v9w0x2/app.bsky.feed.post/3mw7ca0"
CMP_POST = f"at://{CMP_DID}/app.bsky.feed.post/3mw7cmp1"

TERM_WAR = '"almost started a war"'
TERM_SHIP = '"AI" "Chinese ship"'
TERM_HOTLINE = '"AI hotline"'


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def url(method: str, params: dict, base: str = xrpc.PUBLIC_APPVIEW) -> str:
    return xrpc.xrpc_url(base, method, params)


def search_url(
    query: str, since: str = SINCE_7D, base: str = xrpc.PUBLIC_APPVIEW, limit: int = 100, **extra
) -> str:
    params = {"q": query, "sort": "latest", "since": since, "limit": limit, **extra}
    return url(xrpc.SEARCH_POSTS, params, base)


def feed_url(actor: str, base: str = xrpc.PUBLIC_APPVIEW) -> str:
    return url(
        xrpc.AUTHOR_FEED, {"actor": actor, "limit": 100, "filter": "posts_with_replies"}, base
    )


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    monkeypatch.delenv("BSKY_RESEARCH_HANDLE", raising=False)
    monkeypatch.delenv("BSKY_RESEARCH_APP_PASSWORD", raising=False)
    monkeypatch.delenv("BSKY_APPVIEW", raising=False)
    monkeypatch.delenv("BSKY_PDS", raising=False)
    return d


@pytest.fixture
def routes() -> dict:
    return {
        url(xrpc.RESOLVE_HANDLE, {"handle": "bellingcat.com"}): json_response(
            fx("resolve_bellingcat.json")
        ),
        url(xrpc.RESOLVE_HANDLE, {"handle": "chinamediaproject.bsky.social"}): json_response(
            fx("resolve_chinamediaproject.json")
        ),
        search_url(TERM_WAR): json_response(fx("search_almost_started_a_war.json")),
        search_url(TERM_SHIP): json_response(fx("search_ai_chinese_ship.json")),
        search_url(TERM_HOTLINE): json_response(fx("search_empty.json")),
        search_url(TERM_WAR, SINCE_24H): json_response(fx("search_almost_started_a_war.json")),
        search_url(TERM_SHIP, SINCE_24H): json_response(fx("search_ai_chinese_ship.json")),
        search_url(TERM_HOTLINE, SINCE_24H): json_response(fx("search_empty.json")),
        feed_url(BELLINGCAT_DID): json_response(fx("feed_bellingcat.json")),
        feed_url(CMP_DID): json_response(fx("feed_chinamediaproject.json")),
        url(xrpc.POST_THREAD, {"uri": BOB_REPLY, "depth": 100, "parentHeight": 100}): json_response(
            fx("thread_bob_reply.json")
        ),
    }


def html_403() -> httpx.Response:
    return httpx.Response(403, content=fx("search_403.html"), headers={"content-type": "text/html"})


def make_monitor(data_dir: Path, routes: dict, now: datetime = NOW, **kw) -> BskyMonitor:
    conn = store.connect(data_dir / "ttw.db")
    kw.setdefault("sleep", FakeSleep())  # the edge backoff must not really wait in tests
    return BskyMonitor(
        conn=conn, fetcher=make_fetcher(routes, now=lambda: now), data_dir=data_dir, now=now, **kw
    )


@pytest.fixture
def mon(data_dir, routes) -> BskyMonitor:
    m = make_monitor(data_dir, routes)
    yield m
    m.conn.close()


@pytest.fixture
def watched(mon) -> BskyMonitor:
    mon.add_term(TERM_WAR, "ship-story")
    mon.add_term(TERM_SHIP, "ship-story")
    mon.add_term(TERM_HOTLINE, "ship-story")
    mon.add_account("bellingcat.com", "ship-story")
    mon.add_account("chinamediaproject.bsky.social", "ship-story")
    return mon
