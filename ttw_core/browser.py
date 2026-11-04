"""Headless browser captures: the rendered DOM and a full-page screenshot of a URL.

What this adds, and what it does not
- The plain fetcher (ttw_core.fetch) stores the server HTML. A browser capture runs the
  page's scripts and stores the DOM as rendered, plus a PNG of the whole page, so a
  client-rendered article or an embed-heavy page is captured as a reader saw it.
- It is a second kind of capture, not a way around refusals. robots.txt is checked with
  the same rules as a plain fetch, the per-host rate limiter is shared, a 401/403/429/451
  is still recorded as a refusal, and the browser identifies itself: the toolkit token is
  appended to the browser's own user agent. Nothing renders a refused URL on its own; a
  person asks for a browser capture.
- Unlike a plain fetch, a browser capture loads the page's scripts, images, fonts and
  third-party resources, so every host the page embeds sees a request from this machine.
  TTW_BROWSER_BLOCK_THIRD_PARTY=1 aborts requests to hosts outside the page's own
  registrable domain (approximated as the last two labels of the host name).
- Engine: Playwright driving the installed Google Chrome (channel "chrome") when there is
  one, else Playwright's own Chromium. TTW_BROWSER names the channel (chrome, chromium,
  msedge); TTW_BROWSER_DISABLED=1 is the kill switch. The engine is injectable, so tests
  render nothing and touch no network.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from ttw_core import USER_AGENT
from ttw_core.fetch import Fetcher, _reason_for, default_fetcher
from ttw_core.store import sha256_hex
from ttw_core.timeutil import iso_z, utcnow

DEFAULT_TIMEOUT = 45.0
SETTLE_TIMEOUT = 10.0
VIEWPORT = (1280, 900)
CHANNELS = ("chrome", "chromium", "msedge")
CONTENT_TYPE = "text/html; charset=utf-8"  # the stored body is the DOM serialised as UTF-8
INSTALL_HINT = (
    "install with: uv sync --all-packages --extra browser "
    "(uses the installed Google Chrome; without one: uv run playwright install chromium)"
)
_MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
_MAC_EDGE = Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
_TRUE = {"1", "true", "yes", "on"}


def _env_flag(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in _TRUE


@dataclass
class RenderOptions:
    user_agent_suffix: str = USER_AGENT
    timeout: float = DEFAULT_TIMEOUT
    settle_timeout: float = SETTLE_TIMEOUT
    screenshot: bool = True
    viewport: tuple[int, int] = VIEWPORT
    channel: str | None = None
    block_third_party: bool = False


@dataclass
class RawRender:
    """What an engine returns: the rendered DOM and the main response, before hashing."""

    final_url: str
    status: int | None
    headers: list[tuple[str, str]]
    html: str
    screenshot: bytes | None = None
    engine: str = ""
    history: list[tuple[int, str]] = field(default_factory=list)
    error: str | None = None


Engine = Callable[[str, RenderOptions], RawRender]


@dataclass
class RenderResult:
    """A browser capture, shaped like ttw_core.fetch.FetchResult plus the screenshot."""

    requested_url: str
    final_url: str
    status: int | None
    headers: list[tuple[str, str]]
    body: bytes
    sha256: str
    captured_at: str
    screenshot: bytes | None = None
    engine: str = ""
    refused: bool = False
    reason: str | None = None
    error: str | None = None
    history: list[tuple[int, str]] = field(default_factory=list)

    @property
    def content_type(self) -> str:
        return CONTENT_TYPE

    @property
    def ok(self) -> bool:
        return (
            self.status is not None
            and 200 <= self.status < 300
            and not self.refused
            and self.error is None
        )

    @property
    def blocked(self) -> bool:
        """True when the site declined access: robots disallow, 401, 403, 429, 451."""
        return self.refused or self.status in (401, 403, 429, 451)


@dataclass
class Availability:
    ok: bool
    channel: str | None
    detail: str

    def __str__(self) -> str:
        if self.ok:
            return f"available ({self.channel}: {self.detail})"
        return f"not available: {self.detail}"


def registrable_domain(host: str | None) -> str:
    """The last two labels of a host name. An approximation of the registrable domain
    (co.uk style suffixes are not special-cased), used only for third-party blocking."""
    labels = [x for x in (host or "").lower().split(".") if x]
    return ".".join(labels[-2:]) if len(labels) >= 2 else ".".join(labels)


def same_site(url: str, page_domain: str) -> bool:
    """True for URLs on the page's registrable domain or with no host (data:, blob:)."""
    parts = urlsplit(url)
    if not parts.hostname:
        return True
    return registrable_domain(parts.hostname) == page_domain


