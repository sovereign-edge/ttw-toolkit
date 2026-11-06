"""Bluesky monitor Python API. The CLI and the web app call this in-process."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from ttw_bsky import TOOL, digest, xrpc
from ttw_core import paths, report, store
from ttw_core.fetch import Fetcher, FetchResult, default_fetcher
from ttw_core.timeutil import format_interval, iso_z, parse_dt, utcnow

MIGRATIONS = Path(__file__).parent / "migrations"

# The public AppView documents 3000 requests per 5 minutes; one per second is polite.
APPVIEW_INTERVAL = 1.0
SEARCH_PAGE = 100
FEED_PAGE = 100
GET_POSTS_BATCH = 25
MAX_PAGES = 20
THREAD_DEPTH = 100
# Pauses before retrying an edge refusal on the fallback host (seconds).
EDGE_BACKOFF = (5.0, 15.0)
# Movers compare the latest snapshot with the newest one at least this much older.
MOVER_MIN_GAP = 3600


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
        sleep: Callable[[float], None] = time.sleep,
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
        self.last_errors: list[str] = []
        self._sleep = sleep
        self._edge_refused: set[str] = set()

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

        Once a method has been refused at the public edge, later calls of that method
        go straight to the fallback for the rest of the process. The fallback's own
        edge refusals have proved transient, so they are retried after EDGE_BACKOFF
        pauses before being reported.
        """
        label = note or method.rsplit(".", 1)[-1]
        out = CallResult(data=None, captures=[], results=[])
        if method in self._edge_refused and self.fallback_appview != self.appview:
            attempts: list[tuple[str, dict | None, str]] = [
                (self.fallback_appview, None, " (fallback appview)")
            ]
        else:
            attempts = [(self.appview, None, "")]
        tried: dict[str, int] = {}
        while attempts:
            base, headers, tag = attempts.pop(0)
            tried[base] = tried.get(base, 0) + 1
            url = xrpc.xrpc_url(base, method, params)
            result = self.fetcher.get(url, check_robots=False, headers=headers)
            out.results.append(result)
            suffix = f" retry {tried[base] - 1}" if tried[base] > 1 else ""
            out.captures.append(self._store_capture(result, f"{label}{tag}{suffix}"))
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
                if base == self.appview and base != self.fallback_appview:
                    if result.status is not None:
                        self._edge_refused.add(method)
                    attempts.append((self.fallback_appview, None, " (fallback appview)"))
                elif base == self.fallback_appview and tried[base] <= len(EDGE_BACKOFF):
                    self._sleep(EDGE_BACKOFF[tried[base] - 1])
                    attempts.append((base, headers, tag))
                continue
            out.error = f"{method} on {host}: HTTP {result.status} {_xrpc_error(result)}"
            if result.status in (401, 403) and base != self.pds and self.pds not in tried:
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

    # posts ------------------------------------------------------------------------------

    def _store_post(self, view: dict, capture_id: int | None, snapshot_at: str) -> bool:
        """Insert a post if unseen and add an engagement row. Returns True when new."""
        f = xrpc.flatten_post(view)
        existing = self.conn.execute(
            "SELECT 1 FROM bsky_posts WHERE uri = ?", (f["uri"],)
        ).fetchone()
        if existing is None:
            self.conn.execute(
                """INSERT INTO bsky_posts(uri, cid, author_did, author_handle, created_at,
                       indexed_at, text, lang, reply_root, reply_parent, embed_json,
                       first_seen_at, raw_json)
                   VALUES (:uri, :cid, :author_did, :author_handle, :created_at, :indexed_at,
                           :text, :lang, :reply_root, :reply_parent, :embed_json,
                           :first_seen_at, :raw_json)""",
                {**f, "first_seen_at": snapshot_at},
            )
        e = xrpc.engagement_of(view)
        self.conn.execute(
            """INSERT OR IGNORE INTO bsky_engagement(uri, snapshot_at, likes, reposts, replies,
                   quotes, capture_id) VALUES (?,?,?,?,?,?,?)""",
            (
                f["uri"],
                snapshot_at,
                e["likes"],
                e["reposts"],
                e["replies"],
                e["quotes"],
                capture_id,
            ),
        )
        return existing is None

    def _match(self, uri: str, term_id: int) -> bool:
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO bsky_matches(post_uri, term_id) VALUES (?, ?)", (uri, term_id)
        )
        return cur.rowcount == 1

    def _in_window(self, view: dict, since: str) -> bool:
        created = xrpc.flatten_post(view)["created_at"]
        return created is not None and created >= since

    def _paged(
        self,
        method: str,
        params: dict,
        key: str,
        note: str,
        summary: PullSummary,
        since: str,
        page_by: str = "cursor",
    ) -> list[tuple[dict, int]]:
        """Follow pages, returning (item, capture_id) pairs. Stops on error or MAX_PAGES.

        page_by "cursor" uses the API cursor. page_by "until" re-issues the query with
        until set to the oldest createdAt of the previous page, because the AppView's
        edge refuses searchPosts requests that carry a cursor (see README); the overlap
        at the boundary is removed by URI. Either way the presence of a cursor in the
        response is what says another page exists.
        """
        items: list[tuple[dict, int]] = []
        seen: set[str] = set()
        extra: dict = {}
        for page in range(1, MAX_PAGES + 1):
            call = self.call(method, {**params, **extra}, note=f"{note} page {page}")
            summary.requests += len(call.results)
            if call.data is None:
                summary.errors.append(call.error or f"{method}: no data")
                break
            page_items = [
                item for item in call.data.get(key) or [] if _view_of(item)["uri"] not in seen
            ]
            if not page_items:
                break
            seen.update(_view_of(item)["uri"] for item in page_items)
            items.extend((item, call.capture_id) for item in page_items)
            if not self._in_window(_view_of(page_items[-1]), since):
                break
            cursor = call.data.get("cursor")
            if not cursor:
                break  # the AppView returns a cursor only when more results exist
            if page_by == "until":
                oldest = min(
                    (_view_of(i).get("record") or {}).get("createdAt") or "" for i in page_items
                )
                if not oldest:
                    break
                extra = {"until": oldest}
            else:
                extra = {"cursor": cursor}
        return items

    def pull(self, set_name: str | None = None, since_seconds: int = 86400) -> PullSummary:
        """Fetch posts for every term and account in the set(s) and store them.

        Search uses the AppView's since parameter and the results are filtered by
        created_at again, because clients may set any createdAt they like. Author
        feeds are walked newest first until a post older than the window appears.
        Reposts in an author feed are skipped: they are other people's posts.
        """
        summary = PullSummary()
        now = self.now()
        snapshot_at = iso_z(now)
        since = iso_z(now - timedelta(seconds=since_seconds))
        seen_new: set[str] = set()
        seen_old: set[str] = set()

        for term in self._terms(set_name):
            params = {"q": term["query"], "sort": "latest", "since": since, "limit": SEARCH_PAGE}
            items = self._paged(
                xrpc.SEARCH_POSTS,
                params,
                "posts",
                f"searchPosts {term['query']}",
                summary,
                since,
                page_by="until",
            )
            for view, capture_id in items:
                if not self._in_window(view, since):
                    continue
                if self._store_post(view, capture_id, snapshot_at):
                    seen_new.add(view["uri"])
                else:
                    seen_old.add(view["uri"])
                if self._match(view["uri"], term["id"]):
                    summary.matches += 1
            self.conn.commit()

        terms = self._terms(set_name)
        for account in self._accounts(set_name):
            actor = account["did"]
            if not actor:
                did, err = self.resolve_handle(account["handle"])
                summary.requests += 1
                if did:
                    self.conn.execute(
                        "UPDATE bsky_watch_accounts SET did = ? WHERE id = ?", (did, account["id"])
                    )
                    self.conn.commit()  # nothing stays open while the feed is fetched
                    actor = did
                else:
                    summary.errors.append(f"{account['handle']}: {err}")
                    continue
            params = {"actor": actor, "limit": FEED_PAGE, "filter": "posts_with_replies"}
            items = self._paged(
                xrpc.AUTHOR_FEED,
                params,
                "feed",
                f"getAuthorFeed {account['handle']}",
                summary,
                since,
            )
            for item, capture_id in items:
                if item.get("reason"):
                    continue
                view = item["post"]
                if not self._in_window(view, since):
                    continue
                if self._store_post(view, capture_id, snapshot_at):
                    seen_new.add(view["uri"])
                else:
                    seen_old.add(view["uri"])
                for term in terms:
                    if xrpc.matches_query(view["record"].get("text", ""), term["query"]):
                        if self._match(view["uri"], term["id"]):
                            summary.matches += 1
            if items:
                summary.accounts_pulled += 1
            self.conn.commit()

        summary.new_posts = len(seen_new)
        summary.updated_posts = len(seen_old - seen_new)
        return summary

    # snapshot ---------------------------------------------------------------------------

    def snapshot(self, days: int = 7) -> int:
        """Re-read engagement counts for stored posts created in the last `days` days.

        Uses getPosts in batches of 25. Every post returned gets a new engagement row
        at this snapshot time; earlier rows are never altered. Posts the AppView no
        longer returns (deleted, or the author blocked the view) get no row.
        Returns the number of engagement rows written.
        """
        now = self.now()
        snapshot_at = iso_z(now)
        since = iso_z(now - timedelta(days=days))
        uris = [
            r[0]
            for r in self.conn.execute(
                "SELECT uri FROM bsky_posts WHERE created_at >= ? ORDER BY created_at", (since,)
            )
        ]
        written = 0
        for start in range(0, len(uris), GET_POSTS_BATCH):
            batch = uris[start : start + GET_POSTS_BATCH]
            call = self.call(
                xrpc.GET_POSTS,
                {"uris": batch},
                note=f"getPosts snapshot batch {start // GET_POSTS_BATCH + 1}",
            )
            if call.data is None:
                self.last_errors.append(call.error or "getPosts: no data")
                continue
            for view in call.data.get("posts") or []:
                e = xrpc.engagement_of(view)
                cur = self.conn.execute(
                    """INSERT OR IGNORE INTO bsky_engagement(uri, snapshot_at, likes, reposts,
                           replies, quotes, capture_id) VALUES (?,?,?,?,?,?,?)""",
                    (
                        view["uri"],
                        snapshot_at,
                        e["likes"],
                        e["reposts"],
                        e["replies"],
                        e["quotes"],
                        call.capture_id,
                    ),
                )
                written += cur.rowcount
            self.conn.commit()
        return written

    # thread -----------------------------------------------------------------------------

    def thread(self, uri_or_url: str) -> ThreadSummary:
        """Capture a whole thread (parents, the post, all replies) around one post."""
        authority, rkey = xrpc.parse_post_ref(uri_or_url)
        errors: list[str] = []
        requests = 0
        if not authority.startswith("did:"):
            did, err = self.resolve_handle(authority)
            requests += 1
            if not did:
                raise LookupError(f"cannot resolve {authority}: {err}")
            authority = did
        uri = xrpc.post_uri(authority, rkey)
        call = self.call(
            xrpc.POST_THREAD,
            {"uri": uri, "depth": THREAD_DEPTH, "parentHeight": THREAD_DEPTH},
            note=f"getPostThread {uri}",
        )
        requests += len(call.results)
        if call.data is None:
            raise LookupError(call.error or "getPostThread: no data")
        node = call.data.get("thread") or {}
        if node.get("$type") != "app.bsky.feed.defs#threadViewPost":
            raise LookupError(f"thread not available: {node.get('$type', 'unknown')}")
        snapshot_at = iso_z(self.now())
        views = xrpc.thread_posts(call.data)
        for view in views:
            self._store_post(view, call.capture_id, snapshot_at)
        self.conn.commit()
        root = (node["post"].get("record", {}).get("reply") or {}).get("root") or {}
        return ThreadSummary(
            root_uri=root.get("uri") or node["post"]["uri"],
            posts_stored=len(views),
            requests=requests,
            errors=errors,
        )

    # reading -----------------------------------------------------------------------------

    def posts(
        self,
        set_name: str | None = None,
        since_seconds: int | None = None,
        limit: int = 200,
    ) -> list[sqlite3.Row]:
        """Posts newest first, each with its latest engagement counts and matched terms.

        A post belongs to a set when a term of the set matched it or a watched account
        of the set wrote it. `terms` is the matched queries joined with newlines.
        """
        sql = """
            SELECT p.*, e.likes, e.reposts, e.replies, e.quotes, e.snapshot_at AS engagement_at,
                   (SELECT group_concat(query, char(10)) FROM (
                        SELECT t.query FROM bsky_matches m
                        JOIN bsky_watch_terms t ON t.id = m.term_id
                        WHERE m.post_uri = p.uri {term_set} ORDER BY t.id)) AS terms
            FROM bsky_posts p
            LEFT JOIN bsky_engagement e ON e.id = (
                SELECT id FROM bsky_engagement WHERE uri = p.uri
                ORDER BY snapshot_at DESC, id DESC LIMIT 1)
            WHERE 1 = 1
        """
        args: list[object] = []
        term_set = ""
        if set_name is not None:
            term_set = "AND t.set_name = ?"
            args.append(set_name)
        sql = sql.format(term_set=term_set)
        if since_seconds is not None:
            sql += " AND p.created_at >= ?"
            args.append(iso_z(self.now() - timedelta(seconds=since_seconds)))
        if set_name is not None:
            sql += """ AND (EXISTS (SELECT 1 FROM bsky_matches m JOIN bsky_watch_terms t
                                    ON t.id = m.term_id
                                    WHERE m.post_uri = p.uri AND t.set_name = ?)
                        OR p.author_did IN (SELECT did FROM bsky_watch_accounts
                                            WHERE set_name = ? AND did IS NOT NULL)
                        OR p.author_handle IN (SELECT handle FROM bsky_watch_accounts
                                               WHERE set_name = ?))"""
            args += [set_name, set_name, set_name]
        sql += " ORDER BY p.created_at DESC, p.uri LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def movers(self, rows: list[sqlite3.Row]) -> list[dict]:
        """Posts whose engagement rose most since the previous snapshot.

        The previous snapshot is the newest one at least MOVER_MIN_GAP seconds older
        than the latest, so a pull followed by a snapshot a minute later still compares
        against something meaningful; when no snapshot is that old, the one just before
        the latest is used.
        """
        out: list[dict] = []
        for row in rows:
            latest = self.conn.execute(
                """SELECT snapshot_at, likes, reposts, replies, quotes FROM bsky_engagement
                   WHERE uri = ? ORDER BY snapshot_at DESC, id DESC LIMIT 1""",
                (row["uri"],),
            ).fetchone()
            if latest is None:
                continue
            cutoff = iso_z(parse_dt(latest["snapshot_at"]) - timedelta(seconds=MOVER_MIN_GAP))
            previous = self.conn.execute(
                """SELECT snapshot_at, likes, reposts, replies, quotes FROM bsky_engagement
                   WHERE uri = ? AND snapshot_at <= ? ORDER BY snapshot_at DESC, id DESC LIMIT 1""",
                (row["uri"], cutoff),
            ).fetchone()
            if previous is None:
                previous = self.conn.execute(
                    """SELECT snapshot_at, likes, reposts, replies, quotes FROM bsky_engagement
                       WHERE uri = ? ORDER BY snapshot_at DESC, id DESC LIMIT 1 OFFSET 1""",
                    (row["uri"],),
                ).fetchone()
            if previous is None:
                continue
            delta = digest.total(latest) - digest.total(previous)
            if delta <= 0:
                continue
            out.append(
                {
                    **dict(row),
                    "likes": latest["likes"],
                    "reposts": latest["reposts"],
                    "replies": latest["replies"],
                    "quotes": latest["quotes"],
                    "delta": delta,
                    "previous_total": digest.total(previous),
                    "previous_at": previous["snapshot_at"],
                }
            )
        out.sort(key=lambda m: (m["delta"], m["created_at"] or ""), reverse=True)
        return out

    def digest_markdown(
        self, set_name: str | None = None, since_seconds: int = 86400
    ) -> tuple[str, dict, dict]:
        """Render the digest body. Returns (body, params, counts) like Archiver.report_markdown."""
        end = self.now()
        start = end - timedelta(seconds=since_seconds)
        names = [set_name] if set_name is not None else self.sets()
        sections: list[str] = []
        n_posts = n_matched = n_movers = 0
        for name in names:
            terms = self._terms(name)
            accounts = self._accounts(name)
            rows = self.posts(name, since_seconds=since_seconds, limit=10_000)
            movers = self.movers(rows)
            n_posts += len(rows)
            n_matched += sum(1 for r in rows if r["terms"])
            n_movers += len(movers)
            sections.append(digest.render_set(name, terms, accounts, rows, movers, start, end))
        if not sections:
            sections.append(
                "No sets on the watchlist. Add terms with `ttw-bsky watchlist add-term`."
            )
        params = {
            "set": set_name or "all sets",
            "window": format_interval(since_seconds),
            "window start": iso_z(start),
            "window end": iso_z(end),
        }
        counts = {
            "sets": len(names),
            "posts in window": n_posts,
            "posts matching a term": n_matched,
            "movers": n_movers,
        }
        return "\n".join(sections), params, counts

    def write_digest(self, set_name: str | None = None, since_seconds: int = 86400) -> Path:
        body, params, counts = self.digest_markdown(set_name, since_seconds)
        title = f"Bluesky digest: {set_name or 'all sets'}"
        return report.write_report(
            TOOL,
            f"digest-{set_name or 'all'}",
            title,
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )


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


def _view_of(item: dict) -> dict:
    return item["post"] if "post" in item else item
