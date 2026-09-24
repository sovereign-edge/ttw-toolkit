"""Reddit collector Python API. The CLI and the web app call this class in-process."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from ttw_core import paths, report, store
from ttw_core.timeutil import is_due, iso_z, parse_dt, parse_interval, utcnow
from ttw_reddit import TOOL
from ttw_reddit import client as cl
from ttw_reddit.anonymise import author_label, build_mapping, scrub_mentions
from ttw_reddit.claims import analyse
from ttw_reddit.client import (
    CommentData,
    CredentialsMissing,
    RedditClient,
    RequestCapReached,
    SubmissionData,
    created_iso,
    resolve_id,
)

MIGRATIONS = Path(__file__).parent / "migrations"
TOP_COMMENTS = 10
MAX_CLAIMS = 50
MAX_FIRST_HAND = 50
DIGEST_TOP_NEW = 3
DIGEST_SNIPPET = 280

_LATEST_STATS_JOIN = """
    LEFT JOIN reddit_post_stats s ON s.id = (
        SELECT id FROM reddit_post_stats WHERE post_id = p.id
        ORDER BY snapshot_at DESC, id DESC LIMIT 1)
"""
_POST_COLUMNS = "p.*, s.score, s.upvote_ratio, s.num_comments, s.snapshot_at AS latest_snapshot_at"


class RedditCollector:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        client: RedditClient | None = None,
        data_dir: Path | None = None,
        now: datetime | Callable[[], datetime] | None = None,
        request_cap: int | None = cl.DEFAULT_REQUEST_CAP,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self.request_cap = request_cap
        self._client = client
        if client is not None:
            client.counter.cap = request_cap
        self._now = now
        self.cap_hit: RequestCapReached | None = None

    def now(self) -> datetime:
        if callable(self._now):
            return self._now()
        return self._now or utcnow()

    @property
    def client(self) -> RedditClient:
        """The injected client, or one built from the environment on first use."""
        if self._client is None:
            built, reason = cl.from_env(self.request_cap)
            if built is None:
                raise CredentialsMissing(reason)
            self._client = built
        return self._client

    def credentials_status(self) -> tuple[bool, str]:
        if self._client is not None:
            return True, self._client.describe()
        return cl.credentials_status()

    # ids --------------------------------------------------------------------------

    def resolve(self, url_or_id: str) -> str:
        return resolve_id(url_or_id)

    # storage ------------------------------------------------------------------------

    def _store_snapshot(
        self, sub: SubmissionData, comments: list[CommentData] | None, kind: str
    ) -> str:
        """Write the raw JSON snapshot, the captures row, and upsert posts and comments.

        Post and comment rows carry the latest state (first_seen_at is set once); stats
        rows are appended, never updated.
        """
        captured_at = iso_z(self.now())
        doc: dict = {"submission": sub.raw}
        if comments is not None:
            doc["comments"] = [c.raw for c in comments]
        body = json.dumps(doc, sort_keys=True, ensure_ascii=False).encode("utf-8")
        sha256 = store.sha256_hex(body)
        raw_abs = store.raw_path_for(TOOL, sha256, "json", captured_at, self.data_dir)
        store.write_raw(raw_abs, body)
        text_abs = store.text_path_for(raw_abs)
        store.write_text(text_abs, _plain_text(sub, comments or []))
        capture_id = store.insert_capture(
            self.conn,
            store.CaptureRow(
                tool=TOOL,
                requested_url=self.client.request_url(kind, sub.id),
                final_url=sub.absolute_url,
                status=200 if isinstance(self._client, cl.PrawClient) else None,
                captured_at=captured_at,
                sha256=sha256,
                raw_path=str(raw_abs.relative_to(self.data_dir)),
                text_path=str(text_abs.relative_to(self.data_dir)),
                lang=None,
                headers_json=store.headers_to_json(self.client.headers()),
                note=None if isinstance(self._client, cl.PrawClient) else self.client.describe(),
            ),
        )
        self.conn.execute(
            """INSERT INTO reddit_posts(id, subreddit, title, author, created_utc, url, permalink,
                                        selftext, is_self, first_seen_at, raw_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 subreddit = excluded.subreddit, title = excluded.title,
                 author = excluded.author, url = excluded.url, permalink = excluded.permalink,
                 selftext = excluded.selftext, is_self = excluded.is_self,
                 raw_json = excluded.raw_json""",
            (
                sub.id,
                sub.subreddit,
                sub.title,
                sub.author,
                created_iso(sub.created_utc),
                sub.url,
                sub.permalink,
                sub.selftext,
                sub.is_self,
                captured_at,
                _dumps(sub.raw),
            ),
        )
        self.conn.execute(
            """INSERT OR IGNORE INTO reddit_post_stats(post_id, snapshot_at, score, upvote_ratio,
                                                       num_comments)
               VALUES (?,?,?,?,?)""",
            (sub.id, captured_at, sub.score, sub.upvote_ratio, sub.num_comments),
        )
        for c in comments or []:
            self.conn.execute(
                """INSERT INTO reddit_comments(id, post_id, parent_id, author, created_utc, body,
                                               depth, first_seen_at, raw_json)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     parent_id = excluded.parent_id, author = excluded.author,
                     body = excluded.body, depth = excluded.depth, raw_json = excluded.raw_json""",
                (
                    c.id,
                    sub.id,
                    c.parent_id,
                    c.author,
                    created_iso(c.created_utc),
                    c.body,
                    c.depth,
                    captured_at,
                    _dumps(c.raw),
                ),
            )
            self.conn.execute(
                "INSERT OR IGNORE INTO reddit_comment_stats(comment_id, snapshot_at, score) "
                "VALUES (?,?,?)",
                (c.id, captured_at, c.score),
            )
        self.conn.execute(
            "INSERT INTO reddit_captures(capture_id, post_id, kind) VALUES (?,?,?)",
            (capture_id, sub.id, kind),
        )
        self.conn.commit()
        return captured_at

    # network commands ---------------------------------------------------------------

    def search(
        self,
        query: str,
        subreddits: list[str] | None = None,
        since_seconds: int = 604800,
        limit: int = 100,
    ) -> list[sqlite3.Row]:
        """Search, store each result as a post plus a stats snapshot, return rows by score."""
        subs = [cl.normalise_subreddit(s) for s in (subreddits or []) if s.strip()]
        cutoff = self.now() - timedelta(seconds=since_seconds)
        self.cap_hit = None
        ids: list[str] = []
        try:
            for sub in self.client.search(query, subs, cl.time_filter_for(since_seconds), limit):
                created = parse_dt(sub.created_utc)
                if created is not None and created < cutoff:
                    continue
                self._store_snapshot(sub, None, "search")
                ids.append(sub.id)
        except RequestCapReached as exc:
            self.cap_hit = exc
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        return self.conn.execute(
            f"SELECT {_POST_COLUMNS} FROM reddit_posts p {_LATEST_STATS_JOIN} "
            f"WHERE p.id IN ({marks}) ORDER BY s.score DESC, p.created_utc, p.id",
            ids,
        ).fetchall()

    def thread(self, url_or_id: str, depth: str | int = "all") -> sqlite3.Row:
        """Fetch a submission with its comment tree and store everything as one snapshot."""
        post_id = self.resolve(url_or_id)
        self.cap_hit = None
        sub = self.client.submission(post_id)
        comments: list[CommentData] = []
        try:
            for c in self.client.comments(post_id, depth):
                comments.append(c)
        except RequestCapReached as exc:
            # keep what arrived; the next run picks up the rest
            self.cap_hit = exc
        self._store_snapshot(sub, comments, "thread")
        row = self.post(post_id)
        assert row is not None
        return row

    def _has_thread_capture(self, post_id: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM reddit_captures WHERE post_id = ? AND kind = 'thread' LIMIT 1",
                (post_id,),
            ).fetchone()
            is not None
        )

    def track(self, url_or_id: str, every: str = "12h") -> sqlite3.Row:
        """Register a thread for re-snapshotting. Fetches it first if never fetched."""
        post_id = self.resolve(url_or_id)
        interval = parse_interval(every) if isinstance(every, str) else int(every)
        last_run_at = None
        if not self._has_thread_capture(post_id):
            self.thread(post_id)
            last_run_at = iso_z(self.now())
        self.conn.execute(
            """INSERT INTO reddit_tracked(post_id, interval_seconds, created_at, last_run_at)
               VALUES (?,?,?,?)
               ON CONFLICT(post_id) DO UPDATE SET
                 interval_seconds = excluded.interval_seconds,
                 last_run_at = COALESCE(excluded.last_run_at, reddit_tracked.last_run_at)""",
            (post_id, interval, iso_z(self.now()), last_run_at),
        )
        self.conn.commit()
        row = self._tracked_row(post_id)
        assert row is not None
        return row

    def untrack(self, post_id: str) -> None:
        self.conn.execute("DELETE FROM reddit_tracked WHERE post_id = ?", (self.resolve(post_id),))
        self.conn.commit()

    def due(self, now: datetime | None = None) -> list[sqlite3.Row]:
        now = now or self.now()
        return [
            r
            for r in self.conn.execute("SELECT * FROM reddit_tracked ORDER BY created_at, post_id")
            if is_due(r["last_run_at"], r["interval_seconds"], now)
        ]

    def run(self) -> list[str]:
        """Snapshot every tracked thread that is due. Stops cleanly at the request cap."""
        done: list[str] = []
        for t in self.due():
            try:
                self.thread(t["post_id"])
            except RequestCapReached as exc:
                self.cap_hit = exc
                break
            self.conn.execute(
                "UPDATE reddit_tracked SET last_run_at = ? WHERE post_id = ?",
                (iso_z(self.now()), t["post_id"]),
            )
            self.conn.commit()
            done.append(t["post_id"])
            if self.cap_hit is not None:
                break
        return done

    # read-only queries ---------------------------------------------------------------

    def _tracked_row(self, post_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            f"""SELECT t.*, p.subreddit, p.title, p.author, p.permalink, p.created_utc,
                       s.score, s.upvote_ratio, s.num_comments, s.snapshot_at AS latest_snapshot_at
                FROM reddit_tracked t JOIN reddit_posts p ON p.id = t.post_id
                {_LATEST_STATS_JOIN} WHERE t.post_id = ?""",
            (post_id,),
        ).fetchone()

    def tracked(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            f"""SELECT t.*, p.subreddit, p.title, p.author, p.permalink, p.created_utc,
                       s.score, s.upvote_ratio, s.num_comments, s.snapshot_at AS latest_snapshot_at
                FROM reddit_tracked t JOIN reddit_posts p ON p.id = t.post_id
                {_LATEST_STATS_JOIN} ORDER BY t.created_at, t.post_id"""
        ).fetchall()

    def posts(self, limit: int = 200) -> list[sqlite3.Row]:
        return self.conn.execute(
            f"SELECT {_POST_COLUMNS} FROM reddit_posts p {_LATEST_STATS_JOIN} "
            "ORDER BY s.score DESC, p.created_utc DESC, p.id LIMIT ?",
            (limit,),
        ).fetchall()

    def post(self, post_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            f"SELECT {_POST_COLUMNS} FROM reddit_posts p {_LATEST_STATS_JOIN} WHERE p.id = ?",
            (self.resolve(post_id),),
        ).fetchone()

    def require(self, post_id: str) -> sqlite3.Row:
        row = self.post(post_id)
        if row is None:
            raise LookupError(
                f"post not stored: {post_id}. Use 'ttw-reddit thread <url|id>' first."
            )
        return row

    def comments(self, post_id: str) -> list[sqlite3.Row]:
        """All stored comments in tree order (siblings by latest score desc), latest score."""
        post_id = self.resolve(post_id)
        rows = self.conn.execute(
            """SELECT c.*, cs.score, cs.snapshot_at AS score_at
               FROM reddit_comments c
               LEFT JOIN reddit_comment_stats cs ON cs.id = (
                   SELECT id FROM reddit_comment_stats WHERE comment_id = c.id
                   ORDER BY snapshot_at DESC, id DESC LIMIT 1)
               WHERE c.post_id = ?""",
            (post_id,),
        ).fetchall()
        children: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for r in rows:
            children[r["parent_id"]].append(r)
        known = {f"t1_{r['id']}" for r in rows}
        orphans = [
            r for r in rows if r["parent_id"] != f"t3_{post_id}" and r["parent_id"] not in known
        ]
        ordered: list[sqlite3.Row] = []

        def walk(parent: str) -> None:
            for r in sorted(children.get(parent, []), key=_sibling_key):
                ordered.append(r)
                walk(f"t1_{r['id']}")

        walk(f"t3_{post_id}")
        for r in sorted(orphans, key=_sibling_key):
            ordered.append(r)
            walk(f"t1_{r['id']}")
        return ordered

    def stats_history(self, post_id: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM reddit_post_stats WHERE post_id = ? ORDER BY snapshot_at, id",
            (self.resolve(post_id),),
        ).fetchall()

    def thread_capture_counts(self) -> dict[str, int]:
        """Number of thread snapshots stored per post (used to prime the fixture client)."""
        rows = self.conn.execute(
            "SELECT post_id, COUNT(*) AS n FROM reddit_captures WHERE kind = 'thread' "
            "GROUP BY post_id"
        ).fetchall()
        return {r["post_id"]: r["n"] for r in rows}

    def captures_for(self, post_id: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT c.*, rc.kind FROM captures c JOIN reddit_captures rc ON rc.capture_id = c.id
               WHERE rc.post_id = ? ORDER BY c.captured_at, c.id""",
            (self.resolve(post_id),),
        ).fetchall()

    # anonymisation -------------------------------------------------------------------

    def _mapping(self, post_rows: list[sqlite3.Row], anonymise: bool) -> dict[str, str] | None:
        """One mapping over the given posts: each post's author, then its comments by time."""
        if not anonymise:
            return None
        authors: list[str | None] = []
        for p in sorted(post_rows, key=lambda r: (r["created_utc"], r["id"])):
            authors.append(p["author"])
            comments = self.conn.execute(
                "SELECT author FROM reddit_comments WHERE post_id = ? ORDER BY created_utc, id",
                (p["id"],),
            ).fetchall()
            authors.extend(c["author"] for c in comments)
        return build_mapping(authors)

    # reports ---------------------------------------------------------------------------

    def report_markdown(self, post_id: str, anonymise: bool = False) -> tuple[str, dict, dict]:
        post = self.require(post_id)
        mapping = self._mapping([post], anonymise)
        comments = self.comments(post["id"])
        history = self.stats_history(post["id"])
        tracked = self.conn.execute(
            "SELECT * FROM reddit_tracked WHERE post_id = ?", (post["id"],)
        ).fetchone()
        label = lambda a: author_label(a, mapping)  # noqa: E731
        text = lambda t: scrub_mentions(t or "", mapping)  # noqa: E731

        body: list[str] = ["## Post", ""]
        body.append(f"- Title: {post['title']}")
        body.append(f"- Subreddit: r/{post['subreddit']}")
        body.append(f"- Author: {label(post['author'])}")
        body.append(f"- Posted: {post['created_utc']}")
        body.append(f"- Permalink: <https://www.reddit.com{post['permalink']}>")
        if not post["is_self"] and post["url"]:
            body.append(f"- Links to: <{post['url']}>")
        body.append(
            f"- Latest snapshot ({post['latest_snapshot_at']}): score {_n(post['score'])}, "
            f"upvote ratio {_n(post['upvote_ratio'])}, "
            f"{_n(post['num_comments'])} comments reported by the API, "
            f"{len(comments)} stored"
        )
        body.append("")
        if post["selftext"]:
            body += [_quote(text(post["selftext"])), ""]

        body += ["## Score history", ""]
        stored_by = _stored_counts(comments, [h["snapshot_at"] for h in history])
        body.append(
            report.table(
                ["snapshot (UTC)", "score", "upvote ratio", "comments (API)", "comments stored"],
                [
                    [
                        h["snapshot_at"],
                        _n(h["score"]),
                        _n(h["upvote_ratio"]),
                        _n(h["num_comments"]),
                        stored_by[h["snapshot_at"]],
                    ]
                    for h in history
                ],
            )
        )
        body.append("")

        body += ["## Comments over time", ""]
        if comments:
            body.append("New comments per hour by comment creation time, from the stored tree.")
            body.append("")
            body.append(
                report.table(["hour (UTC)", "new comments", "cumulative"], _hourly(comments))
            )
        else:
            body.append("No comments stored. Run `ttw-reddit thread` to fetch the tree.")
        body.append("")

        top = sorted(comments, key=_sibling_key)[:TOP_COMMENTS]
        body += [f"## Top {len(top)} comments by latest score", ""]
        for i, c in enumerate(top, 1):
            body.append(
                f"### {i}. {label(c['author'])} (score {_n(c['score'])}, depth {c['depth']}, "
                f"{c['created_utc']})"
            )
            body.append("")
            body.append(f"<https://www.reddit.com{post['permalink']}{c['id']}/>")
            body.append("")
            body += [_quote(text(c["body"])), ""]

        signals = {c["id"]: analyse(c["body"] or "") for c in comments}
        claims = [c for c in comments if signals[c["id"]].is_claim]
        claims.sort(key=_sibling_key)
        body += ["## Claims to check (comments with a URL or a number)", ""]
        if not claims:
            body.append("None.")
        else:
            shown = claims[:MAX_CLAIMS]
            if len(claims) > len(shown):
                body.append(f"Showing the {len(shown)} highest scored of {len(claims)}.")
                body.append("")
            for c in shown:
                s = signals[c["id"]]
                body.append(
                    f"- {label(c['author'])} (score {_n(c['score'])}, {c['created_utc']}) "
                    f"<https://www.reddit.com{post['permalink']}{c['id']}/>"
                )
                if s.urls:
                    body.append(f"  - URLs: {', '.join(s.urls)}")
                if s.numbers:
                    body.append(f"  - numbers: {', '.join(s.numbers[:12])}")
                body.append("")
                body.append(_quote(text(c["body"]), indent="  "))
                body.append("")
        body.append("")

        first_hand = [c for c in comments if signals[c["id"]].first_hand]
        first_hand.sort(key=_sibling_key)
        body += ["## Possible first-hand claims (flagged for manual review)", ""]
        body.append(
            'Matched on phrases such as "I was", "I work", "source:" and "I can confirm". '
            "A match means the comment is worth a look, not that it is true."
        )
        body.append("")
        if not first_hand:
            body.append("None.")
        for c in first_hand[:MAX_FIRST_HAND]:
            s = signals[c["id"]]
            body.append(
                f"- {label(c['author'])} (score {_n(c['score'])}, {c['created_utc']}), "
                f"matched: {', '.join(s.first_hand)} "
                f"<https://www.reddit.com{post['permalink']}{c['id']}/>"
            )
            body.append("")
            body.append(_quote(text(c["body"]), indent="  "))
            body.append("")

        params = {
            "post id": post["id"],
            "permalink": f"https://www.reddit.com{post['permalink']}",
            "tracked": f"every {tracked['interval_seconds']}s" if tracked else "no",
            "anonymised": "yes" if anonymise else "no",
        }
        counts = {
            "snapshots": len(history),
            "comments stored": len(comments),
            "top comments shown": len(top),
            "claims to check": len(claims),
            "first-hand flags": len(first_hand),
            "distinct authors": len(
                {c["author"] for c in comments if c["author"]}
                | ({post["author"]} if post["author"] else set())
            ),
        }
        return "\n".join(body), params, counts

    def write_report(self, post_id: str, anonymise: bool = False) -> Path:
        post = self.require(post_id)
        body, params, counts = self.report_markdown(post["id"], anonymise)
        slug = f"{post['id']}-{report.slugify(post['title'], 40)}" + ("-anon" if anonymise else "")
        return report.write_report(
            TOOL,
            slug,
            f"Reddit thread: {post['title']}",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )

    def digest_markdown(
        self, since_seconds: int = 86400, anonymise: bool = True
    ) -> tuple[str, dict, dict]:
        now = self.now()
        since = iso_z(now - timedelta(seconds=since_seconds))
        tracked = self.tracked()
        posts = [self.require(t["post_id"]) for t in tracked]
        mapping = self._mapping(posts, anonymise)
        label = lambda a: author_label(a, mapping)  # noqa: E731
        text = lambda t: scrub_mentions(t or "", mapping)  # noqa: E731
        posts.sort(key=lambda p: (-(p["score"] or 0), p["created_utc"], p["id"]))

        body: list[str] = []
        total_new = 0
        total_snaps = 0
        summary_rows = []
        sections: list[str] = []
        for p in posts:
            history = self.stats_history(p["id"])
            window = [h for h in history if h["snapshot_at"] >= since]
            before = [h for h in history if h["snapshot_at"] < since]
            baseline = before[-1] if before else (history[0] if history else None)
            latest = history[-1] if history else None
            delta = None
            if latest is not None and baseline is not None and latest["id"] != baseline["id"]:
                delta = (latest["score"] or 0) - (baseline["score"] or 0)
            baseline_at = baseline["snapshot_at"] if baseline else "n/a"
            comments = self.comments(p["id"])
            new = [c for c in comments if c["created_utc"] >= since]
            new.sort(key=_sibling_key)
            flagged = [c for c in new if analyse(c["body"] or "").first_hand]
            total_new += len(new)
            total_snaps += len(window)
            summary_rows.append(
                [
                    f"r/{p['subreddit']}",
                    p["title"],
                    _n(p["score"]),
                    _delta(delta),
                    _n(p["num_comments"]),
                    len(new),
                    len(window),
                ]
            )
            sec = [f"## r/{p['subreddit']}: {p['title']}", ""]
            sec.append(f"- Permalink: <https://www.reddit.com{p['permalink']}>")
            sec.append(f"- Author: {label(p['author'])}, posted {p['created_utc']}")
            sec.append(
                f"- Score {_n(p['score'])} ({_delta(delta)} since {baseline_at}), "
                f"{_n(p['num_comments'])} comments reported, {len(comments)} stored, "
                f"{len(new)} created in the window"
            )
            sec.append(f"- Snapshots in the window: {len(window)}")
            if flagged:
                sec.append(
                    f"- New comments flagged as possible first-hand claims: {len(flagged)} "
                    "(review manually)"
                )
            sec.append("")
            if new:
                sec.append(f"Top {min(len(new), DIGEST_TOP_NEW)} new comments by score:")
                sec.append("")
                for c in new[:DIGEST_TOP_NEW]:
                    sec.append(
                        f"- {label(c['author'])} (score {_n(c['score'])}, {c['created_utc']}) "
                        f"<https://www.reddit.com{p['permalink']}{c['id']}/>"
                    )
                    sec.append("")
                    sec.append(_quote(_snippet(text(c["body"])), indent="  "))
                    sec.append("")
            else:
                sec.append("No new comments in the window.")
                sec.append("")
            sections.append("\n".join(sec))

        body += ["## Summary", ""]
        if not posts:
            body.append("No tracked threads. Use `ttw-reddit track <url|id>` first.")
        else:
            body.append(
                report.table(
                    [
                        "subreddit",
                        "title",
                        "score",
                        "change",
                        "comments",
                        "new in window",
                        "snapshots",
                    ],
                    summary_rows,
                )
            )
        body.append("")
        body += sections
        params = {
            "window": f"since {since} ({since_seconds}s)",
            "anonymised": "yes" if anonymise else "no",
        }
        counts = {
            "tracked threads": len(posts),
            "new comments in window": total_new,
            "snapshots in window": total_snaps,
        }
        return "\n".join(body), params, counts

    def write_digest(self, since_seconds: int = 86400, anonymise: bool = True) -> Path:
        body, params, counts = self.digest_markdown(since_seconds, anonymise)
        slug = "digest" if anonymise else "digest-named"
        return report.write_report(
            TOOL,
            slug,
            "Reddit digest: tracked threads",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )


