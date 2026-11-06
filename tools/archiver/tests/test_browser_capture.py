"""Browser captures through the archiver, with a fake engine: nothing is launched."""

from __future__ import annotations

import json

import pytest
from ttw_archiver import core as archiver_core
from ttw_archiver.core import Archiver

from ttw_core import store
from ttw_core.browser import Availability, BrowserFetcher, RawRender
from ttw_core.testing import html_response, make_fetcher

from .conftest import NOW, SITE, STORY

RENDERED = (
    "<html><head><title>Rendered</title></head><body><article>"
    + "<p>This paragraph only exists after the page's scripts ran. </p>" * 12
    + "</article></body></html>"
)
APP_SHELL = b"<html><head><title>App</title></head><body><div id='app'></div><script src='/a.js'></script></body></html>"


class FakeEngine:
    def __init__(self, status: int = 200, exc: Exception | None = None) -> None:
        self.calls = []
        self.status = status
        self.exc = exc

    def __call__(self, url, opts):
        self.calls.append(url)
        if self.exc is not None:
            raise self.exc
        return RawRender(
            final_url=url,
            status=self.status,
            headers=[("content-type", "text/html; charset=utf-8")],
            html=RENDERED if self.status == 200 else "<html><body>Access denied</body></html>",
            screenshot=b"\x89PNG\r\n\x1a\nfake" if self.status == 200 else None,
            engine="chrome 157.0 (fake)",
        )


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def barch(data_dir, routes, engine) -> Archiver:
    conn = store.connect(data_dir / "ttw.db")
    fetcher = make_fetcher(routes, now=lambda: NOW)
    a = Archiver(
        conn=conn,
        fetcher=fetcher,
        data_dir=data_dir,
        now=NOW,
        browser=BrowserFetcher(engine=engine, fetcher=fetcher, now=lambda: NOW),
    )
    yield a
    conn.close()


def test_browser_capture_stores_dom_and_linked_screenshot(barch, engine, data_dir):
    tracked = barch.track(STORY, label="js")
    o = barch.capture(tracked, browser=True)
    assert o.kind == "browser" and o.fetched and o.status == 200
    assert o.note == "browser: chrome 157.0 (fake)"
    assert o.text_chars and o.text_chars > 200
    assert o.screenshot_capture_id and o.screenshot_capture_id == o.capture_id + 1
    caps = barch.captures_for(tracked["id"])
    assert [c["kind"] for c in caps] == ["browser", "screenshot"]
    dom, shot = caps
    assert dom["raw_path"].endswith(".html") and dom["text_path"] and dom["lang"] == "en"
    assert (data_dir / dom["raw_path"]).read_bytes() == RENDERED.encode("utf-8")
    assert shot["raw_path"].endswith(".png") and shot["text_path"] is None
    assert (data_dir / shot["raw_path"]).read_bytes().startswith(b"\x89PNG")
    assert shot["parent_capture_id"] == dom["id"] and shot["status"] is None
    assert shot["note"].startswith(f"screenshot of capture {dom['id']}")
    assert dom["warc_path"] and shot["warc_path"]  # both in the evidence chain
    assert engine.calls == [STORY]
    assert barch.resolve(STORY)["last_capture_at"] == dom["captured_at"]


def test_tracked_browser_flag_drives_scheduled_runs(barch, engine):
    barch.track(STORY, every="6h", browser=True)
    assert barch.resolve(STORY)["browser"] == 1
    outcomes = barch.run()
    assert [o.kind for o in outcomes] == ["browser"] and engine.calls == [STORY]
    # browser=None follows the flag; False forces a plain fetch; the flag can be cleared
    assert barch.capture(STORY).kind == "browser"
    plain = barch.capture(STORY, browser=False)
    assert plain.kind == "fetch" and plain.changed is True  # server HTML differs from the DOM
    barch.track(STORY, browser=False)
    assert barch.resolve(STORY)["browser"] == 0 and barch.capture(STORY).kind == "fetch"


def test_add_with_browser_renders_and_remembers(barch, engine):
    tracked, outcome, _ = barch.add(STORY, label="js", browser=True)
    assert outcome.kind == "browser" and tracked["browser"] == 1
    # add again without the flag leaves the setting alone
    tracked2, outcome2, _ = barch.add(STORY)
    assert tracked2["browser"] == 1 and outcome2.kind == "browser"
    assert len(engine.calls) == 2


def test_browser_capture_honours_robots_and_records_refusals(barch, engine, routes):
    private = f"{SITE}/private/doc"
    o = barch.capture(barch.track(private), browser=True)
    assert o.kind == "refusal" and "robots.txt" in o.note and "(browser)" in o.note
    assert o.instruction and "ttw-archive import" in o.instruction
    assert engine.calls == []  # a robots disallow never launches the browser


