"""Opt-in live check of the Playwright engine against a page served on loopback.

Skipped unless TTW_BROWSER_TESTS=1 and a browser is available: it launches Chrome. The
page renders its article from a script, so only a browser capture sees the text.
"""

from __future__ import annotations

import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from ttw_core import USER_AGENT, browser
from ttw_core.browser import BrowserFetcher
from ttw_core.testing import make_fetcher

PAGE = b"""<!doctype html><html><head><meta charset="utf-8"><title>Shell</title></head>
<body><div id="app">loading</div>
<script>
document.getElementById('app').innerHTML =
  '<article><h1>Rendered headline</h1><p>' + 'Only a browser sees this sentence. '.repeat(8) + '</p></article>';
</script></body></html>"""

pytestmark = pytest.mark.skipif(
    os.environ.get("TTW_BROWSER_TESTS") != "1" or not browser.availability().ok,
    reason="set TTW_BROWSER_TESTS=1 with a browser installed to run the live engine check",
)


class Handler(BaseHTTPRequestHandler):
    seen: list[tuple[str, str]] = []

    def do_GET(self):  # noqa: N802 - http.server API
        Handler.seen.append((self.path, self.headers.get("User-Agent", "")))
        ctype = "text/html; charset=utf-8"
        if self.path == "/robots.txt":
            body = b"User-agent: *\nAllow: /\n"
        elif self.path == "/story":
            body = PAGE
        elif self.path == "/hop":  # a 200 page that sends the reader on by script
            body = b"<html><body>one moment<script>setTimeout(function(){location.href='/blocked'},200)</script></body></html>"
        elif self.path == "/blocked":
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body>Access denied</body></html>")
            return
        elif self.path == "/busy":  # loads, then never yields its main thread again
            body = b"<html><body>fine so far<script>setTimeout(function(){for(;;){}},300)</script></body></html>"
        elif self.path == "/gb":
            body = "<html><head><title>t</title></head><body><p>\u4e2d\u6587\u6b63\u6587</p></body></html>".encode("gb2312")
            ctype = "text/html; charset=GB2312"
        elif self.path == "/slow":  # accepts the connection and says nothing in time
            time.sleep(6)
            body = b"late"
        elif self.path == "/moved":  # the same server under its other name
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/app")
            self.end_headers()
            return
        elif self.path == "/app":
            body = b"<html><body><div id='a'>shell</div><script src='/app.js'></script></body></html>"
        elif self.path == "/app.js":
            body = b"document.getElementById('a').textContent = 'built by the page own script';"
            ctype = "application/javascript"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Served-By", "test")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def test_chrome_renders_the_script_built_article(server):
    fetcher = make_fetcher(
        {f"{server}/robots.txt": httpx.Response(200, content=b"User-agent: *\nAllow: /\n")}
    )
    bf = BrowserFetcher(fetcher=fetcher, timeout=30, settle_timeout=3)
    r = bf.render(f"{server}/story")
    assert r.error is None, r.error
    assert r.ok and r.status == 200 and r.final_url == f"{server}/story"
    assert b"Only a browser sees this sentence." in r.body and b"loading" not in r.body
    assert ("x-served-by", "test") in [(k.lower(), v) for k, v in r.headers]
    assert r.screenshot and r.screenshot[:8] == b"\x89PNG\r\n\x1a\n"
    assert r.engine.split()[0] in ("chrome", "chromium", "msedge")
    ua = [u for p, u in Handler.seen if p == "/story"][-1]
    assert ua.endswith(USER_AGENT) and "Chrome/" in ua  # browser UA plus the toolkit token


def _fetcher(server):
    return make_fetcher(
        {f"{server}/robots.txt": httpx.Response(200, content=b"User-agent: *\nAllow: /\n")}
    )


def test_a_page_that_sends_the_reader_on_is_recorded_as_where_it_ended(server):
    r = BrowserFetcher(fetcher=_fetcher(server), timeout=30, settle_timeout=3).render(f"{server}/hop")
    # the DOM is the block page, so the status, the address and the verdict must be too
    assert r.status == 403 and r.final_url == f"{server}/blocked" and r.blocked and not r.ok
    assert b"Access denied" in r.body and b"one moment" not in r.body
    assert (200, f"{server}/hop") in r.history
    assert r.warning and "replaced itself after loading (2 documents)" in r.warning


def test_a_page_that_never_yields_is_given_up_on(server):
    started = time.monotonic()
    r = BrowserFetcher(fetcher=_fetcher(server), timeout=20, settle_timeout=2).render(f"{server}/busy")
    assert time.monotonic() - started < 40
    assert not r.ok and r.body == b"" and r.screenshot is None
    assert r.error and "stopped responding" in r.error and r.status == 200


def test_a_legacy_charset_page_is_stored_as_utf8_and_says_so(server):
    r = BrowserFetcher(fetcher=_fetcher(server), timeout=30, settle_timeout=3).render(f"{server}/gb")
    assert r.ok and "\u4e2d\u6587\u6b63\u6587" in r.body.decode("utf-8")
    headers = {k.lower(): v for k, v in r.headers}
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert headers["x-ttw-original-content-type"] == "text/html; charset=GB2312"


def test_a_server_that_says_nothing_leaves_no_blank_page_behind(server):
    r = BrowserFetcher(fetcher=_fetcher(server), timeout=3, settle_timeout=1).render(f"{server}/slow")
    assert not r.ok and r.status is None and r.body == b"" and r.screenshot is None
    assert r.final_url == f"{server}/slow" and "nothing was loaded" in r.error


def test_first_party_follows_the_address_the_page_settled_on(server):
    bf = BrowserFetcher(fetcher=_fetcher(server), timeout=30, settle_timeout=3, block_third_party=True)
    r = bf.render(f"{server}/moved")
    assert r.ok and r.final_url.startswith("http://localhost:") and r.history[0][0] == 302
    # the redirect target is the page's own site now: its script ran
    assert b"built by the page own script" in r.body
