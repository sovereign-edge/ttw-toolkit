from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ttw_reddit.client import FixtureClient, RequestCounter
from ttw_reddit.core import RedditCollector

from ttw_core import store

FIXTURES = Path(__file__).parent / "fixtures" / "reddit"
NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)
QUERY = '"AI" "Chinese ship" CNN'
SUBS = [
    "r/CredibleDefense",
    "r/LessCredibleDefence",
    "r/geopolitics",
    "r/OSINT",
    "r/worldnews",
    "r/technology",
]
CD = "1nkq7xa"  # r/CredibleDefense thread, two snapshots, 23 then 28 comments
GEO = "1nkt9c2"  # r/geopolitics self post, one snapshot, 23 comments
WN = "1nkn8ab"  # r/worldnews, highest score, two snapshots


class Clock:
    """A settable clock so tests can advance time between snapshots."""

    def __init__(self, start: datetime = NOW) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    for var in ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USER_AGENT"):
        monkeypatch.delenv(var, raising=False)
    return d


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(clock) -> FixtureClient:
    return FixtureClient(FIXTURES, counter=RequestCounter(500), now=clock)


@pytest.fixture
def rc(data_dir, client, clock) -> RedditCollector:
    conn = store.connect(data_dir / "ttw.db")
    collector = RedditCollector(conn=conn, client=client, data_dir=data_dir, now=clock)
    yield collector
    conn.close()
