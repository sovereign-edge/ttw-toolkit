from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from ttw_trace.core import Tracer
from ttw_trace.providers.gdelt import GdeltProvider, build_query, build_url

from ttw_core import store
from ttw_core.testing import FakeSleep, html_response, json_response, make_fetcher

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)

ORIGIN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
PICKUP_A = "https://pickup-a.test/ai-hallucination-almost-started-a-war"
PICKUP_B = "https://pickup-b.test/us-nearly-boarded-chinese-ship-report"
PICKUP_C = "https://pickup-c.test/2026-09/19/c_1310000001.htm"
PICKUP_TW = "https://pickup-tw.test/news/aipl/202609190012.aspx"
PICKUP_HK = "https://pickup-hk.test/article/3300001/ai-ship"
BLOCKED = "https://blocked.test/story/ai-ship"
PICKUP_D = "https://pickup-d.test/ai-hallucination-nearly-started-a-war"  # near-copy of A
PICKUP_E = "https://pickup-e.test/evening-business-digest"  # irrelevant, shares two entities

TERMS = ["Chinese ship nuclear", '"almost started a war"', "人工智能 中国船 核武器"]
LANGS = ["en", "zh", "zh-TW"]

ROBOTS_ALLOW = b"User-agent: *\nDisallow: /private/\n"


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def gdelt_url(term: str, sourcelang: str, days: int = 7) -> str:
    return build_url(build_query(term, sourcelang), days)


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    monkeypatch.delenv("NEWSAPI_KEY", raising=False)
    monkeypatch.delenv("MEDIACLOUD_KEY", raising=False)
    return d


@pytest.fixture
def routes() -> dict:
    r = {
        ORIGIN: html_response(fx("origin_cnn.html")),
        PICKUP_A: html_response(fx("pickup_a.html")),
        PICKUP_B: html_response(fx("pickup_b.html")),
        PICKUP_C: html_response(fx("pickup_c.html")),
        PICKUP_TW: html_response(fx("pickup_c.html")),
        BLOCKED: html_response(b"<h1>Access Denied</h1>", status=403),
        PICKUP_D: html_response(fx("pickup_d.html")),
        PICKUP_E: html_response(fx("pickup_e.html")),
        # GDELT: English terms answer with the English fixture, the Chinese term with the
        # Chinese one, and Latin terms sent to Chinese sources return nothing.
        gdelt_url(TERMS[0], "english"): json_response(fx("gdelt_artlist.json")),
        gdelt_url(TERMS[1], "english"): json_response(fx("gdelt_artlist.json")),
        gdelt_url(TERMS[0], "chinese"): json_response(b'{"articles": []}'),
        gdelt_url(TERMS[1], "chinese"): json_response(b""),
        gdelt_url(TERMS[2], "chinese"): json_response(fx("gdelt_artlist_zh.json")),
    }
    for host in (
        "www.cnn.com",
        "pickup-a.test",
        "pickup-b.test",
        "pickup-c.test",
        "pickup-tw.test",
        "pickup-hk.test",
        "blocked.test",
        "pickup-d.test",
        "pickup-e.test",
    ):
        r[f"https://{host}/robots.txt"] = httpx.Response(200, content=ROBOTS_ALLOW)
    return r


@pytest.fixture
def sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def fetcher(routes, sleep):
    return make_fetcher(routes, sleep=sleep, now=lambda: NOW)


@pytest.fixture
def tracer(data_dir, fetcher, sleep) -> Tracer:
    conn = store.connect(data_dir / "ttw.db")
    t = Tracer(
        conn=conn,
        fetcher=fetcher,
        data_dir=data_dir,
        now=NOW,
        providers=[GdeltProvider(fetcher, sleep=sleep)],
    )
    yield t
    conn.close()


@pytest.fixture
def case(tracer) -> object:
    return tracer.new_case(ORIGIN, "ai-ship")
