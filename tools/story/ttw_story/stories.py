"""Stories: one slug that groups tracked URLs, captures, posts, official items, tracer
cases and pickups, and reports from every tool, with a cross-tool timeline and report."""

from __future__ import annotations

import csv
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ttw_core import paths, report, store
from ttw_core.timeutil import iso_z, utcnow
from ttw_story import MIGRATIONS, TOOL
from ttw_story.search import Search, bsky_link, first_line, reddit_link, telegram_link, url_keys

LINK_KINDS = (
    "tracked_url",
    "capture",
    "bsky_post",
    "telegram_post",
    "reddit_post",
    "watch_item",
    "trace_case",
    "trace_pickup",
    "report",
)
# Search document kinds that auto-link considers, mapped to the link kind they become.
AUTO_KINDS = {
    "bsky_post": "bsky_post",
    "telegram_post": "telegram_post",
    "reddit_post": "reddit_post",
    "reddit_comment": "reddit_post",
    "watch_item": "watch_item",
    "trace_pickup": "trace_pickup",
    "capture": "capture",
}
# Captures made by these tools are API responses whose content is the posts themselves;
# auto-link links the posts, not the response files.
AUTO_SKIP_CAPTURE_TOOLS = ("bsky-monitor", "telegram-collector", "reddit-collector")
TIMELINE_COLUMNS = ["when_utc", "kind", "tool", "title", "detail", "url", "link"]
TOP_PER_HOUR = 3
MIN_TERM_CHARS = 3


@dataclass
class AutoLinkSummary:
    linked: list[dict] = field(default_factory=list)
    already: int = 0
    skipped: int = 0
    queries: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _clip(text: str | None, limit: int = 160) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _hour(when: str) -> str:
    return (when[:13] + ":00Z") if when and len(when) >= 13 else ""


