from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from ttw_watch.core import OfficialWatch

from ttw_core import store
from ttw_core.testing import html_response, make_fetcher

FIXTURES = Path(__file__).parent / "fixtures"
ZH = "https://zh.test"
EN = "https://en.test"
WH = "https://wh.test"
ZH_INDEX = f"{ZH}/fyrbt/jzhsl/"
EN_INDEX = f"{EN}/eng/xw/fyrbt/"
WH_FEED = f"{WH}/briefings-statements/feed/"
NOW = datetime(2026, 9, 24, 6, 0, 0, tzinfo=UTC)


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def xml_response(body: bytes, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=body, headers={"content-type": "application/rss+xml"})


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


@pytest.fixture
def routes() -> dict:
    return {
        ZH_INDEX: html_response(fx("mfa_zh_index_v1.html")),
        f"{ZH}/fyrbt/jzhsl/202609/t20260921_12027748.shtml": html_response(fx("mfa_zh_0921.html")),
        f"{ZH}/fyrbt/jzhsl/202609/t20260922_12028748.shtml": html_response(fx("mfa_zh_0922.html")),
        f"{ZH}/fyrbt/jzhsl/202609/t20260923_12029529.shtml": html_response(fx("mfa_zh_0923.html")),
        f"{ZH}/fyrbt/jzhsl/202609/t20260918_12025801.shtml": html_response(fx("mfa_zh_0918.html")),
        EN_INDEX: html_response(fx("mfa_en_index_v1.html")),
        f"{EN}/eng/xw/fyrbt/lxjzh/202609/t20260921_12027763.html": html_response(
            fx("mfa_en_0921.html")
        ),
        f"{EN}/eng/xw/fyrbt/lxjzh/202609/t20260922_12028767.html": html_response(
            fx("mfa_en_0922.html")
        ),
        f"{EN}/eng/xw/fyrbt/lxjzh/202609/t20260917_12024664.html": html_response(
            fx("mfa_en_0917.html")
        ),
        WH_FEED: xml_response(fx("wh_feed.xml")),
        f"{WH}/briefings-statements/2026/09/fact-sheet-notification-mechanism/": html_response(
            fx("wh_item_1.html")
        ),
        f"{WH}/briefings-statements/2026/09/statement-state-visit/": html_response(
            fx("wh_item_2.html")
        ),
    }


@pytest.fixture
def watch(data_dir, routes) -> OfficialWatch:
    conn = store.connect(data_dir / "ttw.db")
    w = OfficialWatch(
        conn=conn,
        fetcher=make_fetcher(routes, now=lambda: NOW),
        data_dir=data_dir,
        now=NOW,
        shipped_sources=FIXTURES / "sources.yaml",
    )
    yield w
    conn.close()