def resolve_channel(env: str | None = None) -> str | None:
    """Which Playwright channel to launch: TTW_BROWSER, else the installed Chrome, else
    Playwright's own Chromium when it has been downloaded, else None."""
    wanted = (env if env is not None else os.environ.get("TTW_BROWSER") or "").strip().lower()
    if wanted:
        return wanted
    if (
        _MAC_CHROME.is_file()
        or shutil.which("google-chrome")
        or shutil.which("google-chrome-stable")
    ):
        return "chrome"
    for cache in (
        Path.home() / "Library/Caches/ms-playwright",
        Path.home() / ".cache/ms-playwright",
    ):
        if cache.is_dir() and any(p.name.startswith("chromium") for p in cache.iterdir()):
            return "chromium"
    if _MAC_EDGE.is_file():
        return "msedge"
    return None


def availability() -> Availability:
    """Whether a browser capture can run here, without launching anything."""
    if _env_flag("TTW_BROWSER_DISABLED"):
        return Availability(False, None, "disabled by TTW_BROWSER_DISABLED")
    if importlib.util.find_spec("playwright") is None:
        return Availability(False, None, f"playwright is not installed; {INSTALL_HINT}")
    channel = resolve_channel()
    if channel is None:
        return Availability(
            False,
            None,
            "no browser found; install Google Chrome or run: uv run playwright install chromium",
        )
    where = {
        "chrome": str(_MAC_CHROME) if _MAC_CHROME.is_file() else "google-chrome on PATH",
        "msedge": str(_MAC_EDGE),
        "chromium": "Playwright's Chromium",
    }.get(channel, "TTW_BROWSER")
    return Availability(True, channel, where)


