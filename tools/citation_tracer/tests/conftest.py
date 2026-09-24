from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from ttw_cite.providers.base import OriginInfo
from ttw_cite.urls import normalise

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 9, 24, 12, 0, 0, tzinfo=UTC)

ORIGIN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
HEADLINE = "US military nearly boarded Chinese ship after AI chatbot produced false intelligence"
GIZMODO = (
    "https://gizmodo.com/almost-started-a-war-us-military-nearly-boarded-a-chinese-ship-"
    "based-on-bad-intel-from-ai-2000814290"
)
GIZMODO_HEADLINE = (
    "Almost Started a War: US Military Nearly Boarded a Chinese Ship Based on Bad Intel From AI"
)


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def origin_info(url: str = ORIGIN, headline: str = HEADLINE, oid: int = 1) -> OriginInfo:
    from ttw_cite.outlets import aliases_for, outlet_name

    return OriginInfo(
        id=oid,
        url=url,
        url_norm=normalise(url),
        outlet=outlet_name(url),
        aliases=aliases_for(url),
        headline=headline,
        entities=["Chinese ship", "US military", "Pentagon", "AI"],
    )


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    for var in ("BRAVE_SEARCH_KEY", "GOOGLE_CSE_KEY", "GOOGLE_CSE_CX", "NEWSAPI_KEY"):
        monkeypatch.delenv(var, raising=False)
    return d
