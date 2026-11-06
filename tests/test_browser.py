"""Offline tests for ttw_core.browser: a fake engine renders nothing and no network is touched."""

from __future__ import annotations

import httpx
import pytest

from ttw_core import USER_AGENT, browser
from ttw_core.browser import BrowserFetcher, RawRender, RenderOptions
from ttw_core.store import sha256_hex
from ttw_core.testing import FakeSleep, make_fetcher

SITE = "https://site.test"
ROBOTS = b"User-agent: *\nDisallow: /private/\n"
HTML = "<html><body><article><p>Rendered by scripts.</p></article></body></html>"


class FakeEngine:
    def __init__(self, status: int = 200, raise_exc: Exception | None = None) -> None:
        self.calls: list[tuple[str, RenderOptions]] = []
        self.status = status
        self.raise_exc = raise_exc

    def __call__(self, url: str, opts: RenderOptions) -> RawRender:
        self.calls.append((url, opts))
        if self.raise_exc is not None:
            raise self.raise_exc
        return RawRender(
            final_url=url + "?rendered",
            status=self.status,
            headers=[("content-type", "text/html; charset=utf-8"), ("server", "fake")],
            html=HTML,
            screenshot=b"\x89PNG fake",
            engine="chrome 157 (fake)",
            history=[(301, url)],
        )


@pytest.fixture
def sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def fetcher(sleep):
    return make_fetcher({f"{SITE}/robots.txt": httpx.Response(200, content=ROBOTS)}, sleep=sleep)


def test_registrable_domain_and_same_site():
    assert browser.registrable_domain("www.example.com") == "example.com"
    assert browser.registrable_domain("example.com") == "example.com"
    assert browser.registrable_domain("localhost") == "localhost"
    assert browser.same_site("https://cdn.example.com/a.js", "example.com")
    assert not browser.same_site("https://tracker.test/pixel.gif", "example.com")
    assert browser.same_site("data:text/plain,hi", "example.com")


def test_resolve_channel_env_override(monkeypatch):
    monkeypatch.setenv("TTW_BROWSER", "chromium")
    assert browser.resolve_channel() == "chromium"
    assert browser.resolve_channel("msedge") == "msedge"


def test_availability_reports_kill_switch(monkeypatch):
    monkeypatch.setenv("TTW_BROWSER_DISABLED", "1")
    a = browser.availability()
    assert not a.ok and "TTW_BROWSER_DISABLED" in a.detail and str(a).startswith("not available")


def test_render_stores_dom_hash_headers_history_and_screenshot(fetcher):
    engine = FakeEngine()
    bf = BrowserFetcher(engine=engine, fetcher=fetcher)
    r = bf.render(f"{SITE}/story")
    assert r.ok and not r.blocked and r.status == 200
    assert r.final_url == f"{SITE}/story?rendered"
    assert r.body == HTML.encode("utf-8") and r.sha256 == sha256_hex(r.body)
    assert r.screenshot == b"\x89PNG fake" and r.engine == "chrome 157 (fake)"
    assert r.history == [(301, f"{SITE}/story")] and ("server", "fake") in r.headers
    assert r.content_type.startswith("text/html")
    assert r.captured_at.endswith("Z")
    url, opts = engine.calls[0]
    assert opts.user_agent_suffix == USER_AGENT  # the browser identifies itself
    assert opts.screenshot is True and opts.timeout == browser.DEFAULT_TIMEOUT


def test_render_honours_robots_without_launching(fetcher):
    engine = FakeEngine()
    r = BrowserFetcher(engine=engine, fetcher=fetcher).render(f"{SITE}/private/x")
    assert r.refused and r.blocked and not r.ok and engine.calls == []
    assert "robots.txt" in (r.reason or "") and r.body == b""


def test_render_shares_the_rate_limiter(fetcher, sleep):
    engine = FakeEngine()
    bf = BrowserFetcher(engine=engine, fetcher=fetcher)
    bf.render(f"{SITE}/a")
    bf.render(f"{SITE}/b")
    assert len(engine.calls) == 2
    assert sleep.calls and all(s > 0 for s in sleep.calls)


def test_site_refusal_is_a_refusal_not_a_capture(fetcher):
    r = BrowserFetcher(engine=FakeEngine(status=403), fetcher=fetcher).render(f"{SITE}/story")
    assert r.blocked and not r.ok and r.status == 403 and "403" in (r.reason or "")
    assert r.body  # the refusal page is still evidence


def test_engine_failure_is_recorded_not_raised(fetcher):
    bf = BrowserFetcher(engine=FakeEngine(raise_exc=RuntimeError("no browser")), fetcher=fetcher)
    r = bf.render(f"{SITE}/story")
    assert not r.ok and r.status is None and r.error == "RuntimeError: no browser"
    assert r.reason == "browser engine failed" and r.body == b""


def test_kill_switch_stops_the_engine(fetcher, monkeypatch):
    monkeypatch.setenv("TTW_BROWSER_DISABLED", "true")
    engine = FakeEngine()
    r = BrowserFetcher(engine=engine, fetcher=fetcher).render(f"{SITE}/story")
    assert engine.calls == [] and not r.ok and "TTW_BROWSER_DISABLED" in (r.error or "")