class Stories:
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
        self.search = Search(conn=self.conn, data_dir=self.data_dir, now=now)

    def now(self) -> datetime:
        return self._now or utcnow()

    def _has_table(self, name: str) -> bool:
        return self.search._has_table(name)

    # stories ---------------------------------------------------------------------------

    def new(self, slug: str, title: str, notes: str | None = None) -> sqlite3.Row:
        slug = slug.strip()
        if not slug or "/" in slug or " " in slug:
            raise ValueError("A slug is one word without slashes, for example ai-ship.")
        if not title.strip():
            raise ValueError("A title is needed.")
        if self.get(slug) is not None:
            raise ValueError(f"Story {slug!r} already exists.")
        self.conn.execute(
            "INSERT INTO stories(slug, title, created_at, notes) VALUES (?,?,?,?)",
            (slug, title.strip(), iso_z(self.now()), (notes or "").strip() or None),
        )
        self.conn.commit()
        return self.get(slug)

    def get(self, slug: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM stories WHERE slug = ?", (slug,)).fetchone()

    def _require(self, slug: str) -> sqlite3.Row:
        row = self.get(slug)
        if row is None:
            raise LookupError(
                f"No story {slug!r}. Create it with: ttw-story new {slug} --title ..."
            )
        return row

    def list(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM story_links l WHERE l.story_id = s.id) AS n_links "
            "FROM stories s ORDER BY s.created_at DESC, s.id DESC"
        ).fetchall()

    # links -----------------------------------------------------------------------------

    def link(
        self, slug: str, kind: str, ref: str, note: str | None = None, source: str = "manual"
    ) -> tuple[dict, bool]:
        """Attach one thing to a story. Returns (link, created); linking twice is a no-op."""
        story = self._require(slug)
        if kind not in LINK_KINDS:
            raise ValueError(f"Unknown kind {kind!r}; one of {', '.join(LINK_KINDS)}.")
        if source not in ("manual", "auto"):
            raise ValueError("source is manual or auto")
        ref = str(ref).strip()
        self.describe(kind, ref)  # raises LookupError when the reference does not exist
        existing = self.conn.execute(
            "SELECT * FROM story_links WHERE story_id = ? AND kind = ? AND ref = ?",
            (story["id"], kind, ref),
        ).fetchone()
        if existing is not None:
            return self._link_dict(existing), False
        cur = self.conn.execute(
            "INSERT INTO story_links(story_id, kind, ref, note, added_at, source) "
            "VALUES (?,?,?,?,?,?)",
            (story["id"], kind, ref, (note or "").strip() or None, iso_z(self.now()), source),
        )
        self.conn.commit()
        row = self.conn.execute(
            "SELECT * FROM story_links WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return self._link_dict(row), True

    def unlink(self, slug: str, kind: str, ref: str) -> bool:
        story = self._require(slug)
        cur = self.conn.execute(
            "DELETE FROM story_links WHERE story_id = ? AND kind = ? AND ref = ?",
            (story["id"], kind, str(ref).strip()),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def links(self, slug: str, kind: str | None = None) -> list[dict]:
        story = self._require(slug)
        sql = "SELECT * FROM story_links WHERE story_id = ?"
        args: list[object] = [story["id"]]
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        sql += " ORDER BY kind, id"
        return [self._link_dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def _link_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        try:
            d.update(self.describe(row["kind"], row["ref"]))
        except LookupError:
            d.update({"title": f"(missing {row['kind']} {row['ref']})", "url": "", "link": ""})
        return d

    def describe(self, kind: str, ref: str) -> dict:
        """title, url and app link for a reference; LookupError when it does not exist."""
        missing = LookupError(f"No {kind} with reference {ref!r}.")
        conn = self.conn
        if kind == "tracked_url":
            if not self._has_table("tracked_urls"):
                raise missing
            r = conn.execute(
                "SELECT * FROM tracked_urls WHERE id = ?", (self._int(ref),)
            ).fetchone()
            if r is None:
                raise missing
            return {
                "title": r["label"] or r["url"],
                "url": r["url"],
                "link": f"/archiver/{r['id']}",
            }
        if kind == "capture":
            r = conn.execute("SELECT * FROM captures WHERE id = ?", (self._int(ref),)).fetchone()
            if r is None:
                raise missing
            title = f"{r['tool']} capture {r['id']}: " + (
                first_line(self.search._read_text(r["text_path"]), 100) or r["final_url"]
            )
            return {
                "title": title,
                "url": r["final_url"],
                "link": self.search.link_for("capture", str(r["id"]), r["final_url"]),
            }
        if kind == "bsky_post":
            if not self._has_table("bsky_posts"):
                raise missing
            r = conn.execute("SELECT * FROM bsky_posts WHERE uri = ?", (ref,)).fetchone()
            if r is None:
                raise missing
            url = bsky_link(r["uri"], r["author_handle"])
            return {
                "title": f"@{r['author_handle']}: {_clip(r['text'], 120)}",
                "url": url,
                "link": url,
            }
        if kind == "telegram_post":
            if not self._has_table("telegram_posts"):
                raise missing
            r = conn.execute("SELECT * FROM telegram_posts WHERE ref = ?", (ref,)).fetchone()
            if r is None:
                raise missing
            return {
                "title": f"@{r['channel']}: {_clip(r['text'], 120) or 'post ' + r['ref']}",
                "url": telegram_link(r["ref"]),
                "link": self.search.link_for("telegram_post", r["ref"]),
            }
        if kind == "reddit_post":
            if not self._has_table("reddit_posts"):
                raise missing
            r = conn.execute("SELECT * FROM reddit_posts WHERE id = ?", (ref,)).fetchone()
            if r is None:
                raise missing
            return {
                "title": f"r/{r['subreddit']}: {r['title']}",
                "url": reddit_link(r["permalink"]),
                "link": f"/reddit/{r['id']}",
            }
        if kind == "watch_item":
            if not self._has_table("watch_items"):
                raise missing
            r = conn.execute("SELECT * FROM watch_items WHERE id = ?", (self._int(ref),)).fetchone()
            if r is None:
                raise missing
            return {
                "title": f"[{r['source']}] {r['title'] or r['url']}",
                "url": r["url"],
                "link": "/watch",
            }
        if kind == "trace_case":
            if not self._has_table("trace_cases"):
                raise missing
            r = conn.execute("SELECT * FROM trace_cases WHERE slug = ?", (ref,)).fetchone()
            if r is None:
                raise missing
            return {
                "title": f"case {r['slug']}: {r['origin_url']}",
                "url": r["origin_url"],
                "link": f"/trace/{r['slug']}",
            }
        if kind == "trace_pickup":
            if not self._has_table("trace_pickups"):
                raise missing
            r = conn.execute(
                "SELECT p.*, c.slug FROM trace_pickups p JOIN trace_cases c ON c.id = p.case_id "
                "WHERE p.id = ?",
                (self._int(ref),),
            ).fetchone()
            if r is None:
                raise missing
            return {
                "title": f"{r['outlet'] or ''}: {r['title'] or r['url']}".lstrip(": "),
                "url": r["url"],
                "link": f"/trace/{r['slug']}",
            }
        if kind == "report":
            base = (self.data_dir / "reports").resolve()
            path = (base / ref).resolve()
            if "/" not in ref or not str(path).startswith(str(base)) or not path.is_file():
                raise missing
            head = first_line(path.read_text(encoding="utf-8", errors="replace")).lstrip("# ")
            return {"title": head or ref, "url": "", "link": f"/reports/{ref}"}
        raise ValueError(f"Unknown kind {kind!r}; one of {', '.join(LINK_KINDS)}.")

    @staticmethod
    def _int(ref: str) -> int:
        try:
            return int(str(ref).strip())
        except ValueError as exc:
            raise LookupError(f"Reference {ref!r} should be a numeric id.") from exc

    # auto-link -------------------------------------------------------------------------

    def auto_link(
        self, slug: str, urls: list[str] | None = None, terms: list[str] | None = None
    ) -> AutoLinkSummary:
        """Link everything in the search index whose text or URL contains one of the URLs
        (full URL, or domain plus path slug) or terms. Run 'ttw-search index' first."""
        self._require(slug)
        summary = AutoLinkSummary()
        queries: list[tuple[str, str]] = []  # (label, fts query)
        for url in urls or []:
            url = url.strip()
            if not url:
                continue
            bare, host, path_slug = url_keys(url)
            if len(bare) >= MIN_TERM_CHARS:
                queries.append((f"url {url}", '"' + bare.replace('"', '""') + '"'))
            if host and len(path_slug) >= MIN_TERM_CHARS:
                queries.append((f"domain+slug {host} {path_slug}", f'"{host}" AND "{path_slug}"'))
        for term in terms or []:
            term = term.strip()
            if not term:
                continue
            if len(term) < MIN_TERM_CHARS:
                summary.notes.append(
                    f"term {term!r} skipped: shorter than {MIN_TERM_CHARS} characters"
                )
                continue
            queries.append((f"term {term}", '"' + term.replace('"', '""') + '"'))
        summary.queries = [q for _, q in queries]

        # (link kind, ref) -> {matched: [labels], title}
        found: dict[tuple[str, str], dict] = {}
        capture_tools: dict[str, str] = {}
        promoted: dict[str, set[str]] = {}  # tracked_url ref -> capture ids it came from
        for label, fts in queries:
            for r in self.search._match(fts, limit=5000):
                if r["kind"] not in AUTO_KINDS:
                    continue
                link_kind, ref = AUTO_KINDS[r["kind"]], r["ref"]
                if r["kind"] == "reddit_comment":
                    post = self.conn.execute(
                        "SELECT post_id FROM reddit_comments WHERE id = ?", (ref,)
                    ).fetchone()
                    if post is None:
                        continue
                    ref = post["post_id"]
                if link_kind == "capture":
                    tracked = self._tracked_for_capture(ref)
                    if tracked is not None:
                        promoted.setdefault(tracked, set()).add(ref)
                        link_kind, ref = "tracked_url", tracked
                    else:
                        capture_tools[ref] = r["tool"]
                entry = found.setdefault((link_kind, ref), {"matched": []})
                if label not in entry["matched"]:
                    entry["matched"].append(label)

        existing = {(link["kind"], link["ref"]) for link in self.links(slug)}
        # captures already represented by linked items, pickups and cases (found ones
        # included); found tracked URLs are excluded so they do not cover themselves
        covered = self._covered_captures(existing | {k for k in found if k[0] != "tracked_url"})
        covered_pickups = self._covered_pickups(existing)
        ordered = sorted(found, key=lambda k: (k[0] in ("capture", "tracked_url"), k[0], k[1]))
        for kind, ref in ordered:
            if (kind, ref) in existing:
                summary.already += 1
                continue
            redundant = (
                kind == "capture"
                and (capture_tools.get(ref) in AUTO_SKIP_CAPTURE_TOOLS or ref in covered)
                or kind == "tracked_url"
                and ref in promoted
                and self._tracked_captures(ref) <= covered
                or kind == "trace_pickup"
                and ref in covered_pickups
            )
            if redundant:
                summary.skipped += 1
                continue
            matched = found[(kind, ref)]["matched"]
            try:
                link, created = self.link(
                    slug, kind, ref, note="auto: " + "; ".join(matched), source="auto"
                )
            except LookupError:
                summary.skipped += 1
                continue
            if created:
                summary.linked.append({**link, "matched": matched})
            else:
                summary.already += 1
        return summary

    def _tracked_for_capture(self, capture_id: str) -> str | None:
        """The archiver tracked URL id a capture belongs to, if any."""
        if not self._has_table("archiver_captures"):
            return None
        r = self.conn.execute(
            "SELECT tracked_id FROM archiver_captures WHERE capture_id = ?", (int(capture_id),)
        ).fetchone()
        return str(r["tracked_id"]) if r is not None else None

    def _tracked_captures(self, tracked_id: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT capture_id FROM archiver_captures WHERE tracked_id = ?", (int(tracked_id),)
        ).fetchall()
        return {str(r["capture_id"]) for r in rows}

    def _covered_pickups(self, links: set[tuple[str, str]]) -> set[str]:
        """Pickup ids already represented by a linked tracer case."""
        cases = [ref for kind, ref in links if kind == "trace_case"]
        if not cases or not self._has_table("trace_pickups"):
            return set()
        out: set[str] = set()
        for c in cases:
            rows = self.conn.execute(
                "SELECT id FROM trace_pickups WHERE case_id = "
                "(SELECT id FROM trace_cases WHERE slug = ?)",
                (c,),
            ).fetchall()
            out.update(str(r["id"]) for r in rows)
        return out

    def _covered_captures(self, links: set[tuple[str, str]]) -> set[str]:
        """Capture ids already represented by a linked tracked URL, item, pickup or case."""
        covered: set[str] = set()
        tracked = [ref for kind, ref in links if kind == "tracked_url"]
        if tracked and self._has_table("archiver_captures"):
            for t in tracked:
                rows = self.conn.execute(
                    "SELECT capture_id FROM archiver_captures WHERE tracked_id = ?", (int(t),)
                ).fetchall()
                covered.update(str(r["capture_id"]) for r in rows)
        for kind, table, col in (
            ("watch_item", "watch_items", "id"),
            ("trace_pickup", "trace_pickups", "id"),
        ):
            refs = [ref for k, ref in links if k == kind]
            if refs and self._has_table(table):
                for ref in refs:
                    r = self.conn.execute(
                        f"SELECT capture_id FROM {table} WHERE {col} = ?", (int(ref),)
                    ).fetchone()
                    if r is not None and r["capture_id"] is not None:
                        covered.add(str(r["capture_id"]))
        cases = [ref for kind, ref in links if kind == "trace_case"]
        if cases and self._has_table("trace_cases"):
            for c in cases:
                r = self.conn.execute(
                    "SELECT origin_capture_id FROM trace_cases WHERE slug = ?", (c,)
                ).fetchone()
                if r is not None and r["origin_capture_id"] is not None:
                    covered.add(str(r["origin_capture_id"]))
                for p in self.conn.execute(
                    "SELECT capture_id FROM trace_pickups WHERE case_id = "
                    "(SELECT id FROM trace_cases WHERE slug = ?)",
                    (c,),
                ).fetchall():
                    if p["capture_id"] is not None:
                        covered.add(str(p["capture_id"]))
        return covered

    # timeline --------------------------------------------------------------------------

    def timeline_rows(self, slug: str) -> list[dict]:
        links = self.links(slug)
        rows: list[dict] = []
        bsky_uris: list[str] = []
        seen_captures: set[int] = set()
        seen_pickups: set[int] = set()
        for link in links:
            kind, ref = link["kind"], link["ref"]
            if kind == "tracked_url":
                rows += self._tracked_rows(int(ref), seen_captures)
            elif kind == "capture":
                rows += self._capture_rows([int(ref)], seen_captures, "capture")
            elif kind == "bsky_post":
                bsky_uris.append(ref)
            elif kind == "telegram_post":
                rows += self._telegram_rows(ref)
            elif kind == "reddit_post":
                rows += self._reddit_rows(ref)
            elif kind == "watch_item":
                rows += self._watch_rows(int(ref))
            elif kind == "trace_case":
                rows += self._case_rows(ref, seen_captures, seen_pickups)
            elif kind == "trace_pickup":
                rows += self._pickup_rows([int(ref)], seen_pickups)
        rows += self._bsky_rows(bsky_uris)
        rows.sort(key=lambda r: (r["when_utc"] == "", r["when_utc"], r["kind"], r["title"]))
        return rows

    @staticmethod
    def _row(
        when: str, kind: str, tool: str, title: str, detail: str = "", url: str = "", link: str = ""
    ) -> dict:
        return {
            "when_utc": when or "",
            "kind": kind,
            "tool": tool,
            "title": _clip(title, 200),
            "detail": _clip(detail, 400),
            "url": url or "",
            "link": link or url or "",
        }

    def _tracked_rows(self, tracked_id: int, seen: set[int]) -> list[dict]:
        if not self._has_table("tracked_urls"):
            return []
        t = self.conn.execute("SELECT * FROM tracked_urls WHERE id = ?", (tracked_id,)).fetchone()
        if t is None:
            return []
        caps = self.conn.execute(
            "SELECT capture_id FROM archiver_captures WHERE tracked_id = ? ORDER BY capture_id",
            (tracked_id,),
        ).fetchall()
        rows = self._capture_rows([c["capture_id"] for c in caps], seen, t["label"] or t["url"])
        if self._has_table("wayback_snapshots"):
            for w in self.conn.execute(
                "SELECT * FROM wayback_snapshots WHERE tracked_id = ? ORDER BY id", (tracked_id,)
            ).fetchall():
                rows.append(
                    self._row(
                        w["archived_at"] or w["created_at"],
                        "wayback",
                        "archiver",
                        f"Wayback {w['kind']} snapshot of {t['label'] or t['url']}",
                        "",
                        w["archive_url"],
                        f"/archiver/{tracked_id}",
                    )
                )
        return rows

    def _capture_rows(self, ids: list[int], seen: set[int], label: str) -> list[dict]:
        rows = []
        for cid in ids:
            if cid in seen:
                continue
            c = store.get_capture(self.conn, cid)
            if c is None:
                continue
            seen.add(cid)
            kind = ""
            if self._has_table("archiver_captures"):
                ac = self.conn.execute(
                    "SELECT kind FROM archiver_captures WHERE capture_id = ?", (cid,)
                ).fetchone()
                kind = ac["kind"] if ac else ""
            status = c["status"] if c["status"] is not None else "manual import"
            detail = f"status {status}, sha256 {c['sha256'][:12]}"
            if kind:
                detail = f"{kind}, " + detail
            if self._has_table("text_diffs"):
                d = self.conn.execute(
                    "SELECT * FROM text_diffs WHERE to_capture = ? AND changed = 1", (cid,)
                ).fetchone()
                if d is not None:
                    detail += (
                        f"; TEXT CHANGED since capture {d['from_capture']} "
                        f"(+{d['added_chars']} / -{d['removed_chars']} chars)"
                    )
            rows.append(
                self._row(
                    c["captured_at"],
                    "capture",
                    c["tool"],
                    f"capture {cid} of {label}",
                    detail,
                    c["final_url"],
                    self.search.link_for("capture", str(cid), c["final_url"]),
                )
            )
        return rows

    def _telegram_rows(self, ref: str) -> list[dict]:
        if not self._has_table("telegram_posts"):
            return []
        p = self.conn.execute("SELECT * FROM telegram_posts WHERE ref = ?", (ref,)).fetchone()
        if p is None:
            return []
        v = self.conn.execute(
            "SELECT * FROM telegram_views WHERE ref = ? ORDER BY snapshot_at DESC, id DESC LIMIT 1",
            (ref,),
        ).fetchone()
        bits = [f"views {v['views_raw'] or v['views']}" if v is not None else "views unknown"]
        if p["forwarded_from"]:
            bits.append(f"forwarded from {p['forwarded_from']}")
        if p["reply_to"]:
            bits.append(f"reply to {p['reply_to']}")
        if p["missing_since"]:
            bits.append(f"NOT SHOWN since {p['missing_since']}")
        edits = self.conn.execute(
            "SELECT COUNT(*) FROM telegram_post_edits WHERE ref = ?", (ref,)
        ).fetchone()[0]
        if edits:
            bits.append(f"edited {edits}x")
        return [
            self._row(
                p["posted_at"] or p["first_seen_at"] or "",
                "telegram",
                "telegram-collector",
                f"@{p['channel']}: {_clip(p['text'], 120) or 'post ' + ref}",
                "; ".join(bits),
                telegram_link(ref),
                self.search.link_for("telegram_post", ref),
            )
        ]

    def _reddit_rows(self, post_id: str) -> list[dict]:
        if not self._has_table("reddit_posts"):
            return []
        p = self.conn.execute("SELECT * FROM reddit_posts WHERE id = ?", (post_id,)).fetchone()
        if p is None:
            return []
        s = self.conn.execute(
            "SELECT * FROM reddit_post_stats WHERE post_id = ? ORDER BY snapshot_at DESC LIMIT 1",
            (post_id,),
        ).fetchone()
        n_comments = self.conn.execute(
            "SELECT COUNT(*) FROM reddit_comments WHERE post_id = ?", (post_id,)
        ).fetchone()[0]
        detail = f"{n_comments} comments stored"
        if s is not None:
            detail = (
                f"score {s['score']}, {s['num_comments']} comments at {s['snapshot_at']}; " + detail
            )
        return [
            self._row(
                p["created_utc"],
                "reddit",
                "reddit-collector",
                f"r/{p['subreddit']}: {p['title']}",
                detail,
                reddit_link(p["permalink"]),
                f"/reddit/{post_id}",
            )
        ]

    def _watch_rows(self, item_id: int) -> list[dict]:
        if not self._has_table("watch_items"):
            return []
        w = self.conn.execute("SELECT * FROM watch_items WHERE id = ?", (item_id,)).fetchone()
        if w is None:
            return []
        hits = self.conn.execute(
            "SELECT r.pattern, a.sentence FROM watch_alerts a "
            "JOIN watch_alert_rules r ON r.id = a.rule_id WHERE a.item_id = ? ORDER BY a.id",
            (item_id,),
        ).fetchall()
        detail = "; ".join(
            f"alert {h['pattern']}: {_clip(h['sentence'], 140)}"
            if h["sentence"]
            else f"alert {h['pattern']}"
            for h in hits
        )
        return [
            self._row(
                w["published_at"] or w["first_seen_at"],
                "official",
                "official-watch",
                f"[{w['source']}] {w['title'] or w['url']}",
                detail or f"status {w['status']}, first seen {w['first_seen_at']}",
                w["url"],
                "/watch",
            )
        ]

    def _case_rows(self, slug: str, seen_caps: set[int], seen_pickups: set[int]) -> list[dict]:
        if not self._has_table("trace_cases"):
            return []
        c = self.conn.execute("SELECT * FROM trace_cases WHERE slug = ?", (slug,)).fetchone()
        if c is None:
            return []
        rows = []
        if c["origin_capture_id"] is not None:
            rows += self._capture_rows(
                [c["origin_capture_id"]], seen_caps, f"origin of case {slug}"
            )
        ids = [
            p["id"]
            for p in self.conn.execute(
                "SELECT id FROM trace_pickups WHERE case_id = ? ORDER BY first_seen_utc, id",
                (c["id"],),
            ).fetchall()
        ]
        return rows + self._pickup_rows(ids, seen_pickups)

    def _pickup_rows(self, ids: list[int], seen: set[int]) -> list[dict]:
        if not self._has_table("trace_pickups"):
            return []
        rows = []
        for pid in ids:
            if pid in seen:
                continue
            p = self.conn.execute(
                "SELECT p.*, c.slug FROM trace_pickups p JOIN trace_cases c ON c.id = p.case_id "
                "WHERE p.id = ?",
                (pid,),
            ).fetchone()
            if p is None:
                continue
            seen.add(pid)
            bits = [x for x in (p["lang"], p["country"]) if x]
            detail = ", ".join(bits) + (", wire copy" if p["is_wire"] else "")
            detail += f"; via {p['source_provider']}" + (
                ", captured" if p["capture_id"] else ", not captured"
            )
            rows.append(
                self._row(
                    p["first_seen_utc"] or p["created_at"],
                    "pickup",
                    "propagation-tracer",
                    f"{p['outlet'] or ''}: {p['title'] or p['url']}".lstrip(": "),
                    detail.lstrip("; "),
                    p["url"],
                    f"/trace/{p['slug']}",
                )
            )
        return rows

    def _engagement(self, uris: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        if not uris or not self._has_table("bsky_engagement"):
            return out
        for uri in uris:
            e = self.conn.execute(
                "SELECT * FROM bsky_engagement WHERE uri = ? ORDER BY snapshot_at DESC LIMIT 1",
                (uri,),
            ).fetchone()
            if e is not None:
                out[uri] = {
                    "likes": e["likes"],
                    "reposts": e["reposts"],
                    "replies": e["replies"],
                    "quotes": e["quotes"],
                    "total": e["likes"] + e["reposts"] + e["replies"] + e["quotes"],
                }
        return out

    def _bsky_posts(self, uris: list[str]) -> list[sqlite3.Row]:
        if not uris or not self._has_table("bsky_posts"):
            return []
        posts = []
        for uri in uris:
            p = self.conn.execute("SELECT * FROM bsky_posts WHERE uri = ?", (uri,)).fetchone()
            if p is not None:
                posts.append(p)
        return posts

    def _bsky_rows(self, uris: list[str]) -> list[dict]:
        posts = self._bsky_posts(uris)
        if not posts:
            return []
        eng = self._engagement([p["uri"] for p in posts])
        buckets: dict[str, list[sqlite3.Row]] = {}
        for p in posts:
            buckets.setdefault(_hour(p["created_at"] or p["first_seen_at"] or ""), []).append(p)
        rows = []
        for hour, group in sorted(buckets.items()):
            group.sort(key=lambda p: -eng.get(p["uri"], {}).get("total", 0))
            top = []
            for p in group[:TOP_PER_HOUR]:
                e = eng.get(p["uri"], {})
                likes, reposts = e.get("likes", 0), e.get("reposts", 0)
                top.append(
                    f"@{p['author_handle']} ({likes} likes, {reposts} reposts): "
                    f"{_clip(p['text'], 100)}"
                )
            first = group[0]
            rows.append(
                self._row(
                    hour,
                    "bluesky",
                    "bsky-monitor",
                    f"{len(group)} Bluesky post{'s' if len(group) != 1 else ''} in this hour",
                    " | ".join(top),
                    bsky_link(first["uri"], first["author_handle"]),
                    "/bsky",
                )
            )
        return rows

    def timeline_markdown(self, slug: str) -> str:
        rows = self.timeline_rows(slug)
        body = ["## Timeline (UTC)", ""]
        if not rows:
            body.append("Nothing linked yet. Use 'ttw-story link' or 'ttw-story auto'.")
            return "\n".join(body)
        body.append(
            "Bluesky posts are bucketed per hour with the top three by engagement; "
            "official items show their alert hits; pickups are dated by first-seen time."
        )
        body.append("")
        body.append(
            report.table(TIMELINE_COLUMNS, [[r[c] for c in TIMELINE_COLUMNS] for r in rows])
        )
        return "\n".join(body)

    def write_timeline(self, slug: str) -> tuple[Path, Path]:
        story = self._require(slug)
        rows = self.timeline_rows(slug)
        md_path = report.write_report(
            TOOL,
            f"{slug}-timeline",
            f"Story timeline: {story['title']}",
            self.timeline_markdown(slug),
            params={"slug": slug},
            counts={"rows": len(rows), **Counter(r["kind"] for r in rows)},
            run_at=self.now(),
            data_dir=self.data_dir,
        )
        csv_path = md_path.with_suffix(".csv")
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=TIMELINE_COLUMNS)
            w.writeheader()
            w.writerows(rows)
        return md_path, csv_path

    # report ----------------------------------------------------------------------------

    def report_markdown(self, slug: str) -> tuple[str, dict, dict]:
        story = self._require(slug)
        links = self.links(slug)
        by_kind: dict[str, list[dict]] = {}
        for link in links:
            by_kind.setdefault(link["kind"], []).append(link)
        rows = self.timeline_rows(slug)

        body: list[str] = []
        if story["notes"]:
            body += ["## Notes", "", story["notes"], ""]
        body += ["## Linked", ""]
        body.append(
            report.table(
                ["kind", "count", "manual", "auto"],
                [
                    [
                        k,
                        len(v),
                        sum(1 for x in v if x["source"] == "manual"),
                        sum(1 for x in v if x["source"] == "auto"),
                    ]
                    for k, v in sorted(by_kind.items())
                ],
            )
            if by_kind
            else "Nothing linked yet."
        )
        body += ["", self.timeline_markdown(slug)]

        body += ["", "## Archiver", ""]
        body += self._section_archiver(by_kind.get("tracked_url", []), by_kind.get("capture", []))
        body += ["", "## Bluesky", ""]
        body += self._section_bsky([x["ref"] for x in by_kind.get("bsky_post", [])])
        body += ["", "## Telegram", ""]
        body += self._section_telegram(by_kind.get("telegram_post", []))
        body += ["", "## Official sources", ""]
        body += self._section_watch(by_kind.get("watch_item", []))
        body += ["", "## Reddit", ""]
        body += self._section_reddit(by_kind.get("reddit_post", []))
        body += ["", "## Propagation", ""]
        body += self._section_trace(by_kind.get("trace_case", []), by_kind.get("trace_pickup", []))
        body += ["", "## Reports linked", ""]
        reps = by_kind.get("report", [])
        body += [f"- {r['title']} (`{r['ref']}`, app path {r['link']})" for r in reps] or ["None."]

        params = {"slug": slug, "title": story["title"], "created": story["created_at"]}
        counts = {
            "links": len(links),
            **{k: len(v) for k, v in sorted(by_kind.items())},
            "timeline rows": len(rows),
        }
        return "\n".join(body), params, counts

    def _section_archiver(self, tracked: list[dict], captures: list[dict]) -> list[str]:
        out: list[str] = []
        if tracked and self._has_table("tracked_urls"):
            rows = []
            for link in tracked:
                tid = int(link["ref"])
                n_caps = self.conn.execute(
                    "SELECT COUNT(*) FROM archiver_captures WHERE tracked_id = ?", (tid,)
                ).fetchone()[0]
                n_changed = (
                    self.conn.execute(
                        "SELECT COUNT(*) FROM text_diffs WHERE tracked_id = ? AND changed = 1",
                        (tid,),
                    ).fetchone()[0]
                    if self._has_table("text_diffs")
                    else 0
                )
                n_wb = (
                    self.conn.execute(
                        "SELECT COUNT(*) FROM wayback_snapshots WHERE tracked_id = ?", (tid,)
                    ).fetchone()[0]
                    if self._has_table("wayback_snapshots")
                    else 0
                )
                rows.append(
                    [tid, link["title"], link["url"], n_caps, n_changed, n_wb, link["source"]]
                )
            out.append(
                report.table(
                    ["id", "label", "url", "captures", "text changes", "wayback", "linked"], rows
                )
            )
        if captures:
            out += ["", "Captures linked directly:", ""]
            out += [f"- capture {c['ref']}: {c['title']} <{c['url']}>" for c in captures]
        return out or ["Nothing from the archiver."]

    def _section_bsky(self, uris: list[str]) -> list[str]:
        posts = self._bsky_posts(uris)
        if not posts:
            return ["No Bluesky posts linked."]
        eng = self._engagement([p["uri"] for p in posts])
        per_hour = Counter(_hour(p["created_at"] or p["first_seen_at"] or "") for p in posts)
        out = [f"{len(posts)} posts linked, {len(per_hour)} distinct hours.", ""]
        out.append(report.table(["hour_utc", "posts"], sorted(per_hour.items())))
        out += ["", "Top ten by engagement (latest snapshot):", ""]
        ranked = sorted(posts, key=lambda p: -eng.get(p["uri"], {}).get("total", 0))[:10]
        out.append(
            report.table(
                ["created (UTC)", "author", "likes", "reposts", "replies", "text", "link"],
                [
                    [
                        p["created_at"],
                        "@" + p["author_handle"],
                        eng.get(p["uri"], {}).get("likes", 0),
                        eng.get(p["uri"], {}).get("reposts", 0),
                        eng.get(p["uri"], {}).get("replies", 0),
                        _clip(p["text"], 160),
                        bsky_link(p["uri"], p["author_handle"]),
                    ]
                    for p in ranked
                ],
            )
        )
        return out

    def _section_telegram(self, posts: list[dict]) -> list[str]:
        if not posts:
            return ["No Telegram posts linked."]
        rows = []
        for link in posts:
            for r in self._telegram_rows(link["ref"]):
                rows.append([r["when_utc"], r["title"], r["detail"], r["url"]])
        return [report.table(["posted (UTC)", "post", "views, forwards, edits", "url"], rows)]

    def _section_watch(self, items: list[dict]) -> list[str]:
        if not items:
            return ["No official items linked."]
        rows = []
        for link in items:
            for r in self._watch_rows(int(link["ref"])):
                rows.append([r["when_utc"], r["title"], r["detail"], r["url"]])
        return [report.table(["published (UTC)", "item", "alert hits", "url"], rows)]

    def _section_reddit(self, posts: list[dict]) -> list[str]:
        if not posts:
            return ["No Reddit posts linked."]
        rows = []
        for link in posts:
            for r in self._reddit_rows(link["ref"]):
                rows.append([r["when_utc"], r["title"], r["detail"], r["link"]])
        return [report.table(["created (UTC)", "post", "latest stats", "app path"], rows)]

    def _section_trace(self, cases: list[dict], pickups: list[dict]) -> list[str]:
        out: list[str] = []
        for link in cases:
            c = self.conn.execute(
                "SELECT * FROM trace_cases WHERE slug = ?", (link["ref"],)
            ).fetchone()
            if c is None:
                continue
            n = self.conn.execute(
                "SELECT COUNT(*) FROM trace_pickups WHERE case_id = ?", (c["id"],)
            ).fetchone()[0]
            out += [
                f"### Case {c['slug']}",
                "",
                f"- Origin: <{c['origin_url']}>",
                f"- Pickups: {n}",
                f"- App path: /trace/{c['slug']}",
                "",
            ]
            rows = self._pickup_rows(
                [
                    p["id"]
                    for p in self.conn.execute(
                        "SELECT id FROM trace_pickups WHERE case_id = ? "
                        "ORDER BY first_seen_utc, id",
                        (c["id"],),
                    )
                ],
                set(),
            )
            if rows:
                out.append(
                    report.table(
                        ["first seen (UTC)", "pickup", "detail", "url"],
                        [[r["when_utc"], r["title"], r["detail"], r["url"]] for r in rows],
                    )
                )
        if pickups:
            out += ["", "Pickups linked directly:", ""]
            rows = self._pickup_rows([int(p["ref"]) for p in pickups], set())
            out.append(
                report.table(
                    ["first seen (UTC)", "pickup", "detail", "url"],
                    [[r["when_utc"], r["title"], r["detail"], r["url"]] for r in rows],
                )
            )
        return out or ["Nothing from the propagation tracer."]

    def write_report(self, slug: str) -> Path:
        story = self._require(slug)
        body, params, counts = self.report_markdown(slug)
        return report.write_report(
            TOOL,
            slug,
            f"Story report: {story['title']}",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )
