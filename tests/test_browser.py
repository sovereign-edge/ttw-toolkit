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
