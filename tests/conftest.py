from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ttw_core import store
from ttw_core.fetch import Fetcher, RateLimiter

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


@pytest.fixture
def conn(data_dir):
    c = store.connect(data_dir / "ttw.db")
    store.migrate(c)
    yield c
    c.close()


class FakeSleep:
    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def make_fetcher(
    routes: dict[str, httpx.Response | Exception], sleep: FakeSleep | None = None
) -> Fetcher:
    """Build a Fetcher whose transport answers from a URL -> Response map. No network."""
    sleep = sleep or FakeSleep()

    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url)
        if key in routes:
            r = routes[key]
            if isinstance(r, Exception):
                raise r
            return r
        return httpx.Response(404, content=b"not found")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    limiter = RateLimiter(sleep=sleep, clock=lambda: 0.0)
    return Fetcher(client=client, limiter=limiter, sleep=sleep, retries=1, backoff=0.1)


def html_response(
    body: bytes, status: int = 200, url: str | None = None, **headers
) -> httpx.Response:
    h = {"content-type": "text/html; charset=utf-8", **headers}
    return httpx.Response(status, content=body, headers=h)
