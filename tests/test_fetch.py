from pathlib import Path

import httpx

from ttw_core.fetch import RateLimiter
from ttw_core.testing import FakeSleep, html_response, make_fetcher

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_rate_limiter_waits_per_host():
    t = {"now": 100.0}
    sleep = FakeSleep()
    rl = RateLimiter(default_interval=2.0, sleep=sleep, clock=lambda: t["now"])
    assert rl.wait("a.example") == 0.0
    assert rl.wait("b.example") == 0.0
    t["now"] += 0.5
    assert rl.wait("a.example") == 1.5
    assert sleep.calls == [1.5]


def test_get_captures_redirect_and_hash():
    routes = {
        "https://site.test/robots.txt": httpx.Response(
            200, content=fixture_bytes("robots_allow.txt")
        ),
        "https://site.test/old": httpx.Response(301, headers={"location": "https://site.test/new"}),
        "https://site.test/new": html_response(b"<html><body><p>hi</p></body></html>"),
    }
    f = make_fetcher(routes)
    r = f.get("https://site.test/old")
    assert r.ok and r.status == 200
    assert r.requested_url == "https://site.test/old"
    assert r.final_url == "https://site.test/new"
    assert r.history == [(301, "https://site.test/old")]
    assert len(r.sha256) == 64
    assert r.captured_at.endswith("Z")
    assert r.content_type.startswith("text/html")


def test_robots_disallow_refuses_without_fetching():
    hits = []

    def page(request):
        hits.append(str(request.url))
        return html_response(b"<html>secret</html>")

    routes = {
        "https://blocked.test/robots.txt": httpx.Response(
            200, content=fixture_bytes("robots_disallow_all.txt")
        ),
    }
    f = make_fetcher(routes)
    r = f.get("https://blocked.test/story")
    assert r.refused and r.blocked
    assert r.status is None
    assert "robots.txt" in r.reason
    assert hits == []


def test_robots_partial_disallow():
    routes = {
        "https://site.test/robots.txt": httpx.Response(
            200, content=fixture_bytes("robots_allow.txt")
        ),
        "https://site.test/private/x": html_response(b"x"),
        "https://site.test/public/x": html_response(b"x"),
    }
    f = make_fetcher(routes)
    assert f.get("https://site.test/private/x").refused
    assert f.get("https://site.test/public/x").ok


def test_missing_robots_means_allowed():
    routes = {"https://site.test/page": html_response(b"<p>ok</p>")}
    f = make_fetcher(routes)
    assert f.get("https://site.test/page").ok


def test_403_is_returned_not_raised():
    routes = {
        "https://site.test/robots.txt": httpx.Response(404),
        "https://site.test/page": html_response(b"<h1>Access denied</h1>", status=403),
    }
    r = make_fetcher(routes).get("https://site.test/page")
    assert r.status == 403 and r.blocked and not r.refused
    assert "403" in r.reason
    assert r.body == b"<h1>Access denied</h1>"


def test_retries_then_gives_up_on_503():
    sleep = FakeSleep()
    routes = {"https://site.test/page": httpx.Response(503, content=b"busy")}
    f = make_fetcher(routes, sleep)
    r = f.get("https://site.test/page")
    assert r.status == 503
    assert r.error == "HTTP 503"
    assert any(c > 0 for c in sleep.calls)


def test_network_error_after_retries():
    routes = {"https://site.test/page": httpx.ConnectError("boom")}
    r = make_fetcher(routes).get("https://site.test/page")
    assert r.status is None and not r.refused
    assert "ConnectError" in r.error
    assert r.reason == "network error after retries"


def test_retries_can_be_disabled_per_call():
    hits = []

    def slow_down(request):
        hits.append(1)
        return httpx.Response(429, content=b"slow down")

    routes = {
        "https://site.test/robots.txt": httpx.Response(404),
        "https://site.test/page": slow_down,
    }
    r = make_fetcher(routes).get("https://site.test/page", retries=0)
    assert r.status == 429
    assert len(hits) == 1
