"""Opt-in live check of the Playwright engine against a page served on loopback.

Skipped unless TTW_BROWSER_TESTS=1 and a browser is available: it launches Chrome. The
page renders its article from a script, so only a browser capture sees the text.
"""

from __future__ import annotations

import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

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
        if self.path == "/robots.txt":
            body = b"User-agent: *\nAllow: /\n"
        elif self.path == "/story":
            body = PAGE
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("X-Served-By", "test")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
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
