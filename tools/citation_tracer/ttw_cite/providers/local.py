"""Candidates from what the toolkit already holds. No network.

Sources: Bluesky, Telegram and Reddit posts whose text mentions an origin (their linked
article URLs, never the posts themselves), propagation pickups of any case with a matching
origin, archiver tracked URLs and official-watch items whose captured text mentions an
origin, and full-text search hits for the headline and the outlet attribution phrases.
Every candidate records which item pointed to it in its query field.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from ttw_cite.patterns import attribution_phrases, find_attribution, headline_in
from ttw_cite.providers.base import Candidate, OriginInfo, Outcome, SearchRecord
from ttw_cite.urls import bare_key, is_social, normalise, urls_in_text

NAME = "local"
SEARCH_LIMIT = 200


def mentions(text: str | None, origins: list[OriginInfo]) -> str | None:
    """Why a text points at an origin: 'url', 'headline' or 'attribution', else None."""
    if not text:
        return None
    low = text.lower()
    for o in origins:
        key = bare_key(o.url)
        if key and key in low:
            return "url"
    for o in origins:
        if o.headline and headline_in(o.headline, text):
            return "headline"
    for o in origins:
        if o.aliases and find_attribution(text, o.aliases):
            return "attribution"
    return None


def embed_urls(embed_json: str | None) -> list[str]:
    """External link URLs inside a Bluesky embed record (external, record-with-media)."""
    if not embed_json:
        return []
    try:
        data = json.loads(embed_json)
    except json.JSONDecodeError:
        return []
    out: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "uri" and isinstance(v, str) and v.startswith("http"):
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return out


def _link_preview(media_json: str | None) -> dict:
    try:
        media = json.loads(media_json or "{}")
    except json.JSONDecodeError:
        return {}
    lp = (media or {}).get("link_preview") if isinstance(media, dict) else None
    return lp if isinstance(lp, dict) else {}


def telegram_urls(text: str | None, links_json: str | None, media_json: str | None) -> list[str]:
    """URLs a Telegram post points at: in its text, its anchors, and its link preview."""
    out: list[str] = list(urls_in_text(text))
    try:
        links = json.loads(links_json or "[]")
    except json.JSONDecodeError:
        links = []
    for link in links if isinstance(links, list) else []:
        if isinstance(link, dict) and isinstance(link.get("url"), str):
            out.append(link["url"])
    lp = _link_preview(media_json)
    if isinstance(lp.get("url"), str):
        out.append(lp["url"])
    seen: set[str] = set()
    unique = []
    for u in out:
        if u.startswith("http") and u not in seen:
            seen.add(u)
            unique.append(u)
    return unique


class LocalProvider:
    name = NAME
    sink = None

    def __init__(self, conn: sqlite3.Connection, data_dir: Path) -> None:
        self.conn = conn
        self.data_dir = data_dir

    def available(self) -> tuple[bool, str]:
        return True, "no network; searches the local database"

    def _has_table(self, name: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
            ).fetchone()
            is not None
        )

    def _read(self, text_path: str | None) -> str:
        if not text_path:
            return ""
        try:
            return (self.data_dir / text_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def discover(
        self, origins: list[OriginInfo], days: int, langs: list[str], now: datetime
    ) -> Outcome:
        out = Outcome()
        origin_keys = {o.url_norm for o in origins}

        def keep(url: str) -> bool:
            n = normalise(url)
            return bool(n) and n not in origin_keys and not is_social(url)

        def add(url: str, via: str, **fields) -> None:
            if keep(url):
                out.candidates.append(Candidate(url=url, provider=NAME, query=via, **fields))

        for label, fn in (
            ("bsky_posts", self._bsky),
            ("telegram_posts", self._telegram),
            ("reddit_posts", self._reddit),
            ("trace_pickups", self._pickups),
            ("tracked_urls", self._tracked),
            ("watch_items", self._watch),
        ):
            if not self._has_table(label):
                continue
            before = len(out.candidates)
            try:
                fn(origins, add)
            except sqlite3.OperationalError as exc:
                out.errors.append(f"local: {label}: {exc}")
                continue
            out.searches.append(
                SearchRecord(NAME, f"scan {label}", hits=len(out.candidates) - before)
            )
        if self._has_table("search_docs"):
            self._search(origins, add, out)
        return out

    def _bsky(self, origins, add) -> None:
        rows = self.conn.execute(
            "SELECT uri, text, embed_json, created_at FROM bsky_posts"
        ).fetchall()
        for r in rows:
            blob = (r["text"] or "") + "\n" + (r["embed_json"] or "")
            why = mentions(blob, origins)
            if not why:
                continue
            for url in urls_in_text(r["text"]) + embed_urls(r["embed_json"]):
                add(url, f"bsky_post {r['uri']} ({why})", first_seen_utc=r["created_at"])

    def _telegram(self, origins, add) -> None:
        rows = self.conn.execute(
            "SELECT ref, text, links_json, media_json, posted_at FROM telegram_posts"
        ).fetchall()
        for r in rows:
            urls = telegram_urls(r["text"], r["links_json"], r["media_json"])
            blob = (r["text"] or "") + "\n" + "\n".join(urls)
            lp = _link_preview(r["media_json"])
            if lp:
                blob += "\n" + " ".join(str(v) for v in lp.values() if v)
            why = mentions(blob, origins)
            if not why:
                continue
            for url in urls:
                add(url, f"telegram_post {r['ref']} ({why})", first_seen_utc=r["posted_at"])

    def _reddit(self, origins, add) -> None:
        rows = self.conn.execute(
            "SELECT id, title, selftext, url, permalink, is_self, created_utc FROM reddit_posts"
        ).fetchall()
        for r in rows:
            blob = "\n".join(x for x in (r["title"], r["selftext"], r["url"]) if x)
            why = mentions(blob, origins)
            if not why:
                continue
            urls = urls_in_text(r["selftext"])
            if r["url"] and not r["is_self"] and "reddit.com" not in (r["url"] or ""):
                urls.insert(0, r["url"])
            for url in urls:
                add(url, f"reddit_post {r['id']} ({why})", first_seen_utc=r["created_utc"])

    def _pickups(self, origins, add) -> None:
        keys = {o.url_norm for o in origins}
        cases = self.conn.execute("SELECT id, slug, origin_url FROM trace_cases").fetchall()
        for c in cases:
            if normalise(c["origin_url"]) not in keys:
                continue
            for p in self.conn.execute(
                "SELECT * FROM trace_pickups WHERE case_id = ? ORDER BY id", (c["id"],)
            ):
                add(
                    p["url"],
                    f"trace_pickup {p['id']} (case {c['slug']})",
                    title=p["title"],
                    outlet=p["outlet"],
                    lang=p["lang"],
                    country=p["country"],
                    first_seen_utc=p["first_seen_utc"],
                )

    def _tracked(self, origins, add) -> None:
        rows = self.conn.execute(
            """SELECT t.id, t.url,
                      (SELECT c.text_path FROM captures c JOIN archiver_captures ac
                         ON ac.capture_id = c.id
                        WHERE ac.tracked_id = t.id AND c.text_path IS NOT NULL
                        ORDER BY c.captured_at DESC, c.id DESC LIMIT 1) AS text_path,
                      (SELECT MIN(c.captured_at) FROM captures c JOIN archiver_captures ac
                         ON ac.capture_id = c.id WHERE ac.tracked_id = t.id) AS first_capture
               FROM tracked_urls t ORDER BY t.id"""
        ).fetchall()
        for r in rows:
            if normalise(r["url"]) in {o.url_norm for o in origins}:
                continue
            why = mentions(self._read(r["text_path"]), origins)
            if why:
                add(r["url"], f"tracked_url {r['id']} ({why})", first_seen_utc=r["first_capture"])

    def _watch(self, origins, add) -> None:
        rows = self.conn.execute(
            """SELECT w.id, w.url, w.title, w.lang, w.published_at, w.first_seen_at, c.text_path
               FROM watch_items w LEFT JOIN captures c ON c.id = w.capture_id ORDER BY w.id"""
        ).fetchall()
        for r in rows:
            why = mentions(
                "\n".join(x for x in (r["title"], self._read(r["text_path"])) if x), origins
            )
            if why:
                add(
                    r["url"],
                    f"watch_item {r['id']} ({why})",
                    title=r["title"],
                    lang=r["lang"],
                    first_seen_utc=r["published_at"] or r["first_seen_at"],
                )

    def _search(self, origins, add, out: Outcome) -> None:
        from ttw_story.search import QueryError, Search

        search = Search(conn=self.conn, data_dir=self.data_dir)
        queries: list[str] = []
        for o in origins:
            if o.headline and len(o.headline.strip()) >= 3:
                queries.append(o.headline.strip())
            queries += attribution_phrases(o.aliases)
        seen: set[str] = set()
        for q in queries:
            if q in seen:
                continue
            seen.add(q)
            try:
                hits = search.query(q, limit=SEARCH_LIMIT)
            except QueryError as exc:
                out.searches.append(SearchRecord(NAME, f"search {q!r}", error=str(exc)))
                continue
            n = 0
            for h in hits:
                for url, when in self._hit_urls(h):
                    if normalise(url) not in {o.url_norm for o in origins} and not is_social(url):
                        n += 1
                    add(
                        url,
                        f"search {q!r} -> {h.kind} {h.ref}",
                        title=h.title or None,
                        first_seen_utc=when,
                    )
            out.searches.append(SearchRecord(NAME, f"search {q!r}", hits=n))

    def _hit_urls(self, hit) -> list[tuple[str, str | None]]:
        when = hit.when_utc or None
        if hit.kind in ("capture", "trace_pickup", "watch_item"):
            return [(hit.url, when)] if hit.url else []
        if hit.kind == "bsky_post":
            row = self.conn.execute(
                "SELECT text, embed_json FROM bsky_posts WHERE uri = ?", (hit.ref,)
            ).fetchone()
            if row is None:
                return []
            return [(u, when) for u in urls_in_text(row["text"]) + embed_urls(row["embed_json"])]
        if hit.kind == "telegram_post":
            row = self.conn.execute(
                "SELECT text, links_json, media_json FROM telegram_posts WHERE ref = ?", (hit.ref,)
            ).fetchone()
            if row is None:
                return []
            return [
                (u, when) for u in telegram_urls(row["text"], row["links_json"], row["media_json"])
            ]
        if hit.kind == "reddit_post":
            row = self.conn.execute(
                "SELECT url, selftext, is_self FROM reddit_posts WHERE id = ?", (hit.ref,)
            ).fetchone()
            if row is None:
                return []
            urls = urls_in_text(row["selftext"])
            if row["url"] and not row["is_self"] and "reddit.com" not in row["url"]:
                urls.insert(0, row["url"])
            return [(u, when) for u in urls]
        return []
