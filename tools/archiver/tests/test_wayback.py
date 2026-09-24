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


# SPN2 (authenticated) ------------------------------------------------------------

from ttw_core.testing import FakeSleep, json_response, make_fetcher  # noqa: E402

STORY = "https://site.test/story"
CREDS = ("AKIA-test", "secret-test")


def _spn2_fetcher(routes: dict):
    seen: list[tuple[str, str, bytes, dict]] = []
    base = make_fetcher({})

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.content, dict(request.headers)))
        key = (request.method, str(request.url))
        r = routes.get(key)
        if r is None:
            return httpx.Response(404, content=b"not found")
        return r(request) if callable(r) else r

    base.client = httpx.Client(transport=httpx.MockTransport(handler))
    return base, seen


def test_spn2_success_after_pending_polls():
    polls = iter(
        [
            fx("spn2_status_pending.json"),
            fx("spn2_status_pending.json"),
            fx("spn2_status_success.json"),
        ]
    )
    routes = {
        ("POST", wb.SPN2_URL): json_response(fx("spn2_submit.json")),
        ("GET", wb.SPN2_STATUS_URL + "spn2-a1b2c3d4"): lambda req: json_response(next(polls)),
    }
    f, seen = _spn2_fetcher(routes)
    sleep = FakeSleep()
    out = wb.save_page_now(f, STORY, credentials=CREDS, sleep=sleep)
    assert out.method == "spn2" and out.job_id == "spn2-a1b2c3d4" and out.polls == 3
    assert out.snapshot.timestamp == "20260924120500"
    assert out.snapshot.archived_at == "2026-09-24T12:05:00Z"
    assert out.snapshot.archive_url == f"https://web.archive.org/web/20260924120500/{STORY}"
    assert out.detail == "spn2: job spn2-a1b2c3d4 success"
    method, url, content, headers = seen[0]
    assert method == "POST" and url == wb.SPN2_URL
    assert content == b"url=https%3A%2F%2Fsite.test%2Fstory&capture_all=1"
    assert headers["authorization"] == "LOW AKIA-test:secret-test"
    assert headers["accept"] == "application/json"
    assert all("robots.txt" not in u for _, u, _, _ in seen)
    assert len(seen) == 4
    assert sleep.calls == [5.0, 7.5, 11.25]  # backoff between polls


def test_spn2_job_error_is_reported_with_message():
    routes = {
        ("POST", wb.SPN2_URL): json_response(fx("spn2_submit.json")),
        ("GET", wb.SPN2_STATUS_URL + "spn2-a1b2c3d4"): json_response(fx("spn2_status_error.json")),
    }
    f, _ = _spn2_fetcher(routes)
    out = wb.save_page_now(f, STORY, credentials=CREDS, sleep=FakeSleep())
    assert out.snapshot is None and out.polls == 1
    assert out.detail.startswith(
        "spn2: job spn2-a1b2c3d4 error: This URL has been already captured"
    )


def test_spn2_gives_up_after_max_polls():
    routes = {
        ("POST", wb.SPN2_URL): json_response(fx("spn2_submit.json")),
        ("GET", wb.SPN2_STATUS_URL + "spn2-a1b2c3d4"): json_response(
            fx("spn2_status_pending.json")
        ),
    }
    f, seen = _spn2_fetcher(routes)
    sleep = FakeSleep()
    out = wb.save_page_now(f, STORY, credentials=CREDS, sleep=sleep)
    assert out.snapshot is None and out.polls == wb.SPN2_MAX_POLLS == 20
    assert out.detail == "spn2: job spn2-a1b2c3d4 still pending after 20 polls; check later"
    assert len(seen) == 21 and max(sleep.calls) == wb.SPN2_MAX_WAIT


def test_spn2_submission_rejected():
    routes = {("POST", wb.SPN2_URL): json_response(fx("spn2_submit_error.json"), status=401)}
    f, _ = _spn2_fetcher(routes)
    out = wb.save_page_now(f, STORY, credentials=CREDS, sleep=FakeSleep())
    assert out.snapshot is None and out.job_id is None
    assert (
        out.detail
        == "spn2: submission failed (HTTP 401) You need to be logged in to use Save Page Now."
    )
    assert out.result.status == 401


def test_spn2_network_failure_recorded_not_retried():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("no route")

    f = make_fetcher({})
    f.client = httpx.Client(transport=httpx.MockTransport(handler))
    out = wb.save_page_now(f, STORY, credentials=CREDS, sleep=FakeSleep())
    assert out.snapshot is None and out.result.status is None
    assert out.detail.startswith("spn2: ConnectError") and len(calls) == 1


def test_credentials_from_environment(monkeypatch):
    monkeypatch.delenv("WAYBACK_ACCESS_KEY", raising=False)
    monkeypatch.delenv("WAYBACK_SECRET_KEY", raising=False)
    assert wb.spn2_credentials() is None
    monkeypatch.setenv("WAYBACK_ACCESS_KEY", "a")
    assert wb.spn2_credentials() is None  # both keys are required
    monkeypatch.setenv("WAYBACK_SECRET_KEY", "b")
    assert wb.spn2_credentials() == ("a", "b")


def test_anonymous_fallback_without_keys(monkeypatch):
    monkeypatch.delenv("WAYBACK_ACCESS_KEY", raising=False)
    monkeypatch.delenv("WAYBACK_SECRET_KEY", raising=False)
    routes = {
        f"https://web.archive.org/save/{STORY}": httpx.Response(
            200, content=b"", headers={"content-location": f"/web/20260923120500/{STORY}"}
        )
    }
    out = wb.save_page_now(make_fetcher(routes), STORY)
    assert out.method == "anonymous" and out.detail == "anonymous: saved"
    assert out.snapshot.timestamp == "20260923120500"