def test_options_follow_env_and_arguments(fetcher, monkeypatch):
    monkeypatch.setenv("TTW_BROWSER_BLOCK_THIRD_PARTY", "1")
    monkeypatch.setenv("TTW_BROWSER", "msedge")
    bf = BrowserFetcher(engine=FakeEngine(), fetcher=fetcher, timeout=5)
    opts = bf.options(screenshot=False)
    assert opts.block_third_party and opts.channel == "msedge" and opts.timeout == 5
    assert opts.screenshot is False
    assert (
        BrowserFetcher(engine=FakeEngine(), fetcher=fetcher, block_third_party=False)
        .options()
        .block_third_party
        is False
    )


class ScriptedEngine:
    """Returns whatever RawRender it was given, or raises what it was given."""

    def __init__(self, raw=None, exc: Exception | None = None) -> None:
        self.raw, self.exc, self.calls = raw, exc, []

    def __call__(self, url: str, opts: RenderOptions) -> RawRender:
        self.calls.append(url)
        if self.exc is not None:
            raise self.exc
        return self.raw


def test_only_web_addresses_reach_the_browser(fetcher):
    engine = FakeEngine()
    bf = BrowserFetcher(engine=engine, fetcher=fetcher)
    for url in ("file:///etc/hosts", "chrome://version", "view-source:https://site.test/", "ftp://site.test/x"):
        r = bf.render(url)
        assert not r.ok and r.body == b"" and r.error == "only http and https addresses are rendered", url
    assert engine.calls == []


def test_half_a_surrogate_pair_in_the_dom_does_not_sink_the_capture(fetcher):
    raw = RawRender(final_url=f"{SITE}/story", status=200, headers=[], html="<p>cut mid-emoji \ud83d</p>", engine="fake 1")
    r = BrowserFetcher(engine=ScriptedEngine(raw), fetcher=fetcher).render(f"{SITE}/story")
    assert r.ok and r.body == b"<p>cut mid-emoji ?</p>" and r.sha256 == sha256_hex(r.body)


def test_headers_stored_with_a_rendered_dom_describe_the_dom(fetcher):
    served = [
        ("Content-Type", "text/html; charset=GB2312"),
        ("Content-Length", "5120"),
        ("Content-Encoding", "gzip"),
        ("ETag", '"abc"'),
        ("Server", "nginx"),
        ("Date", "Thu, 05 Nov 2026 09:00:00 GMT"),
    ]
    raw = RawRender(final_url=f"{SITE}/story", status=200, headers=served, html="<p>中文</p>", engine="chrome 157")
    r = BrowserFetcher(engine=ScriptedEngine(raw), fetcher=fetcher).render(f"{SITE}/story")
    assert dict(r.headers) == {
        "x-ttw-original-content-type": "text/html; charset=GB2312",
        "x-ttw-original-content-length": "5120",
        "x-ttw-original-content-encoding": "gzip",
        "x-ttw-original-etag": '"abc"',
        "Server": "nginx",
        "Date": "Thu, 05 Nov 2026 09:00:00 GMT",
        "content-type": "text/html; charset=utf-8",
        "x-ttw-rendered-dom": "chrome 157",
    }
    assert r.body.decode("utf-8") == "<p>中文</p>"


def test_a_failed_screenshot_is_a_warning_beside_a_good_capture(fetcher):
    raw = RawRender(
        final_url=f"{SITE}/story", status=200, headers=[], html=HTML, engine="chrome 157",
        warning="screenshot failed: Timeout 45000ms exceeded.",
    )
    r = BrowserFetcher(engine=ScriptedEngine(raw), fetcher=fetcher).render(f"{SITE}/story")
    assert r.ok and r.error is None and r.screenshot is None
    assert r.warning == "screenshot failed: Timeout 45000ms exceeded."


def test_a_browser_that_cannot_run_is_told_apart_from_a_capture_that_failed(fetcher, monkeypatch):
    stuck = BrowserFetcher(engine=ScriptedEngine(exc=browser.BrowserUnavailable("chrome did not start")), fetcher=fetcher)
    r = stuck.render(f"{SITE}/story")
    assert r.unavailable and not r.ok and r.error == "browser unavailable: chrome did not start"
    failed = BrowserFetcher(engine=ScriptedEngine(exc=RuntimeError("net::ERR_NAME_NOT_RESOLVED")), fetcher=fetcher)
    r = failed.render(f"{SITE}/story")
    assert not r.unavailable and r.error == "RuntimeError: net::ERR_NAME_NOT_RESOLVED"
    # require() is the one check a loop makes before it starts
    BrowserFetcher(engine=FakeEngine(), fetcher=fetcher).require()
    monkeypatch.setenv("TTW_BROWSER_DISABLED", "1")
    with pytest.raises(browser.BrowserUnavailable, match="TTW_BROWSER_DISABLED"):
        BrowserFetcher(engine=FakeEngine(), fetcher=fetcher).require()
    assert BrowserFetcher(engine=FakeEngine(), fetcher=fetcher).render(f"{SITE}/story").unavailable
