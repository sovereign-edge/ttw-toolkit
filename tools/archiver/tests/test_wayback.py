import httpx
from ttw_archiver import wayback as wb

from ttw_core.fetch import FetchResult

from .conftest import fx


def _result(headers, final_url="https://web.archive.org/save/https://x.test/a", status=200):
    return FetchResult(
        requested_url="https://web.archive.org/save/https://x.test/a",
        final_url=final_url,
        status=status,
        headers=headers,
        body=b"",
        sha256="0" * 64,
        captured_at="2026-09-23T12:00:00Z",
    )


def test_parse_spn_content_location():
    snap = wb.parse_spn_response(
        _result([("content-location", "/web/20260923120500/https://x.test/a")])
    )
    assert snap.archive_url == "https://web.archive.org/web/20260923120500/https://x.test/a"
    assert snap.archived_at == "2026-09-23T12:05:00Z"
    assert snap.timestamp == "20260923120500"


def test_parse_spn_from_final_url_after_redirect():
    snap = wb.parse_spn_response(
        _result([], final_url="https://web.archive.org/web/20260923120500id_/https://x.test/a")
    )
    assert snap.timestamp == "20260923120500"
    assert snap.archive_url.startswith("https://web.archive.org/web/20260923120500")


def test_parse_spn_no_snapshot():
    assert wb.parse_spn_response(_result([("content-type", "text/html")])) is None


def test_parse_available():
    snap = wb.parse_available(fx("wayback_available.json"))
    assert snap.archived_at == "2026-09-18T15:03:02Z"
    assert "20260918150302" in snap.archive_url
    assert wb.parse_available(fx("wayback_none.json")) is None
    assert wb.parse_available(b"not json") is None


def test_earliest_uses_availability_api_without_robots(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "robots.txt" in str(request.url):
            return httpx.Response(200, content=b"User-agent: *\nDisallow: /\n")
        return httpx.Response(200, content=fx("wayback_available.json"))

    from ttw_core.fetch import Fetcher, RateLimiter

    f = Fetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        limiter=RateLimiter(sleep=lambda s: None, clock=lambda: 0.0),
        sleep=lambda s: None,
    )
    snap, _ = wb.earliest_snapshot(f, "https://site.test/story")
    assert snap is not None
    assert all("robots.txt" not in c for c in calls)
    assert calls[0].startswith(
        "https://archive.org/wayback/available?url=https%3A%2F%2Fsite.test%2Fstory"
    )
