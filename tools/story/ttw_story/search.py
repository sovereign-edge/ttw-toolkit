"""Cross-tool full-text search over everything the toolkit stored.

One FTS5 table (trigram tokenizer) holds a document per capture text, Bluesky post,
Telegram post, Reddit post and comment, official item, tracer claim and pickup, and
Markdown report.
Indexing is incremental: a document is rewritten only when its content hash changed.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from ttw_core import paths, store
from ttw_core.timeutil import iso_z, parse_dt, utcnow
from ttw_story import MIGRATIONS

KINDS = (
    "capture",
    "bsky_post",
    "telegram_post",
    "reddit_post",
    "reddit_comment",
    "watch_item",
    "trace_claim",
    "trace_pickup",
    "report",
)
MIN_QUERY_CHARS = 3
TITLE_MAX = 200
_OPERATOR_RE = re.compile(r'["()*]|\b(?:AND|OR|NOT|NEAR)\b')
_PHRASE_RE = re.compile(r'"([^"]*)"')
_RUN_AT_RE = re.compile(r"^- Run at: (\S+)", re.MULTILINE)
MARK = chr(0xE000)  # private-use marker around matches, replaced by ** in the snippet
SNIPPET_CONTEXT = 90


@dataclass
class Doc:
    kind: str
    ref: str
    tool: str
    title: str
    url: str
    when_utc: str
    body: str

    def content_hash(self) -> str:
        parts = "\n".join([self.title, self.url, self.when_utc, self.body])
        return hashlib.sha256(parts.encode("utf-8")).hexdigest()


@dataclass
class IndexSummary:
    added: int = 0
    updated: int = 0
    skipped: int = 0
    removed: int = 0
    by_kind: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return self.added + self.updated + self.skipped

    def count(self, kind: str, outcome: str) -> None:
        setattr(self, outcome, getattr(self, outcome) + 1)
        bucket = self.by_kind.setdefault(kind, {"added": 0, "updated": 0, "skipped": 0})
        bucket[outcome] += 1


@dataclass
class Hit:
    kind: str
    ref: str
    tool: str
    title: str
    url: str
    when_utc: str
    snippet: str
    link: str


class QueryError(ValueError):
    """The query cannot be run: too short for trigram search or bad FTS5 syntax."""


def prepare_query(text: str) -> str:
    """Quote plain text as one phrase; pass FTS5 syntax through when operators are used."""
    text = (text or "").strip()
    if not text:
        raise QueryError("Empty query.")
    if _OPERATOR_RE.search(text):
        phrases = _PHRASE_RE.findall(text)
        if any(0 < len(p.strip()) < MIN_QUERY_CHARS for p in phrases):
            raise QueryError(
                f"Every quoted phrase needs at least {MIN_QUERY_CHARS} characters (trigram search)."
            )
        return text
    if len(text) < MIN_QUERY_CHARS:
        raise QueryError(f"The query needs at least {MIN_QUERY_CHARS} characters (trigram search).")
    return '"' + text.replace('"', '""') + '"'


def make_snippet(body_hl: str, title_hl: str = "", context: int = SNIPPET_CONTEXT) -> str:
    """A window of text around the first match, matches wrapped in ** for Markdown."""
    body_hl, title_hl = body_hl or "", title_hl or ""
    text = title_hl if MARK in title_hl and MARK not in body_hl else body_hl or title_hl
    text = " ".join(text.split())
    pos = text.find(MARK)
    if pos < 0:
        return (text[: 2 * context] + " ...") if len(text) > 2 * context else text
    end = text.find(MARK, pos + 1)
    end = end + 1 if end >= 0 else pos + 1
    start = max(0, pos - context)
    stop = min(len(text), end + context)
    out = text[start:stop]
    # never cut a marker pair in half
    if out.count(MARK) % 2:
        out = text[start : text.find(MARK, stop) + 1] if text.find(MARK, stop) >= 0 else out
    out = out.replace(MARK, "**")
    return ("... " if start > 0 else "") + out + (" ..." if stop < len(text) else "")


def first_line(text: str, limit: int = TITLE_MAX) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= limit else line[: limit - 3].rstrip() + "..."
    return ""


def bsky_link(uri: str, handle: str) -> str:
    rkey = uri.rsplit("/", 1)[-1]
    return f"https://bsky.app/profile/{handle}/post/{rkey}"


def telegram_link(ref: str) -> str:
    return f"https://t.me/{ref}"


def reddit_link(permalink: str | None) -> str:
    p = permalink or ""
    return p if p.startswith("http") else "https://www.reddit.com" + p


def url_keys(url: str) -> tuple[str, str, str]:
    """(url without scheme or trailing slash, domain without www., last path segment)."""
    parts = urlsplit(url.strip())
    host = (parts.netloc or "").lower()
    host = host[4:] if host.startswith("www.") else host
    path = parts.path.rstrip("/")
    bare = (host + path).lower()
    slug = path.rsplit("/", 1)[-1] if path else ""
    return bare, host, slug


class Search:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._now = now

    def now(self) -> datetime:
        return self._now or utcnow()

    # indexing --------------------------------------------------------------------------

    def _has_table(self, name: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        return row is not None

    def _read_text(self, text_path: str | None) -> str:
        if not text_path:
            return ""
        path = self.data_dir / text_path
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def documents(self, kinds: tuple[str, ...] = KINDS) -> Iterator[Doc]:
        for kind in kinds:
            yield from getattr(self, f"_docs_{kind}")()

    def _docs_capture(self) -> Iterator[Doc]:
        if not self._has_table("captures"):
            return
        rows = self.conn.execute(
            "SELECT id, tool, final_url, captured_at, text_path FROM captures "
            "WHERE text_path IS NOT NULL AND text_path != '' ORDER BY id"
        ).fetchall()
        for r in rows:
            body = self._read_text(r["text_path"])
            if not body.strip():
                continue
            yield Doc(
                "capture",
                str(r["id"]),
                r["tool"],
                first_line(body),
                r["final_url"] or "",
                r["captured_at"] or "",
                body,
            )

    def _docs_bsky_post(self) -> Iterator[Doc]:
        if not self._has_table("bsky_posts"):
            return
        rows = self.conn.execute(
            "SELECT uri, author_handle, created_at, indexed_at, first_seen_at, text "
            "FROM bsky_posts ORDER BY created_at"
        ).fetchall()
        for r in rows:
            when = r["created_at"] or r["indexed_at"] or r["first_seen_at"] or ""
            head = first_line(r["text"], 120)
            title = f"@{r['author_handle']}" + (f": {head}" if head else "")
            yield Doc(
                "bsky_post",
                r["uri"],
                "bsky-monitor",
                title,
                bsky_link(r["uri"], r["author_handle"]),
                when,
                r["text"] or "",
            )

    def _docs_telegram_post(self) -> Iterator[Doc]:
        if not self._has_table("telegram_posts"):
            return
        rows = self.conn.execute(
            "SELECT ref, channel, posted_at, first_seen_at, text, links_json, media_json "
            "FROM telegram_posts ORDER BY posted_at, post_id"
        ).fetchall()
        for r in rows:
            body = r["text"] or ""
            extra = _telegram_extra(r["links_json"], r["media_json"])
            if extra:
                body = (body + "\n\n" + extra).strip()
            if not body.strip():
                continue
            head = first_line(r["text"] or "", 120)
            title = f"@{r['channel']}" + (f": {head}" if head else f" post {r['ref']}")
            yield Doc(
                "telegram_post",
                r["ref"],
                "telegram-collector",
                title,
                telegram_link(r["ref"]),
                r["posted_at"] or r["first_seen_at"] or "",
                body,
            )

    def _docs_reddit_post(self) -> Iterator[Doc]:
        if not self._has_table("reddit_posts"):
            return
        rows = self.conn.execute(
            "SELECT id, subreddit, title, selftext, permalink, url, created_utc "
            "FROM reddit_posts ORDER BY created_utc"
        ).fetchall()
        for r in rows:
            body = r["title"] or ""
            if r["selftext"]:
                body += "\n\n" + r["selftext"]
            if r["url"]:
                body += "\n" + r["url"]
            yield Doc(
                "reddit_post",
                r["id"],
                "reddit-collector",
                f"r/{r['subreddit']}: {r['title']}",
                reddit_link(r["permalink"]),
                r["created_utc"] or "",
                body,
            )

    def _docs_reddit_comment(self) -> Iterator[Doc]:
        if not self._has_table("reddit_comments"):
            return
        rows = self.conn.execute(
            "SELECT c.id, c.body, c.created_utc, p.title, p.permalink, p.subreddit "
            "FROM reddit_comments c JOIN reddit_posts p ON p.id = c.post_id "
            "ORDER BY c.created_utc"
        ).fetchall()
        for r in rows:
            if not (r["body"] or "").strip():
                continue
            yield Doc(
                "reddit_comment",
                r["id"],
                "reddit-collector",
                f"comment on r/{r['subreddit']}: {r['title']}",
                reddit_link(r["permalink"]),
                r["created_utc"] or "",
                r["body"],
            )

    def _docs_watch_item(self) -> Iterator[Doc]:
        if not self._has_table("watch_items"):
            return
        rows = self.conn.execute(
            "SELECT w.id, w.source, w.url, w.title, w.published_at, w.first_seen_at, "
            "c.text_path FROM watch_items w LEFT JOIN captures c ON c.id = w.capture_id "
            "ORDER BY w.id"
        ).fetchall()
        for r in rows:
            body = self._read_text(r["text_path"])
            title = r["title"] or r["url"]
            yield Doc(
                "watch_item",
                str(r["id"]),
                "official-watch",
                f"[{r['source']}] {title}",
                r["url"],
                r["published_at"] or r["first_seen_at"] or "",
                body or title,
            )

    def _docs_trace_claim(self) -> Iterator[Doc]:
        if not self._has_table("trace_claims"):
            return
        rows = self.conn.execute(
            "SELECT c.slug, c.origin_url, c.created_at, k.claim_id, k.text "
            "FROM trace_claims k JOIN trace_cases c ON c.id = k.case_id "
            "ORDER BY c.id, k.claim_id"
        ).fetchall()
        for r in rows:
            yield Doc(
                "trace_claim",
                f"{r['slug']}/{r['claim_id']}",
                "propagation-tracer",
                f"{r['slug']} claim {r['claim_id']}",
                r["origin_url"],
                r["created_at"] or "",
                r["text"],
            )

    def _docs_trace_pickup(self) -> Iterator[Doc]:
        if not self._has_table("trace_pickups"):
            return
        rows = self.conn.execute(
            "SELECT p.id, p.url, p.title, p.outlet, p.first_seen_utc, p.created_at, "
            "c.text_path FROM trace_pickups p LEFT JOIN captures c ON c.id = p.capture_id "
            "ORDER BY p.id"
        ).fetchall()
        for r in rows:
            body = self._read_text(r["text_path"])
            title = r["title"] or first_line(body) or r["url"]
            yield Doc(
                "trace_pickup",
                str(r["id"]),
                "propagation-tracer",
                f"{r['outlet'] or ''}: {title}".lstrip(": "),
                r["url"],
                r["first_seen_utc"] or r["created_at"] or "",
                body or title,
            )

    def _docs_report(self) -> Iterator[Doc]:
        base = self.data_dir / "reports"
        if not base.is_dir():
            return
        for path in sorted(base.glob("*/*.md")):
            if not path.is_file() or path.name.startswith("."):
                continue
            body = path.read_text(encoding="utf-8", errors="replace")
            m = _RUN_AT_RE.search(body)
            when = parse_dt(m.group(1)) if m else None
            if when is None:
                when = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            title = first_line(body).lstrip("# ").strip() or path.name
            yield Doc(
                "report",
                f"{path.parent.name}/{path.name}",
                path.parent.name,
                title,
                "",
                iso_z(when),
                body,
            )

    def index(self, full: bool = False) -> IndexSummary:
        summary = IndexSummary()
        conn = self.conn
        if full:
            conn.execute("DELETE FROM search_docs")
            conn.execute("DELETE FROM search_indexed")
            known: dict[tuple[str, str], str] = {}
        else:
            known = {
                (r["kind"], r["ref"]): r["content_sha256"]
                for r in conn.execute("SELECT kind, ref, content_sha256 FROM search_indexed")
            }
        stamp = iso_z(self.now())
        current: set[tuple[str, str]] = set()
        for doc in self.documents():
            digest = doc.content_hash()
            key = (doc.kind, doc.ref)
            current.add(key)
            previous = known.get(key)
            if previous == digest:
                summary.count(doc.kind, "skipped")
                continue
            if previous is not None:
                conn.execute(
                    "DELETE FROM search_docs WHERE kind = ? AND ref = ?", (doc.kind, doc.ref)
                )
            conn.execute(
                "INSERT INTO search_docs(kind, ref, tool, title, url, when_utc, body) "
                "VALUES (?,?,?,?,?,?,?)",
                (doc.kind, doc.ref, doc.tool, doc.title, doc.url, doc.when_utc, doc.body),
            )
            conn.execute(
                "INSERT INTO search_indexed(kind, ref, indexed_at, content_sha256) "
                "VALUES (?,?,?,?) ON CONFLICT(kind, ref) DO UPDATE SET "
                "indexed_at = excluded.indexed_at, content_sha256 = excluded.content_sha256",
                (doc.kind, doc.ref, stamp, digest),
            )
            summary.count(doc.kind, "updated" if previous is not None else "added")
        # A document that is no longer produced (a post edited down to nothing, a
        # report that was deleted) must not keep answering searches with its old text.
        for kind, ref in set(known) - current:
            conn.execute("DELETE FROM search_docs WHERE kind = ? AND ref = ?", (kind, ref))
            conn.execute("DELETE FROM search_indexed WHERE kind = ? AND ref = ?", (kind, ref))
            summary.removed += 1
        conn.commit()
        return summary

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT kind, COUNT(*) AS n FROM search_indexed GROUP BY kind ORDER BY kind"
        ).fetchall()
        return {r["kind"]: int(r["n"]) for r in rows}

    # querying --------------------------------------------------------------------------

    def _match(
        self,
        fts_query: str,
        kind: str | None = None,
        tool: str | None = None,
        since_seconds: int | None = None,
        limit: int = 30,
    ) -> list[sqlite3.Row]:
        """Rows matching an FTS5 query, best first. Title and body come back with the
        matches wrapped in markers so a snippet can be cut around the first one."""
        sql = (
            "SELECT kind, ref, tool, url, when_utc, "
            "highlight(search_docs, 3, ?, ?) AS title_hl, "
            "highlight(search_docs, 6, ?, ?) AS body_hl "
            "FROM search_docs WHERE search_docs MATCH ?"
        )
        args: list[object] = [MARK, MARK, MARK, MARK, fts_query]
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        if tool:
            sql += " AND tool = ?"
            args.append(tool)
        if since_seconds is not None:
            sql += " AND when_utc >= ?"
            args.append(iso_z(self.now() - timedelta(seconds=since_seconds)))
        sql += " ORDER BY rank LIMIT ?"
        args.append(int(limit))
        try:
            return self.conn.execute(sql, args).fetchall()
        except sqlite3.OperationalError as exc:
            raise QueryError(f"Bad FTS5 query {fts_query!r}: {exc}") from exc

    def query(
        self,
        text: str,
        kind: str | None = None,
        tool: str | None = None,
        since_seconds: int | None = None,
        limit: int = 30,
    ) -> list[Hit]:
        fts_query = prepare_query(text)
        rows = self._match(fts_query, kind, tool, since_seconds, limit)
        return [
            Hit(
                r["kind"],
                r["ref"],
                r["tool"],
                r["title_hl"].replace(MARK, ""),
                r["url"],
                r["when_utc"],
                make_snippet(r["body_hl"], r["title_hl"]),
                self.link_for(r["kind"], r["ref"], r["url"]),
            )
            for r in rows
        ]

    def link_for(self, kind: str, ref: str, url: str = "") -> str:
        """An app path when the document has a page, else its external URL."""
        if kind == "capture":
            if self._has_table("archiver_captures"):
                row = self.conn.execute(
                    "SELECT tracked_id FROM archiver_captures WHERE capture_id = ?", (int(ref),)
                ).fetchone()
                if row is not None:
                    return f"/archiver/{row['tracked_id']}"
            return url
        if kind == "reddit_post":
            return f"/reddit/{ref}"
        if kind == "telegram_post":
            return f"/telegram?channel={ref.split('/', 1)[0]}&ref={ref}"
        if kind == "reddit_comment":
            row = self.conn.execute(
                "SELECT post_id FROM reddit_comments WHERE id = ?", (ref,)
            ).fetchone()
            return f"/reddit/{row['post_id']}" if row is not None else url
        if kind == "watch_item":
            return "/watch"
        if kind == "trace_claim":
            return f"/trace/{ref.split('/', 1)[0]}"
        if kind == "trace_pickup":
            row = self.conn.execute(
                "SELECT c.slug FROM trace_pickups p JOIN trace_cases c ON c.id = p.case_id "
                "WHERE p.id = ?",
                (int(ref),),
            ).fetchone()
            return f"/trace/{row['slug']}" if row is not None else url
        if kind == "report":
            return f"/reports/{ref}"
        return url


def _telegram_extra(links_json: str | None, media_json: str | None) -> str:
    """Link URLs and the link preview of a Telegram post, so a search for an article's
    URL or headline finds the posts that carried it."""
    import json

    parts: list[str] = []
    try:
        for link in json.loads(links_json or "[]"):
            if isinstance(link, dict) and link.get("url"):
                parts.append(link["url"])
    except json.JSONDecodeError:
        pass
    try:
        lp = (json.loads(media_json or "{}") or {}).get("link_preview") or {}
    except json.JSONDecodeError:
        lp = {}
    for key in ("title", "description", "url"):
        if lp.get(key) and lp[key] not in parts:
            parts.append(lp[key])
    return "\n".join(parts)