def test_site_refusal_in_browser_is_a_refusal_with_body(data_dir, routes):
    conn = store.connect(data_dir / "ttw.db")
    fetcher = make_fetcher(routes, now=lambda: NOW)
    engine = FakeEngine(status=403)
    a = Archiver(
        conn=conn,
        fetcher=fetcher,
        data_dir=data_dir,
        now=NOW,
        browser=BrowserFetcher(engine=engine, fetcher=fetcher, now=lambda: NOW),
    )
    o = a.capture(a.track(STORY), browser=True)
    assert o.kind == "refusal" and o.status == 403 and "403" in o.note
    caps = a.captures_for(1)
    assert len(caps) == 1 and caps[0]["text_path"] is None  # no screenshot of a block page
    assert (
        data_dir / caps[0]["raw_path"]
    ).read_bytes() == b"<html><body>Access denied</body></html>"
    conn.close()


def test_engine_failure_is_an_error_capture(data_dir, routes):
    conn = store.connect(data_dir / "ttw.db")
    fetcher = make_fetcher(routes, now=lambda: NOW)
    engine = FakeEngine(exc=RuntimeError("Executable doesn't exist"))
    a = Archiver(
        conn=conn,
        fetcher=fetcher,
        data_dir=data_dir,
        now=NOW,
        browser=BrowserFetcher(engine=engine, fetcher=fetcher, now=lambda: NOW),
    )
    o = a.capture(a.track(STORY), browser=True)
    assert o.kind == "error" and o.status is None
    assert o.note.startswith("error: RuntimeError: Executable doesn't exist") and o.note.endswith(
        "(browser)"
    )
    conn.close()


def test_thin_text_suggests_a_browser_capture(barch, routes, monkeypatch):
    routes[STORY] = html_response(APP_SHELL)
    monkeypatch.setattr(
        archiver_core, "browser_availability", lambda: Availability(True, "chrome", "fake")
    )
    o = barch.capture(barch.track(STORY))
    assert o.kind == "fetch" and o.text_chars is not None and o.text_chars < 200
    assert o.instruction and "--browser" in o.instruction and str(o.tracked_id) in o.instruction


def test_thin_text_hint_needs_an_available_browser(barch, routes, monkeypatch):
    routes[STORY] = html_response(APP_SHELL)
    monkeypatch.setattr(
        archiver_core, "browser_availability", lambda: Availability(False, None, "not installed")
    )
    o = barch.capture(barch.track(STORY))
    assert o.kind == "fetch" and o.instruction is None


def test_only_web_addresses_can_be_tracked(barch, engine):
    for url in ("file:///etc/hosts", "chrome://version", "not a url", "https:///nohost"):
        with pytest.raises(ValueError, match="only http and https"):
            barch.track(url, browser=True)
    assert engine.calls == [] and barch.list_tracked() == []


def test_a_screenshot_that_failed_leaves_the_capture_a_capture(data_dir, routes):
    class NoShot(FakeEngine):
        def __call__(self, url, opts):
            raw = super().__call__(url, opts)
            raw.screenshot, raw.warning = None, "screenshot failed: page too tall"
            return raw

    conn = store.connect(data_dir / "ttw.db")
    fetcher = make_fetcher(routes, now=lambda: NOW)
    arch = Archiver(conn=conn, fetcher=fetcher, data_dir=data_dir, now=NOW,
                    browser=BrowserFetcher(engine=NoShot(), fetcher=fetcher, now=lambda: NOW))
    o = arch.capture(arch.track(STORY), browser=True)
    assert o.kind == "browser" and o.fetched and o.screenshot_capture_id is None
    assert o.note == "browser: chrome 157.0 (fake); screenshot failed: page too tall"


def test_wayback_snapshot_is_linked_to_the_page_not_its_screenshot(barch):
    tracked = barch.track(STORY)
    o = barch.capture(tracked, browser=True)
    assert o.screenshot_capture_id is not None and o.screenshot_capture_id > o.capture_id
    latest = barch.conn.execute(
        "SELECT capture_id FROM archiver_captures WHERE tracked_id = ? AND kind != 'screenshot' "
        "ORDER BY capture_id DESC LIMIT 1", (tracked["id"],)
    ).fetchone()
    assert latest["capture_id"] == o.capture_id
    # the stored headers say what the stored body is
    headers = dict(json.loads(barch.conn.execute("SELECT headers_json FROM captures WHERE id = ?", (o.capture_id,)).fetchone()[0]))
    assert headers["content-type"] == ["text/html; charset=utf-8"] and "x-ttw-rendered-dom" in headers
    assert headers["x-ttw-original-content-type"] == ["text/html; charset=utf-8"]
