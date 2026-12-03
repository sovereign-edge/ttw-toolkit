"""TTW_OFFLINE: a switch that keeps the toolkit off the network.

With TTW_OFFLINE=1 (or true, yes, on) in the environment or the repo's .env, nothing the
toolkit owns sends a request to any host but this machine:

- the shared fetcher refuses before the rate limiter, robots.txt or the request, and
  its HTTP transport refuses again for every redirect hop, as a second line;
- the headless browser renders loopback addresses only, and aborts every request the
  page makes to anywhere else;
- the Reddit client refuses before each request;
- the scheduled runner skips its network steps and says so.

A refused call raises Offline. Nothing is stored for it: a request that was never sent
is not evidence of anything, and the error says why so the operator sees it at once.

Loopback (localhost, 127.0.0.0/8, ::1) stays allowed so a local test server still
works. Fetchers built around an injected transport (the tests' route tables) never
touch the network and are left alone; the switch is about the real one. The test
suite turns the switch on for every run, so code that reaches for the real network by
mistake fails in the test instead of reaching a site.
"""

from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

ENV = "TTW_OFFLINE"
_TRUE = {"1", "true", "yes", "on"}

try:
    # Every command line of the toolkit is a click group: as a click error the refusal
    # prints as one "Error: ..." line instead of a traceback. ttw_core itself does not
    # need click, so without it this is a plain RuntimeError.
    from click import ClickException as _Base
except ImportError:  # pragma: no cover - click is installed with every tool
    _Base = RuntimeError


class Offline(_Base):
    """A request to a remote host was asked for while TTW_OFFLINE is set. Nothing was sent."""

    def __init__(self, target: str) -> None:
        self.target = target
        super().__init__(
            f"TTW_OFFLINE is set: no request to {target} was made. Unset TTW_OFFLINE (in "
            "the environment or the repo's .env) to collect again."
        )


def offline() -> bool:
    """True when the switch is on. Read at every call, so it takes effect at once."""
    return (os.environ.get(ENV) or "").strip().lower() in _TRUE


def is_local_host(host: str | None) -> bool:
    """localhost, *.localhost, 127.0.0.0/8 and ::1, with or without a port."""
    h = (host or "").strip().lower()
    if h.startswith("["):
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:
        h = h.split(":", 1)[0]
    h = h.rstrip(".")
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def is_local_url(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme in ("data", "blob", "about"):
        return True
    return is_local_host(parts.netloc.rsplit("@", 1)[-1])


def refuse(url: str) -> None:
    """Raise Offline for a remote URL while the switch is on; otherwise do nothing."""
    if offline() and not is_local_url(url):
        raise Offline(urlsplit(url).netloc or url)
