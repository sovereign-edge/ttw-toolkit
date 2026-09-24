"""Bluesky monitor Python API. The CLI and the web app call this in-process."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from ttw_bsky import TOOL, xrpc
from ttw_core import paths, store
from ttw_core.fetch import Fetcher, FetchResult, default_fetcher
from ttw_core.timeutil import iso_z, utcnow

MIGRATIONS = Path(__file__).parent / "migrations"

# The public AppView documents 3000 requests per 5 minutes; one per second is polite.
APPVIEW_INTERVAL = 1.0
SEARCH_PAGE = 100
FEED_PAGE = 100
GET_POSTS_BATCH = 25
MAX_PAGES = 20
THREAD_DEPTH = 100


@dataclass
class PullSummary:
    new_posts: int = 0
    updated_posts: int = 0
    matches: int = 0
    accounts_pulled: int = 0
    requests: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class ThreadSummary:
    root_uri: str
    posts_stored: int
    requests: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class CallResult:
    """One logical API call: the parsed JSON (or None) plus every capture made for it."""

    data: dict | None
    captures: list[int]
    results: list[FetchResult]
    error: str | None = None

    @property
    def capture_id(self) -> int | None:
        return self.captures[-1] if self.captures else None


class BskyMonitor:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        fetcher: Fetcher | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
        appview: str | None = None,
        fallback_appview: str | None = None,
        pds: str | None = None,
        login: Callable[[str, str, str], str] | None = None,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._fetcher = fetcher
        self._now = now
        self.appview = appview or os.environ.get("BSKY_APPVIEW") or xrpc.PUBLIC_APPVIEW
        self.fallback_appview = fallback_appview or xrpc.FALLBACK_APPVIEW
        self.pds = pds or os.environ.get("BSKY_PDS") or xrpc.DEFAULT_PDS
        self._login = login or _login_with_atproto
        self._token: str | None = None
        self._auth_failed: str | None = None

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
            for base in (self.appview, self.fallback_appview):
                self._fetcher.limiter.host_intervals.setdefault(
                    urlsplit(base).netloc, APPVIEW_INTERVAL
                )
        return self._fetcher

    def now(self) -> datetime:
        return self._now or utcnow()

    # api calls with evidence --------------------------------------------------------

    def _store_capture(self, result: FetchResult, note: str) -> int:
        ext = store.ext_for(result.content_type, result.final_url)
        raw_abs = store.raw_path_for(TOOL, result.sha256, ext, result.captured_at, self.data_dir)
        store.write_raw(raw_abs, result.body)
        text_rel = None
        if result.ok and ext == "json":
            try:
                text = xrpc.plain_text(json.loads(result.body))
            except ValueError:
                text = ""
            text_abs = store.text_path_for(raw_abs)
            store.write_text(text_abs, text)
            text_rel = str(text_abs.relative_to(self.data_dir))
        return store.insert_capture(
            self.conn,
            store.CaptureRow(
                tool=TOOL,
                requested_url=result.requested_url,
                final_url=result.final_url,
                status=result.status,
                captured_at=result.captured_at,
                sha256=result.sha256,
                raw_path=str(raw_abs.relative_to(self.data_dir)),
                text_path=text_rel,
                lang=None,
                headers_json=store.headers_to_json(result.headers) if result.headers else None,
                note=note,
            ),
        )

    def _access_token(self) -> str | None:
        """Log in with the research account from the environment, once, if configured."""
        if self._token or self._auth_failed:
            return self._token
        handle = os.environ.get("BSKY_RESEARCH_HANDLE")
        password = os.environ.get("BSKY_RESEARCH_APP_PASSWORD")
        if not handle or not password:
            self._auth_failed = "no research session configured"
            return None
        try:
            self._token = self._login(self.pds, handle, password)
        except Exception as exc:  # noqa: BLE001 - any login failure is reported, not raised
            self._auth_failed = f"login failed: {type(exc).__name__}: {exc}"
        return self._token

    def call(self, method: str, params: dict | None = None, note: str = "") -> CallResult:
        """GET an XRPC method, capturing every response as evidence.

        Order of attempts: the configured AppView; the fallback AppView when the first
        answer was a CDN edge refusal (an HTML 401/403 rather than an XRPC error) or a
        network error; the PDS with the research session when the AppView demanded
        authentication and a session is configured. Each attempt is one capture.
        """
        label = note or method.rsplit(".", 1)[-1]
        out = CallResult(data=None, captures=[], results=[])
        attempts: list[tuple[str, dict | None, str]] = [(self.appview, None, "")]
        tried: set[str] = set()
        while attempts:
            base, headers, tag = attempts.pop(0)
            if base in tried:
                continue
            tried.add(base)
            url = xrpc.xrpc_url(base, method, params)
            result = self.fetcher.get(url, check_robots=False, headers=headers)
            out.results.append(result)
            out.captures.append(self._store_capture(result, f"{label}{tag}"))
            if result.ok:
                try:
                    out.data = json.loads(result.body)
                    out.error = None
                    return out
                except ValueError as exc:
                    out.error = f"{method}: response is not JSON ({exc})"
                    return out
            host = urlsplit(base).netloc
            if xrpc.is_edge_refusal(result.status, result.content_type) or result.status is None:
                out.error = f"{method} on {host}: {result.error or result.reason or result.status}"
                if base != self.fallback_appview:
                    attempts.append((self.fallback_appview, None, " (fallback appview)"))
                continue
            out.error = f"{method} on {host}: HTTP {result.status} {_xrpc_error(result)}"
            if result.status in (401, 403) and base != self.pds:
                token = self._access_token()
                if token:
                    attempts.append(
                        (self.pds, {"Authorization": f"Bearer {token}"}, " (research session)")
                    )
                elif self._auth_failed:
                    out.error += f"; {self._auth_failed}"
        return out

    # watchlist ------------------------------------------------------------------------

    def add_term(self, query: str, set_name: str) -> sqlite3.Row:
        """Add a keyword query to a set. Idempotent on (set_name, query)."""
        query = query.strip()
        if not query:
            raise ValueError("empty query")
        self.conn.execute(
            "INSERT OR IGNORE INTO bsky_watch_terms(set_name, query, created_at) VALUES (?,?,?)",
            (set_name, query, iso_z(self.now())),
        )
        self.conn.commit()
        return self.conn.execute(
            "SELECT * FROM bsky_watch_terms WHERE set_name = ? AND query = ?", (set_name, query)
        ).fetchone()

    def resolve_handle(self, handle: str) -> tuple[str | None, str | None]:
        """Resolve a handle to a DID via the AppView. Returns (did, error)."""
        if handle.startswith("did:"):
            return handle, None
        call = self.call(xrpc.RESOLVE_HANDLE, {"handle": handle}, note=f"resolveHandle {handle}")
        if call.data and call.data.get("did"):
            return call.data["did"], None
        return None, call.error or "no did in response"

    def add_account(self, handle: str, set_name: str) -> sqlite3.Row:
        """Add an account to a set, resolving its DID. Idempotent on (set_name, handle).

        If the DID cannot be resolved now (offline, refusal) the row is stored without
        it and resolution is retried on the next pull; the row's did is then NULL.
        """
        handle = handle.strip().lstrip("@").lower()
        if not handle:
            raise ValueError("empty handle")
        existing = self.conn.execute(
            "SELECT * FROM bsky_watch_accounts WHERE set_name = ? AND handle = ?",
            (set_name, handle),
        ).fetchone()
        if existing is not None and existing["did"]:
            return existing
        did, _ = self.resolve_handle(handle)
        if existing is None:
            self.conn.execute(
                "INSERT INTO bsky_watch_accounts(set_name, handle, did, created_at) "
                "VALUES (?,?,?,?)",
                (set_name, handle, did, iso_z(self.now())),
            )
        elif did:
            self.conn.execute(
                "UPDATE bsky_watch_accounts SET did = ? WHERE id = ?", (did, existing["id"])
            )
        self.conn.commit()
        return self.conn.execute(
            "SELECT * FROM bsky_watch_accounts WHERE set_name = ? AND handle = ?",
            (set_name, handle),
        ).fetchone()

    def remove_term(self, term_id: int) -> None:
        self.conn.execute("DELETE FROM bsky_matches WHERE term_id = ?", (term_id,))
        self.conn.execute("DELETE FROM bsky_watch_terms WHERE id = ?", (term_id,))
        self.conn.commit()

    def remove_account(self, account_id: int) -> None:
        self.conn.execute("DELETE FROM bsky_watch_accounts WHERE id = ?", (account_id,))
        self.conn.commit()

    def sets(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT set_name FROM bsky_watch_terms UNION SELECT set_name FROM bsky_watch_accounts "
            "ORDER BY 1"
        ).fetchall()
        return [r[0] for r in rows]

    def watchlist(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for name in self.sets():
            out[name] = {
                "terms": self.conn.execute(
                    "SELECT * FROM bsky_watch_terms WHERE set_name = ? ORDER BY id", (name,)
                ).fetchall(),
                "accounts": self.conn.execute(
                    "SELECT * FROM bsky_watch_accounts WHERE set_name = ? ORDER BY id", (name,)
                ).fetchall(),
            }
        return out

    def _terms(self, set_name: str | None) -> list[sqlite3.Row]:
        if set_name is None:
            return self.conn.execute("SELECT * FROM bsky_watch_terms ORDER BY id").fetchall()
        return self.conn.execute(
            "SELECT * FROM bsky_watch_terms WHERE set_name = ? ORDER BY id", (set_name,)
        ).fetchall()

    def _accounts(self, set_name: str | None) -> list[sqlite3.Row]:
        if set_name is None:
            return self.conn.execute("SELECT * FROM bsky_watch_accounts ORDER BY id").fetchall()
        return self.conn.execute(
            "SELECT * FROM bsky_watch_accounts WHERE set_name = ? ORDER BY id", (set_name,)
        ).fetchall()


def _xrpc_error(result: FetchResult) -> str:
    try:
        data = json.loads(result.body)
    except ValueError:
        return (result.reason or "").strip()
    if isinstance(data, dict) and data.get("error"):
        return f"{data['error']}: {data.get('message', '')}".strip(": ")
    return ""


def _login_with_atproto(pds: str, handle: str, password: str) -> str:
    """Create a session with the atproto client and return its access token.

    The login exchange is not stored as a capture: it would contain the app password
    and the tokens. Only the research account is ever used here, never the
    publication's handle.
    """
    from atproto import Client
    from atproto_client.client.session import Session

    client = Client(base_url=pds.removesuffix("/xrpc/").removesuffix("/xrpc"))
    client.login(handle, password, fetch_bsky_profile=False)
    return Session.decode(client.export_session_string()).access_jwt
