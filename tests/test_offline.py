"""TTW_OFFLINE: the real network path refuses, injected transports and loopback do not.

Every test run has the switch on (see the repo's conftest.py). A real HTTP server on
127.0.0.1 stands in for a site, so these tests send real requests to loopback only.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from ttw_core import browser
from ttw_core.browser import BrowserFetcher, BrowserUnavailable, RawRender
from ttw_core.fetch import Fetcher, RateLimiter, SharedRateLimiter
from ttw_core.offline import Offline, is_local_host, is_local_url, offline
from ttw_core.testing import make_fetcher


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        if self.path == "/robots.txt":
            self._send(200, b"User-agent: *\nAllow: /\n")
        elif self.path == "/page":
            self._send(200, b"<html><body>local page</body></html>")
        elif self.path == "/away":
            self.send_response(302)
            self.send_header("Location", "https://remote.example/landing")
            self.end_headers()
        else:
            self._send(404, b"no")

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def local_site():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


class Spy(RateLimiter):
    def __init__(self):
        super().__init__(sleep=lambda s: None)
        self.hosts: list[str] = []

    def wait(self, host: str) -> float:
        self.hosts.append(host)
        return 0.0


def test_the_switch_is_on_for_every_test_run():
    assert offline()


def test_what_counts_as_this_machine():
    for host in ("localhost", "LOCALHOST:8765", "app.localhost", "127.0.0.1", "127.8.9.1:80", "[::1]:443", "::1"):
        assert is_local_host(host), host
    for host in ("example.com", "10.0.0.1", "192.168.8.1", "[2001:db8::1]", "localhost.example.com", "", None):
        assert not is_local_host(host), host
    assert is_local_url("http://127.0.0.1:9/x") and is_local_url("data:text/plain,hi")
    assert not is_local_url("https://t.me/s/telegram")


def test_offline_values(monkeypatch):
    for value, on in (("1", True), ("true", True), ("YES", True), (" on ", True), ("0", False), ("", False), ("off", False)):
        monkeypatch.setenv("TTW_OFFLINE", value)
        assert offline() is on, value
    monkeypatch.delenv("TTW_OFFLINE")
    assert not offline()


def test_a_real_fetcher_refuses_before_robots_the_limiter_or_the_request():
    spy = Spy()
    f = Fetcher(limiter=spy)
    assert f.guarded
    with pytest.raises(Offline, match="no request to remote.example was made"):
        f.get("https://remote.example/story")
    with pytest.raises(Offline):
        f.post("https://tsa.example/tsr", content=b"x")
    assert spy.hosts == []  # nothing waited, nothing asked of robots.txt
    # robots.txt asked for directly is refused at the transport and is not cached as
    # "unreachable, so allowed", which would outlive the switch
    with pytest.raises(Offline):
        f.robots_allows("https://remote.example/story")
    assert f._robots == {}


def test_loopback_still_works_and_a_redirect_off_the_machine_is_refused(local_site):
    f = Fetcher(limiter=Spy())
    r = f.get(f"{local_site}/page")
    assert r.ok and b"local page" in r.body
    with pytest.raises(Offline, match="remote.example"):
        f.get(f"{local_site}/away")


def test_injected_transports_are_left_alone():
    f = make_fetcher({"https://remote.example/story": httpx.Response(200, content=b"from the table")})
    assert not f.guarded
    assert f.get("https://remote.example/story").body == b"from the table"


def test_the_browser_refuses_remote_addresses_without_launching(monkeypatch):
    launched = []
    monkeypatch.setattr(browser, "playwright_engine", lambda url, opts: launched.append(url))
    bf = BrowserFetcher(fetcher=Fetcher(limiter=Spy()))
    with pytest.raises(Offline):
        bf.render("https://remote.example/story")
    assert launched == []
    assert not bf.available().ok and "TTW_OFFLINE" in bf.available().detail
    with pytest.raises(BrowserUnavailable, match="TTW_OFFLINE"):
        bf.require()
    # the engine is told, so it can abort what a loopback page asks of other hosts
    seen = []

    def engine(url, opts):
        seen.append(opts.offline)
        return RawRender(final_url=url, status=200, headers=[], html="<p>x</p>", engine="fake")

    fake = BrowserFetcher(engine=engine, fetcher=make_fetcher({}))
    assert fake.render("https://remote.example/story").ok and seen == [True]


def test_real_fetchers_share_the_rate_limit_across_processes():
    assert isinstance(Fetcher().limiter, SharedRateLimiter)
    assert type(make_fetcher({}).limiter) is RateLimiter  # tests keep an in-memory clock


def test_a_command_line_says_it_in_one_line(monkeypatch, tmp_path):
    import click
    from click.testing import CliRunner

    @click.command()
    def pull():
        Fetcher(limiter=Spy()).get("https://t.me/s/telegram")

    r = CliRunner().invoke(pull, [])
    assert r.exit_code == 1 and "Traceback" not in r.output
    assert r.output.startswith("Error: TTW_OFFLINE is set: no request to t.me was made.")
