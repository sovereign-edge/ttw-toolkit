from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from ttw_archiver.core import Archiver

from ttw_core import store
from ttw_core.testing import html_response, json_response, make_fetcher

FIXTURES = Path(__file__).parent / "fixtures"
SITE = "https://site.test"
STORY = f"{SITE}/story"
ROBOTS_ALLOW = b"User-agent: *\nDisallow: /private/\n"
NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


@pytest.fixture
def routes() -> dict:
    return {
        f"{SITE}/robots.txt": httpx.Response(200, content=ROBOTS_ALLOW),
        STORY: html_response(fx("article_v1.html")),
        "https://archive.org/wayback/available?url=https%3A%2F%2Fsite.test%2Fstory&timestamp=19960101000000": json_response(
            fx("wayback_available.json")
        ),
        f"https://web.archive.org/save/{STORY}": httpx.Response(
            200,
            content=b"<html>archived</html>",
            headers={
                "content-location": f"/web/20260923120500/{STORY}",
                "content-type": "text/html",
            },
        ),
    }


@pytest.fixture
def arch(data_dir, routes) -> Archiver:
    conn = store.connect(data_dir / "ttw.db")
    a = Archiver(
        conn=conn, fetcher=make_fetcher(routes, now=lambda: NOW), data_dir=data_dir, now=NOW
    )
    yield a
    conn.close()
