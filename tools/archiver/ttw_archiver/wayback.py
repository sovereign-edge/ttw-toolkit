"""Internet Archive helpers: Save Page Now and the availability API.

Both endpoints are APIs, so robots.txt is not consulted for them; the shared
per-host rate limiter still applies (web.archive.org is slow to answer SPN,
one request every few seconds is well within its published guidance).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import quote

from ttw_core.fetch import Fetcher, FetchResult
from ttw_core.timeutil import normalise

SPN_URL = "https://web.archive.org/save/"
AVAILABLE_URL = "https://archive.org/wayback/available"
_WEB_RE = re.compile(r"/web/(\d{14})(?:[a-z_]{2,3})?/(.+)$")


@dataclass
class Snapshot:
    archive_url: str
    archived_at: str | None  # ISO 8601 Z
    timestamp: str  # raw 14-digit Wayback timestamp


def parse_spn_response(result: FetchResult) -> Snapshot | None:
    """Find the archived URL in an SPN response (Content-Location, Location, or final URL)."""
    candidates: list[str] = []
    for k, v in result.headers:
        if k.lower() in ("content-location", "location", "x-archive-wayback-runtime-error"):
            candidates.append(v)
    candidates.append(result.final_url)
    for cand in candidates:
        m = _WEB_RE.search(cand)
        if m:
            ts, original = m.group(1), m.group(2)
            url = cand if cand.startswith("http") else f"https://web.archive.org{cand}"
            if not url.startswith("https://web.archive.org"):
                url = f"https://web.archive.org/web/{ts}/{original}"
            return Snapshot(archive_url=url, archived_at=normalise(ts), timestamp=ts)
    return None


def save_page_now(fetcher: Fetcher, url: str) -> tuple[Snapshot | None, FetchResult]:
    # SPN answers 429 when the anonymous per-IP quota is spent; retrying burns more quota.
    result = fetcher.get(SPN_URL + url, check_robots=False, retries=0)
    if result.status is None or result.status >= 400:
        return None, result
    return parse_spn_response(result), result


def parse_available(body: bytes) -> Snapshot | None:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    closest = (data.get("archived_snapshots") or {}).get("closest") or {}
    if not closest.get("available") or not closest.get("url"):
        return None
    ts = str(closest.get("timestamp", ""))
    return Snapshot(archive_url=closest["url"], archived_at=normalise(ts), timestamp=ts)


def earliest_snapshot(fetcher: Fetcher, url: str) -> tuple[Snapshot | None, FetchResult]:
    """The earliest existing snapshot: availability API with the earliest possible timestamp."""
    query = f"{AVAILABLE_URL}?url={quote(url, safe='')}&timestamp=19960101000000"
    result = fetcher.get(query, check_robots=False)
    if not result.ok:
        return None, result
    return parse_available(result.body), result