class BrowserFetcher:
    """Render pages in a headless browser, under the plain fetcher's robots and rate rules."""

    def __init__(
        self,
        *,
        engine: Engine | None = None,
        fetcher: Fetcher | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        settle_timeout: float = SETTLE_TIMEOUT,
        screenshot: bool = True,
        channel: str | None = None,
        block_third_party: bool | None = None,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._engine = engine
        self._fetcher = fetcher
        self.timeout = timeout
        self.settle_timeout = settle_timeout
        self.screenshot = screenshot
        self.channel = channel
        self.block_third_party = (
            _env_flag("TTW_BROWSER_BLOCK_THIRD_PARTY")
            if block_third_party is None
            else block_third_party
        )
        self._now = now

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
        return self._fetcher

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            self._engine = playwright_engine
        return self._engine

    def options(self, screenshot: bool | None = None) -> RenderOptions:
        return RenderOptions(
            user_agent_suffix=self.fetcher.user_agent,
            timeout=self.timeout,
            settle_timeout=self.settle_timeout,
            screenshot=self.screenshot if screenshot is None else screenshot,
            channel=self.channel or resolve_channel(),
            block_third_party=self.block_third_party,
        )

    def render(
        self, url: str, *, check_robots: bool = True, screenshot: bool | None = None
    ) -> RenderResult:
        """Render url. Never raises: a disabled browser, a robots disallow, an engine
        failure and a site refusal each come back as a RenderResult that says so."""
        captured_at = iso_z(self._now())
        empty = dict(
            requested_url=url,
            final_url=url,
            status=None,
            headers=[],
            body=b"",
            sha256=sha256_hex(b""),
            captured_at=captured_at,
        )
        if _env_flag("TTW_BROWSER_DISABLED"):
            return RenderResult(**empty, error="browser captures disabled by TTW_BROWSER_DISABLED")
        if check_robots and not self.fetcher.robots_allows(url):
            return RenderResult(
                **empty, refused=True, reason="robots.txt disallows automated fetch of this URL"
            )
        self.fetcher.limiter.wait(urlsplit(url).netloc)
        captured_at = iso_z(self._now())
        try:
            raw = self.engine(url, self.options(screenshot))
        except Exception as exc:  # noqa: BLE001 - an engine failure is evidence, not a crash
            return RenderResult(
                **{**empty, "captured_at": captured_at},
                error=f"{type(exc).__name__}: {exc}",
                reason="browser engine failed",
            )
        body = raw.html.encode("utf-8")
        return RenderResult(
            requested_url=url,
            final_url=raw.final_url or url,
            status=raw.status,
            headers=list(raw.headers),
            body=body,
            sha256=sha256_hex(body),
            captured_at=captured_at,
            screenshot=raw.screenshot,
            engine=raw.engine,
            reason=_reason_for(raw.status) if raw.status is not None else None,
            error=raw.error,
            history=list(raw.history),
        )


# Playwright engine ----------------------------------------------------------------------


def playwright_engine(url: str, opts: RenderOptions) -> RawRender:
    """Render url in headless Chromium through Playwright. Imported lazily so the toolkit
    runs without the optional dependency; callers check availability() first."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    channel = opts.channel or "chromium"
    launch: dict = {"headless": True}
    if channel != "chromium":
        launch["channel"] = channel
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch)
        try:
            engine = f"{channel} {browser.version}"
            probe = browser.new_context()
            base_ua = probe.new_page().evaluate("navigator.userAgent")
            probe.close()
            context = browser.new_context(
                user_agent=f"{base_ua} {opts.user_agent_suffix}",
                viewport={"width": opts.viewport[0], "height": opts.viewport[1]},
                service_workers="block",
                accept_downloads=False,
            )
            if opts.block_third_party:
                page_domain = registrable_domain(urlsplit(url).hostname)
                context.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if same_site(route.request.url, page_domain)
                        else route.abort()
                    ),
                )
            page = context.new_page()
            page.set_default_timeout(opts.timeout * 1000)
            error: str | None = None
            resp = None
            try:
                resp = page.goto(url, wait_until="load", timeout=opts.timeout * 1000)
            except PlaywrightTimeout:
                error = f"load did not finish within {opts.timeout:.0f}s; partial DOM stored"
            if error is None:
                try:
                    page.wait_for_load_state("networkidle", timeout=opts.settle_timeout * 1000)
                except PlaywrightTimeout:
                    pass  # a page that keeps polling still renders; the DOM is what it is
            html = page.content()
            shot: bytes | None = None
            if opts.screenshot:
                try:
                    shot = page.screenshot(full_page=True, type="png")
                except Exception as exc:  # noqa: BLE001 - the DOM is the capture, the PNG is extra
                    error = (error + "; " if error else "") + f"screenshot failed: {exc}"
            status = resp.status if resp is not None else None
            headers = (
                [(h["name"], h["value"]) for h in resp.headers_array()] if resp is not None else []
            )
            history: list[tuple[int, str]] = []
            if resp is not None:
                req = resp.request.redirected_from
                while req is not None:
                    r = req.response()
                    history.append((r.status if r is not None else 0, req.url))
                    req = req.redirected_from
                history.reverse()
            return RawRender(
                final_url=resp.url if resp is not None else page.url,
                status=status,
                headers=headers,
                html=html,
                screenshot=shot,
                engine=engine,
                history=history,
                error=error,
            )
        finally:
            browser.close()
