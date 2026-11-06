"""Telegram collector Python API. The CLI, the web app and the connector call this in-process.

Everything comes from the public web preview at https://t.me/s/<channel>, which Telegram
serves for channels whose owner left the preview on. No account, no API key, no
Telegram client: the collector reads the same HTML a browser would, under the shared
robots check and per-host rate limiter, and stores every page as a capture.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ttw_core import paths, report, store
from ttw_core.fetch import Fetcher, FetchResult, default_fetcher
from ttw_core.langs import page_lang
from ttw_core.timeutil import format_interval, iso_z, parse_dt, utcnow
from ttw_telegram import TOOL, digest, preview
from ttw_telegram.preview import Message, Page

MIGRATIONS = Path(__file__).parent / "migrations"

# Pages of twenty posts to walk back per channel and pull (the preview pages by post id).
MAX_PAGES = 10
# Movers compare the latest views with the newest snapshot at least this much older.
MOVER_MIN_GAP = 3600
NO_PREVIEW = (
    "no public web preview: the channel is private, does not exist, or has its preview "
    "turned off (Telegram redirects t.me/s/<channel> to the plain t.me page)"
)


# A post belongs to a set when its channel is watched there or a term of the set matched
# it. Posts, edits and removals all use this one test (alias p is telegram_posts).
_IN_SET = """(p.channel IN (SELECT username FROM telegram_watch_channels WHERE set_name = ?)
              OR EXISTS (SELECT 1 FROM telegram_matches m
                         JOIN telegram_watch_terms t ON t.id = m.term_id
                         WHERE m.ref = p.ref AND t.set_name = ?))"""


def _wrong_page(page: Page, username: str, first: bool = True) -> str | None:
    """Why a parsed page is not the preview of `username`, or None when it is. A page
    after the first may be empty: that is how paging past the oldest post ends."""
    shown = page.username
    if shown is None:
        if not first:
            return None
        return (
            "the page shows no channel and no posts: not a channel preview (a block or "
            "error page served with status 200?)"
        )
    if shown.lower() != username.lower():
        return (
            f"the preview is for @{shown.lower()}, not @{username}: the handle is an alias or "
            "was renamed; watch that handle instead"
        )
    return None


@dataclass
class PullSummary:
    new_posts: int = 0
    seen_again: int = 0
    edited_posts: int = 0
    missing_posts: int = 0
    matches: int = 0
    channels_pulled: int = 0
    requests: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class SearchSummary:
    channel: str
    query: str
    posts_seen: int = 0
    new_posts: int = 0
    requests: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class PostSummary:
    ref: str
    new: bool
    edited: bool
    capture_id: int | None


@dataclass
class ReadResult:
    """One preview page read: the parsed page (None on failure) and its capture."""

    page: Page | None
    capture_id: int | None
    result: FetchResult
    error: str | None = None


class TelegramCollector:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        fetcher: Fetcher | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._fetcher = fetcher
        self._now = now

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
        return self._fetcher

    def now(self) -> datetime:
        return self._now or utcnow()

    # reading pages with evidence ----------------------------------------------------------

    def _store_capture(self, result: FetchResult, note: str, page: Page | None) -> int:
        ext = store.ext_for(result.content_type, result.final_url)
        raw_abs = store.raw_path_for(TOOL, result.sha256, ext, result.captured_at, self.data_dir)
        store.write_raw(raw_abs, result.body)
        text_rel = None
        if page is not None:
            text_abs = store.text_path_for(raw_abs)
            store.write_text(text_abs, preview.plain_text(page))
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

    def read(
        self,
        url: str,
        note: str,
        embed: bool = False,
        expect: str | None = None,
        first: bool = True,
    ) -> ReadResult:
        """GET one preview URL and capture it, parsed or not.

        A refusal (robots, 401/403/429/451) and a network failure are recorded and
        reported, never retried here beyond the fetcher's own policy. A 200 that landed
        outside t.me/s/ means the channel has no public preview. With expect, a page
        that is not that channel's preview (no channel on it, or another channel's) is
        an error too: read as a clean pull it would look like a channel with no posts.
        The page is captured in every case; it is only returned when it can be used.
        """
        result = self.fetcher.get(url)
        page = None
        error = None
        if result.ok:
            if not embed and not preview.is_preview_url(result.final_url):
                error = NO_PREVIEW
            else:
                try:
                    page = preview.parse_page(result.body)
                except Exception as exc:  # noqa: BLE001 - lxml raises several kinds
                    error = f"unparseable page ({type(exc).__name__}: {exc})"
                if page is not None and embed and not page.messages:
                    error = "post not shown by the preview (deleted, or the channel has none)"
                elif page is not None and expect is not None:
                    error = _wrong_page(page, expect, first)
        elif result.blocked:
            error = f"refused: {result.reason or result.error or result.status}"
        elif result.status is None:
            error = result.error or result.reason or "network error"
        else:
            error = f"HTTP {result.status}"
        capture_id = self._store_capture(result, note, page)
        if error is not None and not embed:
            page = None
        return ReadResult(page, capture_id, result, error)

    # watchlist ------------------------------------------------------------------------------

    def add_term(self, query: str, set_name: str) -> sqlite3.Row:
        """Add a keyword query to a set. Idempotent on (set_name, query)."""
        query = query.strip()
        if not query:
            raise ValueError("empty query")
        self.conn.execute(
            "INSERT OR IGNORE INTO telegram_watch_terms(set_name, query, created_at) "
            "VALUES (?,?,?)",
            (set_name, query, iso_z(self.now())),
        )
        self.conn.commit()
        return self.conn.execute(
            "SELECT * FROM telegram_watch_terms WHERE set_name = ? AND query = ?",
            (set_name, query),
        ).fetchone()

    def add_channel(self, username: str, set_name: str) -> sqlite3.Row:
        """Add a channel to a set and read its preview page once (title, counters and the
        posts on that page are stored). Idempotent on (set_name, username). A channel
        without a public preview is still added; the error is kept on the channel row
        and reported again by every pull.
        """
        username = preview.normalise_username(username)
        now = iso_z(self.now())
        self.conn.execute(
            "INSERT OR IGNORE INTO telegram_watch_channels(set_name, username, created_at) "
            "VALUES (?,?,?)",
            (set_name, username, now),
        )
        self.conn.commit()
        rr = self.read(
            preview.channel_url(username), note=f"channel {username} on add", expect=username
        )
        if rr.page is not None:
            self._ingest(rr.page, rr.capture_id, now, username, None, self._terms(None))
        self._note_channel_error(username, rr.error, now)
        self.conn.commit()
        return self.conn.execute(
            """SELECT w.*, c.title, c.last_error FROM telegram_watch_channels w
               LEFT JOIN telegram_channels c ON c.username = w.username
               WHERE w.set_name = ? AND w.username = ?""",
            (set_name, username),
        ).fetchone()

    def remove_term(self, term_id: int) -> None:
        self.conn.execute("DELETE FROM telegram_matches WHERE term_id = ?", (term_id,))
        self.conn.execute("DELETE FROM telegram_watch_terms WHERE id = ?", (term_id,))
        self.conn.commit()

    def remove_channel(self, channel_id: int) -> None:
        self.conn.execute("DELETE FROM telegram_watch_channels WHERE id = ?", (channel_id,))
        self.conn.commit()

    def sets(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT set_name FROM telegram_watch_terms "
            "UNION SELECT set_name FROM telegram_watch_channels ORDER BY 1"
        ).fetchall()
        return [r[0] for r in rows]

    def watchlist(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for name in self.sets():
            out[name] = {
                "terms": self._terms(name),
                "channels": self._channels(name),
            }
        return out

    def _terms(self, set_name: str | None) -> list[sqlite3.Row]:
        if set_name is None:
            return self.conn.execute("SELECT * FROM telegram_watch_terms ORDER BY id").fetchall()
        return self.conn.execute(
            "SELECT * FROM telegram_watch_terms WHERE set_name = ? ORDER BY id", (set_name,)
        ).fetchall()

    def _channels(self, set_name: str | None) -> list[sqlite3.Row]:
        sql = """SELECT w.*, c.title, c.last_error, c.last_seen_at
                 FROM telegram_watch_channels w
                 LEFT JOIN telegram_channels c ON c.username = w.username"""
        if set_name is None:
            return self.conn.execute(sql + " ORDER BY w.id").fetchall()
        return self.conn.execute(
            sql + " WHERE w.set_name = ? ORDER BY w.id", (set_name,)
        ).fetchall()

    # storing what a page shows ------------------------------------------------------------

    def _ensure_channel(self, username: str, seen_at: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO telegram_channels(username, first_seen_at, last_seen_at) "
            "VALUES (?,?,?)",
            (username, seen_at, seen_at),
        )

    def _note_channel_error(self, username: str, error: str | None, seen_at: str) -> None:
        self._ensure_channel(username, seen_at)
        self.conn.execute(
            "UPDATE telegram_channels SET last_error = ? WHERE username = ?", (error, username)
        )

    def _store_channel(self, info: preview.ChannelInfo, capture_id: int, seen_at: str) -> None:
        self._ensure_channel(info.username, seen_at)
        self.conn.execute(
            """UPDATE telegram_channels SET title = ?, description = ?, verified = ?,
                   last_seen_at = ?, last_error = NULL, capture_id = ? WHERE username = ?""",
            (
                info.title,
                info.description,
                int(info.verified),
                seen_at,
                capture_id,
                info.username,
            ),
        )
        c = info.counters
        self.conn.execute(
            """INSERT OR IGNORE INTO telegram_channel_stats(username, snapshot_at, subscribers,
                   subscribers_raw, photos, videos, files, links, capture_id)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                info.username,
                seen_at,
                c.get("subscribers"),
                info.counters_raw.get("subscribers"),
                c.get("photos"),
                c.get("videos"),
                c.get("files"),
                c.get("links"),
                capture_id,
            ),
        )

    def _store_message(self, m: Message, capture_id: int | None, seen_at: str) -> str:
        """Insert or refresh a post and add a views row. Returns new, seen or edited."""
        self._ensure_channel(m.channel, seen_at)
        existing = self.conn.execute(
            "SELECT text, links_json, media_json FROM telegram_posts WHERE ref = ?", (m.ref,)
        ).fetchone()
        media_json = json.dumps(m.media, ensure_ascii=False) if m.media else None
        links_json = json.dumps(m.links, ensure_ascii=False) if m.links else None
        lang = page_lang(m.text) if m.text else None
        status = "seen"
        if existing is None:
            status = "new"
            self.conn.execute(
                """INSERT INTO telegram_posts(ref, channel, post_id, posted_at, text, text_html,
                       lang, author, forwarded_from, forwarded_from_url, reply_to, media_json,
                       links_json, first_seen_at, last_seen_at, capture_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    m.ref,
                    m.channel,
                    m.post_id,
                    m.posted_at,
                    m.text,
                    m.text_html,
                    lang,
                    m.author,
                    m.forwarded_from,
                    m.forwarded_from_url,
                    m.reply_to,
                    media_json,
                    links_json,
                    seen_at,
                    seen_at,
                    capture_id,
                ),
            )
        else:
            old_links = json.loads(existing["links_json"]) if existing["links_json"] else []
            old_media = json.loads(existing["media_json"]) if existing["media_json"] else {}
            what = [
                name
                for name, changed in (
                    ("text", existing["text"] != m.text),
                    ("links", preview.link_signature(old_links) != preview.link_signature(m.links)),
                    (
                        "media",
                        preview.media_signature(old_media) != preview.media_signature(m.media),
                    ),
                )
                if changed
            ]
            if what:
                status = "edited"
                self.conn.execute(
                    """INSERT INTO telegram_post_edits(ref, seen_at, old_text, new_text,
                           capture_id, what, old_links_json, new_links_json, old_media_json,
                           new_media_json) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        m.ref,
                        seen_at,
                        existing["text"],
                        m.text,
                        capture_id,
                        ", ".join(what),
                        existing["links_json"],
                        links_json,
                        existing["media_json"],
                        media_json,
                    ),
                )
            self.conn.execute(
                """UPDATE telegram_posts SET posted_at = COALESCE(?, posted_at), text = ?,
                       text_html = ?, lang = ?, author = ?, forwarded_from = ?,
                       forwarded_from_url = ?, reply_to = ?, media_json = ?, links_json = ?,
                       last_seen_at = ?, missing_since = NULL
                   WHERE ref = ?""",
                (
                    m.posted_at,
                    m.text,
                    m.text_html,
                    lang,
                    m.author,
                    m.forwarded_from,
                    m.forwarded_from_url,
                    m.reply_to,
                    media_json,
                    links_json,
                    seen_at,
                    m.ref,
                ),
            )
        self.conn.execute(
            "INSERT OR IGNORE INTO telegram_views(ref, snapshot_at, views, views_raw, capture_id) "
            "VALUES (?,?,?,?,?)",
            (m.ref, seen_at, m.views, m.views_raw, capture_id),
        )
        return status

    def _match(self, ref: str, term_id: int) -> bool:
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO telegram_matches(ref, term_id) VALUES (?, ?)", (ref, term_id)
        )
        return cur.rowcount == 1

    def _ingest(
        self,
        page: Page,
        capture_id: int | None,
        seen_at: str,
        username: str,
        since: str | None = None,
        terms: list[sqlite3.Row] | None = None,
        summary: PullSummary | None = None,
    ) -> list[Message]:
        """Store the channel block and every non-service post on a page (those posted
        before `since` are skipped). Returns the posts considered."""
        if page.channel is not None and capture_id is not None:
            self._store_channel(page.channel, capture_id, seen_at)
        stored: list[Message] = []
        for m in page.messages:
            if m.service or m.channel != username:
                continue
            if since is not None and m.posted_at is not None and m.posted_at < since:
                # outside the window, but on the page: it is shown, whatever was noted
                self.conn.execute(
                    "UPDATE telegram_posts SET last_seen_at = ?, missing_since = NULL "
                    "WHERE ref = ? AND missing_since IS NOT NULL",
                    (seen_at, m.ref),
                )
                continue
            status = self._store_message(m, capture_id, seen_at)
            stored.append(m)
            if summary is not None:
                if status == "new":
                    summary.new_posts += 1
                elif status == "edited":
                    summary.edited_posts += 1
                else:
                    summary.seen_again += 1
            for term in terms or []:
                if preview.matches_query(m.text, term["query"]) and self._match(m.ref, term["id"]):
                    if summary is not None:
                        summary.matches += 1
        return stored

    # pull -------------------------------------------------------------------------------------

    def pull(self, set_name: str | None = None, since_seconds: int = 86400) -> PullSummary:
        """Read each watched channel's preview newest first, page back to the window
        start, store posts, views, counters, edits, and term matches.

        Every post read is matched against every term on the watchlist, whichever set
        the term belongs to, so a set that holds only terms still collects the posts
        those terms find in channels watched elsewhere.

        After a channel's pages are read, a stored post whose id lies inside the range
        the pages covered but which no longer appears is marked missing (deleted or
        hidden). A post that is seen again has its mark cleared.
        """
        summary = PullSummary()
        now = self.now()
        seen_at = iso_z(now)
        since = iso_z(now - timedelta(seconds=since_seconds))
        terms = self._terms(None)
        # a channel watched in several sets is still one channel to read
        for username in dict.fromkeys(c["username"] for c in self._channels(set_name)):
            seen_refs: set[str] = set()
            lowest = None
            error = None
            before: int | None = None
            for page_no in range(1, MAX_PAGES + 1):
                rr = self.read(
                    preview.channel_url(username, before=before),
                    note=f"channel {username} page {page_no}",
                    expect=username,
                    first=before is None,
                )
                summary.requests += 1
                if rr.page is None:
                    error = rr.error
                    break
                posts = [m for m in rr.page.messages if not m.service and m.channel == username]
                for m in posts:
                    seen_refs.add(m.ref)
                    lowest = m.post_id if lowest is None else min(lowest, m.post_id)
                self._ingest(rr.page, rr.capture_id, seen_at, username, since, terms, summary)
                self.conn.commit()
                if not posts:
                    break
                oldest = min((m.posted_at for m in posts if m.posted_at), default=None)
                if oldest is not None and oldest < since:
                    break
                if rr.page.before is None:
                    break
                before = rr.page.before
            if error is not None:
                summary.errors.append(f"{username}: {error}")
                self._note_channel_error(username, error, seen_at)
                self.conn.commit()
                continue
            summary.channels_pulled += 1
            if lowest is not None:
                summary.missing_posts += self._mark_missing(username, lowest, seen_refs, seen_at)
            self.conn.commit()
        return summary

    def _mark_missing(self, username: str, lowest: int, seen: set[str], seen_at: str) -> int:
        """Mark stored posts the pages no longer show. The pages run from the newest
        post down to `lowest` without a gap, so every stored post from `lowest` upward
        should have been on them: including the newest ones, whose removal leaves no
        higher id behind to bracket them."""
        rows = self.conn.execute(
            "SELECT ref FROM telegram_posts WHERE channel = ? AND post_id >= ? "
            "AND missing_since IS NULL",
            (username, lowest),
        ).fetchall()
        n = 0
        for r in rows:
            if r["ref"] not in seen:
                self.conn.execute(
                    "UPDATE telegram_posts SET missing_since = ? WHERE ref = ?", (seen_at, r["ref"])
                )
                n += 1
        return n

    # search and single posts ---------------------------------------------------------------

    def search(self, username: str, query: str, pages: int = 1) -> SearchSummary:
        """Use the preview's own in-channel search (?q=) and store what it returns.

        Telegram decides what matches; the result pages are evidence like any other.
        A watch term with exactly this query is recorded as the match.
        """
        username = preview.normalise_username(username)
        query = query.strip()
        if not query:
            raise ValueError("empty query")
        summary = SearchSummary(channel=username, query=query)
        seen_at = iso_z(self.now())
        terms = [t for t in self._terms(None) if t["query"] == query]
        before: int | None = None
        for page_no in range(1, min(MAX_PAGES, max(1, pages)) + 1):
            rr = self.read(
                preview.channel_url(username, q=query, before=before),
                note=f"search {username} {query!r} page {page_no}",
            )
            summary.requests += 1
            if rr.page is None:
                summary.errors.append(f"{username}: {rr.error}")
                self._note_channel_error(username, rr.error, seen_at)
                self.conn.commit()
                break
            before_count = self.conn.execute("SELECT COUNT(*) FROM telegram_posts").fetchone()[0]
            stored = self._ingest(rr.page, rr.capture_id, seen_at, username, None, terms)
            after_count = self.conn.execute("SELECT COUNT(*) FROM telegram_posts").fetchone()[0]
            summary.posts_seen += len(stored)
            summary.new_posts += after_count - before_count
            self.conn.commit()  # nothing stays open while the next page is fetched
            if not stored or rr.page.before is None:
                break
            before = rr.page.before
        self.conn.commit()
        return summary

    def post(self, ref: str) -> PostSummary:
        """Capture one post through its embed view (https://t.me/<channel>/<id>?embed=1)."""
        username, post_id = preview.parse_post_ref(ref)
        seen_at = iso_z(self.now())
        rr = self.read(
            preview.embed_url(username, post_id), note=f"post {username}/{post_id}", embed=True
        )
        if rr.page is None or rr.error:
            raise LookupError(f"{username}/{post_id}: {rr.error}")
        existing = {
            r[0]
            for r in self.conn.execute(
                "SELECT ref FROM telegram_posts WHERE channel = ?", (username,)
            )
        }
        stored = self._ingest(rr.page, rr.capture_id, seen_at, username, None, self._terms(None))
        self.conn.commit()
        wanted = preview.post_ref(username, post_id)
        target = next((m for m in stored if m.ref == wanted), stored[0] if stored else None)
        if target is None:
            raise LookupError(f"{username}/{post_id}: the embed page showed no post")
        edited = (
            self.conn.execute(
                "SELECT 1 FROM telegram_post_edits WHERE ref = ? AND seen_at = ?",
                (target.ref, seen_at),
            ).fetchone()
            is not None
        )
        return PostSummary(
            ref=target.ref,
            new=target.ref not in existing,
            edited=edited,
            capture_id=rr.capture_id,
        )

    # reading -----------------------------------------------------------------------------------

    def posts(
        self,
        set_name: str | None = None,
        since_seconds: int | None = None,
        channel: str | None = None,
        limit: int = 200,
        ref: str | None = None,
    ) -> list[sqlite3.Row]:
        """Posts newest first, each with its latest views, channel title and matched terms.

        A post belongs to a set when its channel is on the set's watchlist or a term of
        the set matched it. `terms` is the matched queries joined with newlines.
        """
        sql = """
            SELECT p.*, c.title AS channel_title, v.views, v.views_raw, v.snapshot_at AS views_at,
                   (SELECT group_concat(query, char(10)) FROM (
                        SELECT t.query FROM telegram_matches m
                        JOIN telegram_watch_terms t ON t.id = m.term_id
                        WHERE m.ref = p.ref {term_set}
                        GROUP BY t.query ORDER BY MIN(t.id))) AS terms,
                   (SELECT COUNT(*) FROM telegram_post_edits e WHERE e.ref = p.ref) AS edits
            FROM telegram_posts p
            LEFT JOIN telegram_channels c ON c.username = p.channel
            LEFT JOIN telegram_views v ON v.id = (
                SELECT id FROM telegram_views WHERE ref = p.ref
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
            sql += " AND p.posted_at >= ?"
            args.append(iso_z(self.now() - timedelta(seconds=since_seconds)))
        if channel:
            sql += " AND p.channel = ?"
            args.append(preview.normalise_username(channel))
        if ref:
            sql += " AND p.ref = ?"
            args.append(ref)
        if set_name is not None:
            sql += f" AND {_IN_SET}"
            args += [set_name, set_name]
        sql += " ORDER BY p.posted_at DESC, p.post_id DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def channels(self) -> list[sqlite3.Row]:
        """Every channel ever read, with its latest counters and stored post count."""
        return self.conn.execute(
            """SELECT c.*, s.subscribers, s.subscribers_raw, s.snapshot_at AS stats_at,
                      (SELECT COUNT(*) FROM telegram_posts p WHERE p.channel = c.username) AS posts,
                      (SELECT group_concat(set_name, ', ') FROM telegram_watch_channels w
                       WHERE w.username = c.username) AS sets
               FROM telegram_channels c
               LEFT JOIN telegram_channel_stats s ON s.id = (
                   SELECT id FROM telegram_channel_stats WHERE username = c.username
                   ORDER BY snapshot_at DESC, id DESC LIMIT 1)
               ORDER BY c.username"""
        ).fetchall()

    def channel_stats(self, username: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM telegram_channel_stats WHERE username = ? ORDER BY snapshot_at, id",
            (preview.normalise_username(username),),
        ).fetchall()

    def edits(self, since_seconds: int | None = None, set_name: str | None = None) -> list:
        sql = """SELECT e.*, p.channel, p.posted_at FROM telegram_post_edits e
                 JOIN telegram_posts p ON p.ref = e.ref WHERE 1 = 1"""
        args: list[object] = []
        if since_seconds is not None:
            sql += " AND e.seen_at >= ?"
            args.append(iso_z(self.now() - timedelta(seconds=since_seconds)))
        if set_name is not None:
            sql += f" AND {_IN_SET}"
            args += [set_name, set_name]
        sql += " ORDER BY e.seen_at DESC, e.id DESC"
        return self.conn.execute(sql, args).fetchall()

    def missing(self, since_seconds: int | None = None, set_name: str | None = None) -> list:
        sql = "SELECT p.* FROM telegram_posts p WHERE p.missing_since IS NOT NULL"
        args: list[object] = []
        if since_seconds is not None:
            sql += " AND p.missing_since >= ?"
            args.append(iso_z(self.now() - timedelta(seconds=since_seconds)))
        if set_name is not None:
            sql += f" AND {_IN_SET}"
            args += [set_name, set_name]
        sql += " ORDER BY p.missing_since DESC, p.post_id DESC"
        return self.conn.execute(sql, args).fetchall()

    def movers(self, rows: list[sqlite3.Row]) -> list[dict]:
        """Posts whose views rose most since the previous snapshot (the newest one at
        least MOVER_MIN_GAP seconds older than the latest, else the one just before)."""
        out: list[dict] = []
        for row in rows:
            latest = self.conn.execute(
                "SELECT snapshot_at, views FROM telegram_views WHERE ref = ? "
                "ORDER BY snapshot_at DESC, id DESC LIMIT 1",
                (row["ref"],),
            ).fetchone()
            if latest is None or latest["views"] is None:
                continue
            cutoff = iso_z(parse_dt(latest["snapshot_at"]) - timedelta(seconds=MOVER_MIN_GAP))
            previous = self.conn.execute(
                "SELECT snapshot_at, views FROM telegram_views WHERE ref = ? AND snapshot_at <= ? "
                "AND views IS NOT NULL ORDER BY snapshot_at DESC, id DESC LIMIT 1",
                (row["ref"], cutoff),
            ).fetchone()
            if previous is None:
                previous = self.conn.execute(
                    "SELECT snapshot_at, views FROM telegram_views WHERE ref = ? "
                    "AND views IS NOT NULL ORDER BY snapshot_at DESC, id DESC LIMIT 1 OFFSET 1",
                    (row["ref"],),
                ).fetchone()
            if previous is None:
                continue
            delta = int(latest["views"]) - int(previous["views"])
            if delta <= 0:
                continue
            out.append(
                {
                    **dict(row),
                    "views": latest["views"],
                    "delta": delta,
                    "previous_views": previous["views"],
                    "previous_at": previous["snapshot_at"],
                }
            )
        out.sort(key=lambda m: (m["delta"], m["posted_at"] or ""), reverse=True)
        return out

    def subscriber_change(self, username: str) -> dict | None:
        """Latest subscriber count and the change since the newest snapshot at least an
        hour older (or the one just before), or None without a reading."""
        rows = self.conn.execute(
            "SELECT snapshot_at, subscribers FROM telegram_channel_stats WHERE username = ? "
            "AND subscribers IS NOT NULL ORDER BY snapshot_at DESC, id DESC",
            (username,),
        ).fetchall()
        if not rows:
            return None
        latest = rows[0]
        cutoff = iso_z(parse_dt(latest["snapshot_at"]) - timedelta(seconds=MOVER_MIN_GAP))
        previous = next((r for r in rows[1:] if r["snapshot_at"] <= cutoff), None)
        if previous is None and len(rows) > 1:
            previous = rows[1]
        return {
            "subscribers": latest["subscribers"],
            "at": latest["snapshot_at"],
            "delta": (latest["subscribers"] - previous["subscribers"]) if previous else None,
            "previous_at": previous["snapshot_at"] if previous else None,
        }

    # digest -------------------------------------------------------------------------------------

    def digest_markdown(
        self, set_name: str | None = None, since_seconds: int = 86400
    ) -> tuple[str, dict, dict]:
        """Render the digest body. Returns (body, params, counts) like Archiver.report_markdown."""
        end = self.now()
        start = end - timedelta(seconds=since_seconds)
        names = [set_name] if set_name is not None else self.sets()
        sections: list[str] = []
        # a post in two sets is one post: the header counts each thing once
        seen_posts: set[str] = set()
        seen_matched: set[str] = set()
        seen_edits: set[int] = set()
        seen_missing: set[str] = set()
        seen_movers: set[str] = set()
        for name in names:
            channels = self._channels(name)
            terms = self._terms(name)
            rows = self.posts(name, since_seconds=since_seconds, limit=10_000)
            movers = self.movers(rows)
            edits = self.edits(since_seconds, name)
            missing = self.missing(since_seconds, name)
            subs = {c["username"]: self.subscriber_change(c["username"]) for c in channels}
            seen_posts |= {r["ref"] for r in rows}
            seen_matched |= {r["ref"] for r in rows if r["terms"]}
            seen_edits |= {e["id"] for e in edits}
            seen_missing |= {m["ref"] for m in missing}
            seen_movers |= {m["ref"] for m in movers}
            sections.append(
                digest.render_set(
                    name, channels, terms, rows, movers, edits, missing, subs, start, end
                )
            )
        if not sections:
            sections.append(
                "No sets on the watchlist. Add channels with `ttw-telegram watchlist add-channel`."
            )
        params = {
            "set": set_name or "all sets",
            "window": format_interval(since_seconds),
            "window start": iso_z(start),
            "window end": iso_z(end),
        }
        counts = {
            "sets": len(names),
            "posts in window": len(seen_posts),
            "posts matching a term": len(seen_matched),
            "edited posts": len(seen_edits),
            "posts no longer shown": len(seen_missing),
            "movers": len(seen_movers),
        }
        return "\n".join(sections), params, counts

    def write_digest(self, set_name: str | None = None, since_seconds: int = 86400) -> Path:
        body, params, counts = self.digest_markdown(set_name, since_seconds)
        title = f"Telegram digest: {set_name or 'all sets'}"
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