# helpers -------------------------------------------------------------------------------


def _dumps(d: dict) -> str:
    return json.dumps(d, sort_keys=True, ensure_ascii=False)


def _sibling_key(r: sqlite3.Row) -> tuple:
    return (-(r["score"] or 0), r["created_utc"], r["id"])


def _n(v: object) -> str:
    return "n/a" if v is None else str(v)


def _delta(v: int | None) -> str:
    if v is None:
        return "n/a"
    return f"+{v}" if v > 0 else str(v)


def _quote(text: str, indent: str = "") -> str:
    lines = (text or "").strip().splitlines() or [""]
    return "\n".join(f"{indent}> {line}" if line else f"{indent}>" for line in lines)


def _snippet(text: str, limit: int = DIGEST_SNIPPET) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 3].rstrip() + "..."


def _stored_counts(comments: list[sqlite3.Row], snapshots: list[str]) -> dict[str, int]:
    seen = sorted(c["first_seen_at"] for c in comments)
    out = {}
    for s in snapshots:
        out[s] = sum(1 for t in seen if t <= s)
    return out


def _hourly(comments: list[sqlite3.Row]) -> list[list[object]]:
    buckets: dict[str, int] = defaultdict(int)
    for c in comments:
        buckets[c["created_utc"][:13] + ":00Z"] += 1
    rows = []
    total = 0
    for hour in sorted(buckets):
        total += buckets[hour]
        rows.append([hour, buckets[hour], total])
    return rows


def _plain_text(sub: SubmissionData, comments: list[CommentData]) -> str:
    lines = [
        sub.title,
        f"r/{sub.subreddit}, {sub.author or '[deleted]'}, {created_iso(sub.created_utc)}",
    ]
    if sub.url and not sub.is_self:
        lines.append(sub.url)
    if sub.selftext:
        lines += ["", sub.selftext]
    for c in comments:
        lines += [
            "",
            f"{'  ' * c.depth}{c.author or '[deleted]'} ({c.score}) {created_iso(c.created_utc)}",
            *(f"{'  ' * c.depth}{line}" for line in c.body.splitlines()),
        ]
    return "\n".join(lines) + "\n"
