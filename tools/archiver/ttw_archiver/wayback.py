"""Internet Archive helpers: Save Page Now and the availability API.

Both endpoints are APIs, so robots.txt is not consulted for them; the shared
per-host rate limiter still applies (web.archive.org is slow to answer SPN,
one request every few seconds is well within its published guidance).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote

from ttw_core.fetch import Fetcher, FetchResult
from ttw_core.timeutil import normalise

SPN_URL = "https://web.archive.org/save/"
SPN2_URL = "https://web.archive.org/save"
SPN2_STATUS_URL = "https://web.archive.org/save/status/"
AVAILABLE_URL = "https://archive.org/wayback/available"
SPN2_MAX_POLLS = 20
SPN2_FIRST_WAIT = 5.0
SPN2_MAX_WAIT = 30.0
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


@dataclass
class SaveOutcome:
    snapshot: Snapshot | None
    result: FetchResult  # the submission response (POST for spn2, GET for anonymous)
    method: str  # spn2 | anonymous
    detail: str  # always starts with the method, e.g. "spn2: job abc success"
    job_id: str | None = None
    polls: int = 0


def spn2_credentials() -> tuple[str, str] | None:
    """Research account S3-style keys from WAYBACK_ACCESS_KEY and WAYBACK_SECRET_KEY."""
    access = os.environ.get("WAYBACK_ACCESS_KEY", "").strip()
    secret = os.environ.get("WAYBACK_SECRET_KEY", "").strip()
    if access and secret:
        return access, secret
    return None


def _json(body: bytes) -> dict | None:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _spn2_wait(poll: int) -> float:
    return min(SPN2_FIRST_WAIT * (1.5**poll), SPN2_MAX_WAIT)


def save_page_now_spn2(
    fetcher: Fetcher,
    url: str,
    credentials: tuple[str, str],
    sleep: Callable[[float], None] = time.sleep,
    max_polls: int = SPN2_MAX_POLLS,
) -> SaveOutcome:
    """Authenticated Save Page Now 2: submit, then poll the job until success or error."""
    access, secret = credentials
    headers = {"Accept": "application/json", "Authorization": f"LOW {access}:{secret}"}
    result = fetcher.post(SPN2_URL, data={"url": url, "capture_all": "1"}, headers=headers)
    data = _json(result.body)
    if result.status is None:
        return SaveOutcome(None, result, "spn2", f"spn2: {result.error or result.reason}")
    if result.status >= 400 or data is None or not data.get("job_id"):
        msg = (data or {}).get("message") or (data or {}).get("status_ext") or ""
        detail = f"spn2: submission failed (HTTP {result.status}) {msg}".rstrip()
        return SaveOutcome(None, result, "spn2", detail)
    job_id = str(data["job_id"])
    polls = 0
    last_status = "pending"
    while polls < max_polls:
        sleep(_spn2_wait(polls))
        polls += 1
        status = fetcher.get(SPN2_STATUS_URL + job_id, check_robots=False, headers=headers)
        sdata = _json(status.body) or {}
        last_status = str(sdata.get("status") or f"HTTP {status.status}")
        if sdata.get("status") == "success":
            ts = str(sdata.get("timestamp") or "")
            original = sdata.get("original_url") or url
            snap = Snapshot(
                archive_url=f"https://web.archive.org/web/{ts}/{original}",
                archived_at=normalise(ts),
                timestamp=ts,
            )
            return SaveOutcome(snap, result, "spn2", f"spn2: job {job_id} success", job_id, polls)
        if sdata.get("status") == "error":
            msg = sdata.get("message") or sdata.get("status_ext") or "unknown error"
            return SaveOutcome(
                None, result, "spn2", f"spn2: job {job_id} error: {msg}", job_id, polls
            )
    detail = f"spn2: job {job_id} still {last_status} after {polls} polls; check later"
    return SaveOutcome(None, result, "spn2", detail, job_id, polls)


def save_page_now_anonymous(fetcher: Fetcher, url: str) -> SaveOutcome:
    # SPN answers 429 when the anonymous per-IP quota is spent; retrying burns more quota.
    result = fetcher.get(SPN_URL + url, check_robots=False, retries=0)
    if result.status is None or result.status >= 400:
        why = result.error or result.reason or f"HTTP {result.status}"
        return SaveOutcome(None, result, "anonymous", f"anonymous: {why}")
    snap = parse_spn_response(result)
    if snap is None:
        return SaveOutcome(None, result, "anonymous", "anonymous: no archive URL in response")
    return SaveOutcome(snap, result, "anonymous", "anonymous: saved")


def save_page_now(
    fetcher: Fetcher,
    url: str,
    credentials: tuple[str, str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SaveOutcome:
    """Save Page Now: SPN2 when research-account keys are present, else the anonymous GET."""
    creds = credentials if credentials is not None else spn2_credentials()
    if creds:
        return save_page_now_spn2(fetcher, url, creds, sleep=sleep)
    return save_page_now_anonymous(fetcher, url)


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
