"""What each tool has to say about a window of time. Read-only SQL, no network.

Every reader takes a connection and a window (start exclusive, end inclusive, as the ISO
strings the tools store) and returns a Section, or None when the tool's tables do not
exist in this database. A section carries three things: counts for the overview, lines
for the top of the brief (signals are things that happened out there, problems are
things that went wrong with collection), and tables with the detail.

Signals are kept to events that are rare and worth a look: a tracked page changed, an
alert rule hit, a Telegram post was edited or stopped being shown, a domain's
infrastructure moved. Routine volume (new posts, term matches) stays in the counts.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import quote

from ttw_core.timeutil import iso_z, parse_dt

TEXT_MAX = 160
MOVERS_N = 5
LIST_MAX = 25
NAMES_MAX = 3
EXCERPT_LEAD = 30
GATE_STEP = "opsec-gate"
HELD_BACK = "held back by the opsec gate"
OFFLINE_SKIP = "skipped: TTW_OFFLINE is set"
ROTATION_PREFIX = "records (rotation"
# A schedule that has been used before and has started nothing for this long is flagged.
SILENT_AFTER = 86400


@dataclass(frozen=True)
class Link:
    """A cell that points somewhere: on the web, in the local app, or both."""

    text: str
    url: str | None = None
    app: str | None = None


Cell = str | int | Link | None


@dataclass
class Block:
    title: str
    headers: list[str]
    rows: list[list[Cell]] = field(default_factory=list)
    empty: str = "(nothing in the window)"
    more: int = 0  # rows left out beyond LIST_MAX


@dataclass
class Section:
    key: str
    title: str
    app: str
    in_use: bool = True
    counts: dict[str, int] = field(default_factory=dict)
    signals: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)


@dataclass(frozen=True)
class Window:
    start: str
    end: str

    @property
    def args(self) -> tuple[str, str]:
        return (self.start, self.end)


# helpers --------------------------------------------------------------------------------


def _has(conn: sqlite3.Connection, *tables: str) -> bool:
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return all(t in names for t in tables)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _n(conn: sqlite3.Connection, sql: str, args: Sequence = ()) -> int:
    return int(conn.execute(sql, tuple(args)).fetchone()[0] or 0)


def _ago(iso: str, seconds: int) -> str:
    moment = parse_dt(iso)
    return iso_z(moment - timedelta(seconds=seconds)) if moment else iso


def _in(col: str) -> str:
    return f"{col} > ? AND {col} <= ?"


def short(text: str | None, limit: int = TEXT_MAX) -> str:
    one = " ".join((text or "").split())
    return one if len(one) <= limit else one[: limit - 3].rstrip() + "..."


def changed_excerpt(old: str | None, new: str | None, limit: int = TEXT_MAX) -> tuple[str, str]:
    """The same stretch of both texts, starting just before the first difference, so an
    edit deep inside a long post is visible instead of two identical openings."""
    a, b = " ".join((old or "").split()), " ".join((new or "").split())
    if a == b:
        return short(a, limit), "(same words; only spacing or markup changed)"
    same = 0
    while same < min(len(a), len(b)) and a[same] == b[same]:
        same += 1
    start = max(0, same - EXCERPT_LEAD)

    def cut(text: str) -> str:
        piece = text[start : start + limit].strip()
        return ("..." if start else "") + piece + ("..." if start + limit < len(text) else "")

    return cut(a), cut(b)


def _edit_sides(e: sqlite3.Row) -> tuple[str, str, str]:
    """(what changed, was, now) for a Telegram edit. When the words are the same, the
    sides show the addresses the post links to; a change in what it carries is named."""
    what = e["what"] or "text"
    kinds = [k.strip() for k in what.split(",")]
    was: list[str] = []
    now: list[str] = []
    if "text" in kinds:
        a, b = changed_excerpt(e["old_text"], e["new_text"])
        was.append(a)
        now.append(b)
    if "links" in kinds:
        for side, raw in ((was, e["old_links_json"]), (now, e["new_links_json"])):
            try:
                urls = sorted({str(x.get("url") or "") for x in json.loads(raw or "[]")} - {""})
            except (ValueError, AttributeError, TypeError):
                urls = []
            side.append("links: " + (", ".join(urls) or "(none)"))
    if "media" in kinds and not was:
        was.append("(what the post carries changed; see the Telegram page)")
        now.append("")
    return what, "; ".join(was), "; ".join(x for x in now if x)


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def names(items: Sequence[str], limit: int = NAMES_MAX) -> str:
    """'a, b, c and 4 more' from a list that may repeat; order of first appearance."""
    seen = list(dict.fromkeys(i for i in items if i))
    head = ", ".join(seen[:limit])
    return head + (f" and {len(seen) - limit} more" if len(seen) > limit else "")


def _block(title: str, headers: list[str], rows: list[list[Cell]], empty: str = "") -> Block:
    block = Block(title, headers, rows[:LIST_MAX], more=max(0, len(rows) - LIST_MAX))
    if empty:
        block.empty = empty
    return block


def _spans(
    conn: sqlite3.Connection,
    table: str,
    key: str,
    cols: Sequence[str],
    window: Window,
    usable: str = "1 = 1",
) -> dict[str, tuple[sqlite3.Row, sqlite3.Row]]:
    """For every key read inside the window: the reading that opens the window and the
    latest one. The opening reading is the last one at or before the window start, else
    the first one inside it. Keys with a single reading have nothing to compare.
    `usable` leaves out readings that carry no value (a preview that showed no count),
    so an empty reading is never taken as the baseline."""
    rows = conn.execute(
        f"""SELECT {key} AS k, snapshot_at, {", ".join(cols)} FROM {table}
            WHERE snapshot_at <= ? AND {usable} AND {key} IN
              (SELECT {key} FROM {table} WHERE {_in("snapshot_at")} AND {usable})
            ORDER BY {key}, snapshot_at""",
        (window.end, *window.args),
    ).fetchall()
    series: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        series.setdefault(r["k"], []).append(r)
    out = {}
    for k, readings in series.items():
        before = [r for r in readings if r["snapshot_at"] <= window.start]
        base = before[-1] if before else readings[0]
        if base["snapshot_at"] != readings[-1]["snapshot_at"]:
            out[k] = (base, readings[-1])
    return out


# readers --------------------------------------------------------------------------------


def archiver(conn: sqlite3.Connection, w: Window) -> Section | None:
    if not _has(conn, "tracked_urls", "archiver_captures", "text_diffs"):
        return None
    s = Section("archiver", "Page edits", "/archiver")
    s.in_use = _n(conn, "SELECT COUNT(*) FROM tracked_urls") > 0
    # For each capture in the window, the comparison that counts is the one against the
    # capture just before it in time (the archiver's own rule). Comparisons an operator
    # ran against older captures are also stored, and say nothing about this window.
    changed = conn.execute(
        f"""SELECT x.tracked_id, x.from_capture, x.to_capture, x.captured_at, x.url, x.label,
                   d.added_chars, d.removed_chars
            FROM (
              SELECT ac.tracked_id, c.id AS to_capture, c.captured_at, t.url, t.label,
                     (SELECT c2.id FROM archiver_captures a2
                        JOIN captures c2 ON c2.id = a2.capture_id
                       WHERE a2.tracked_id = ac.tracked_id AND c2.text_path IS NOT NULL
                         AND (c2.captured_at, c2.id) < (c.captured_at, c.id)
                       ORDER BY c2.captured_at DESC, c2.id DESC LIMIT 1) AS from_capture
              FROM archiver_captures ac
              JOIN captures c ON c.id = ac.capture_id
              JOIN tracked_urls t ON t.id = ac.tracked_id
              WHERE c.text_path IS NOT NULL AND {_in("c.captured_at")}
            ) x
            JOIN text_diffs d ON d.from_capture = x.from_capture AND d.to_capture = x.to_capture
            WHERE d.changed = 1
            ORDER BY x.captured_at DESC, x.to_capture DESC""",
        w.args,
    ).fetchall()
    troubles = conn.execute(
        f"""SELECT t.id AS tracked_id, t.url, t.label, ac.kind, c.captured_at, c.status, c.note
            FROM archiver_captures ac
            JOIN captures c ON c.id = ac.capture_id
            JOIN tracked_urls t ON t.id = ac.tracked_id
            WHERE ac.kind IN ('refusal', 'error') AND {_in("c.captured_at")}
            ORDER BY c.captured_at DESC, c.id DESC""",
        w.args,
    ).fetchall()
    s.counts = {
        "captures": _n(
            conn,
            f"""SELECT COUNT(*) FROM archiver_captures ac JOIN captures c ON c.id = ac.capture_id
                WHERE ac.kind NOT IN ('screenshot', 'manual_import') AND {_in("c.captured_at")}""",
            w.args,
        ),
        "pages changed": len({d["tracked_id"] for d in changed}),
        "refused": sum(1 for t in troubles if t["kind"] == "refusal"),
        "errors": sum(1 for t in troubles if t["kind"] == "error"),
    }
    if changed:
        s.signals.append(
            f"{plural(s.counts['pages changed'], 'tracked page')} changed text: "
            + names([d["label"] or d["url"] for d in changed])
        )
    for kind, word in (("refusal", "refused"), ("error", "failed")):
        hit = [t for t in troubles if t["kind"] == kind]
        if hit:
            s.problems.append(
                f"{plural(len(hit), 'capture')} {word}: "
                + names([t["label"] or t["url"] for t in hit])
            )
    s.blocks.append(
        _block(
            "Text changes",
            ["captured (UTC)", "page", "added chars", "removed chars"],
            [
                [
                    d["captured_at"],
                    Link(
                        d["label"] or d["url"],
                        d["url"],
                        f"/archiver/{d['tracked_id']}/diff?from_id={d['from_capture']}"
                        f"&to_id={d['to_capture']}",
                    ),
                    d["added_chars"],
                    d["removed_chars"],
                ]
                for d in changed
            ],
            "(no tracked page changed text in the window)",
        )
    )
    if troubles:
        s.blocks.append(
            _block(
                "Refusals and errors",
                ["captured (UTC)", "page", "kind", "status", "note"],
                [
                    [
                        t["captured_at"],
                        Link(t["label"] or t["url"], t["url"], f"/archiver/{t['tracked_id']}"),
                        t["kind"],
                        t["status"],
                        short(t["note"]),
                    ]
                    for t in troubles
                ],
            )
        )
    return s


def watch(conn: sqlite3.Connection, w: Window) -> Section | None:
    if not _has(conn, "watch_items", "watch_alerts", "watch_alert_rules", "watch_sources"):
        return None
    s = Section("watch", "Official sources", "/watch")
    s.in_use = _n(conn, "SELECT COUNT(*) FROM watch_items") > 0
    hits = conn.execute(
        f"""SELECT a.created_at, a.sentence, r.pattern, i.source, i.title, i.url
            FROM watch_alerts a
            JOIN watch_items i ON i.id = a.item_id
            JOIN watch_alert_rules r ON r.id = a.rule_id
            WHERE {_in("a.created_at")} ORDER BY a.created_at DESC, a.id DESC""",
        w.args,
    ).fetchall()
    new = conn.execute(
        f"""SELECT source, COUNT(*) AS n FROM watch_items WHERE {_in("first_seen_at")}
            GROUP BY source ORDER BY n DESC, source""",
        w.args,
    ).fetchall()
    failing = conn.execute(
        """SELECT name, last_run_at, last_status, last_error FROM watch_sources
           WHERE enabled = 1 AND last_error IS NOT NULL AND last_error != ''
             AND last_run_at > ? ORDER BY name""",
        (w.start,),
    ).fetchall()
    lost = conn.execute(
        f"""SELECT first_seen_at, source, title, url, status FROM watch_items
            WHERE status IN ('refused', 'error') AND {_in("first_seen_at")}
            ORDER BY first_seen_at DESC, id DESC""",
        w.args,
    ).fetchall()
    s.counts = {
        "new items": sum(r["n"] for r in new),
        "alert hits": len(hits),
        "sources failing": len(failing),
        "items not captured": len(lost),
    }
    if lost:
        why = names([r["source"] + ": " + r["status"] for r in lost])
        s.problems.append(
            f"{plural(len(lost), 'new official item')} could not be captured ({why}); "
            "alert rules were not checked against them"
        )
    if hits:
        s.signals.append(
            f"{plural(len(hits), 'official alert hit')} on "
            + names([f"`{h['pattern']}`" for h in hits])
        )
    if failing:
        s.problems.append(
            f"{plural(len(failing), 'official source')} failing: "
            + names([f["name"] for f in failing])
        )
    s.blocks.append(
        _block(
            "Alert hits",
            ["matched (UTC)", "rule", "source", "item", "sentence"],
            [
                [
                    h["created_at"],
                    h["pattern"],
                    h["source"],
                    Link(short(h["title"], 90) or h["url"], h["url"]),
                    short(h["sentence"]),
                ]
                for h in hits
            ],
            "(no alert rule matched in the window)",
        )
    )
    s.blocks.append(
        _block(
            "New items by source",
            ["source", "new items"],
            [[r["source"], r["n"]] for r in new],
            "(no new items in the window)",
        )
    )
    if lost:
        s.blocks.append(
            _block(
                "New items that could not be captured",
                ["first seen (UTC)", "source", "item", "why"],
                [
                    [r["first_seen_at"], r["source"],
                     Link(short(r["title"], 90) or r["url"], r["url"]), r["status"]]
                    for r in lost
                ],
            )
        )
    if failing:
        s.blocks.append(
            _block(
                "Sources failing",
                ["source", "last run (UTC)", "status", "error"],
                [
                    [f["name"], f["last_run_at"], f["last_status"], short(f["last_error"])]
                    for f in failing
                ],
            )
        )
    return s


def _bsky_url(uri: str, handle: str) -> str:
    return f"https://bsky.app/profile/{handle}/post/{uri.rsplit('/', 1)[-1]}"


def bsky(conn: sqlite3.Connection, w: Window) -> Section | None:
    tables = ("bsky_posts", "bsky_engagement", "bsky_matches", "bsky_watch_terms")
    if not _has(conn, *tables, "bsky_watch_accounts"):
        return None
    s = Section("bsky", "Bluesky", "/bsky")
    s.in_use = (
        _n(conn, "SELECT COUNT(*) FROM bsky_watch_terms")
        + _n(conn, "SELECT COUNT(*) FROM bsky_watch_accounts")
    ) > 0
    by_term = conn.execute(
        f"""SELECT t.set_name, t.query, COUNT(*) AS n
            FROM bsky_matches m
            JOIN bsky_watch_terms t ON t.id = m.term_id
            JOIN bsky_posts p ON p.uri = m.post_uri
            WHERE {_in("p.first_seen_at")}
            GROUP BY t.id ORDER BY n DESC, t.set_name, t.query""",
        w.args,
    ).fetchall()
    cols = ("likes", "reposts", "replies", "quotes")
    movers = []
    for uri, (base, last) in _spans(conn, "bsky_engagement", "uri", cols, w).items():
        was, now = sum(base[c] for c in cols), sum(last[c] for c in cols)
        if now > was:
            movers.append((now - was, uri, was, now, base["snapshot_at"]))
    movers.sort(key=lambda m: (-m[0], m[1]))
    s.counts = {
        "new posts": _n(
            conn, f"SELECT COUNT(*) FROM bsky_posts WHERE {_in('first_seen_at')}", w.args
        ),
        "term matches": sum(r["n"] for r in by_term),
        "posts gaining engagement": len(movers),
    }
    s.blocks.append(
        _block(
            "New posts by term",
            ["set", "term", "new posts"],
            [[r["set_name"], r["query"], r["n"]] for r in by_term],
            "(no new post matched a term in the window)",
        )
    )
    rows: list[list[Cell]] = []
    for delta, uri, was, now, since in movers[:MOVERS_N]:
        p = conn.execute(
            "SELECT author_handle, text FROM bsky_posts WHERE uri = ?", (uri,)
        ).fetchone()
        handle = p["author_handle"] if p else "unknown"
        rows.append(
            [
                Link("@" + handle, _bsky_url(uri, handle)),
                short(p["text"] if p else ""),
                f"+{delta}",
                was,
                now,
                since,
            ]
        )
    s.blocks.append(
        _block(
            f"Movers (largest rise in likes, reposts, replies and quotes, top {MOVERS_N})",
            ["post", "text", "rise", "was", "now", "compared with (UTC)"],
            rows,
            "(no post has two engagement readings to compare)",
        )
    )
    return s


def telegram(conn: sqlite3.Connection, w: Window) -> Section | None:
    tables = (
        "telegram_posts",
        "telegram_views",
        "telegram_post_edits",
        "telegram_matches",
        "telegram_watch_terms",
        "telegram_watch_channels",
        "telegram_channels",
    )
    if not _has(conn, *tables):
        return None
    s = Section("telegram", "Telegram", "/telegram")
    s.in_use = _n(conn, "SELECT COUNT(*) FROM telegram_watch_channels") > 0

    def post(ref: str) -> Link:
        channel = ref.split("/", 1)[0]
        return Link(ref, f"https://t.me/{ref}", f"/telegram?channel={quote(channel)}")

    by_term = conn.execute(
        f"""SELECT t.set_name, t.query, COUNT(*) AS n
            FROM telegram_matches m
            JOIN telegram_watch_terms t ON t.id = m.term_id
            JOIN telegram_posts p ON p.ref = m.ref
            WHERE {_in("p.first_seen_at")}
            GROUP BY t.id ORDER BY n DESC, t.set_name, t.query""",
        w.args,
    ).fetchall()
    detail = "what" in _columns(conn, "telegram_post_edits")
    edits = conn.execute(
        f"""SELECT seen_at, ref, old_text, new_text,
                   {"what, old_links_json, new_links_json" if detail else "NULL AS what"}
            FROM telegram_post_edits
            WHERE {_in("seen_at")} ORDER BY seen_at DESC, id DESC""",
        w.args,
    ).fetchall()
    missing = conn.execute(
        f"""SELECT ref, posted_at, missing_since, text FROM telegram_posts
            WHERE missing_since IS NOT NULL AND {_in("missing_since")}
            ORDER BY missing_since DESC, ref""",
        w.args,
    ).fetchall()
    unreadable = conn.execute(
        """SELECT DISTINCT c.username, c.last_error FROM telegram_channels c
           JOIN telegram_watch_channels wc ON wc.username = c.username
           WHERE c.last_error IS NOT NULL AND c.last_error != '' ORDER BY c.username"""
    ).fetchall()
    movers = []
    spans = _spans(conn, "telegram_views", "ref", ("views",), w, "views IS NOT NULL")
    for ref, (base, last) in spans.items():
        if last["views"] > base["views"]:
            movers.append(
                (last["views"] - base["views"], ref, base["views"], last["views"],
                 base["snapshot_at"])
            )
    movers.sort(key=lambda m: (-m[0], m[1]))
    s.counts = {
        "new posts": _n(
            conn, f"SELECT COUNT(*) FROM telegram_posts WHERE {_in('first_seen_at')}", w.args
        ),
        "term matches": sum(r["n"] for r in by_term),
        "edited": len({e["ref"] for e in edits}),
        "no longer shown": len(missing),
    }
    if edits:
        s.signals.append(
            f"{plural(s.counts['edited'], 'Telegram post')} edited in "
            + names(["@" + e["ref"].split("/", 1)[0] for e in edits])
        )
    if missing:
        s.signals.append(
            f"{plural(len(missing), 'Telegram post')} no longer shown in "
            + names(["@" + m["ref"].split("/", 1)[0] for m in missing])
        )
    if unreadable:
        s.problems.append(
            f"{plural(len(unreadable), 'Telegram channel')} unreadable: "
            + names(["@" + u["username"] for u in unreadable])
        )
    s.blocks.append(
        _block(
            "Edited posts",
            ["seen (UTC)", "post", "changed", "was", "now"],
            [[e["seen_at"], post(e["ref"]), *_edit_sides(e)] for e in edits],
            "(no edit seen in the window)",
        )
    )
    s.blocks.append(
        _block(
            "Posts no longer shown",
            ["not shown since (UTC)", "post", "posted (UTC)", "text as last seen"],
            [
                [m["missing_since"], post(m["ref"]), m["posted_at"], short(m["text"])]
                for m in missing
            ],
            "(no post dropped out of a preview in the window)",
        )
    )
    s.blocks.append(
        _block(
            "New posts by term",
            ["set", "term", "new posts"],
            [[r["set_name"], r["query"], r["n"]] for r in by_term],
            "(no new post matched a term in the window)",
        )
    )
    rows: list[list[Cell]] = []
    for delta, ref, was, now, since in movers[:MOVERS_N]:
        p = conn.execute("SELECT text FROM telegram_posts WHERE ref = ?", (ref,)).fetchone()
        rows.append([post(ref), short(p["text"] if p else ""), f"+{delta}", was, now, since])
    s.blocks.append(
        _block(
            f"Movers (largest rise in views, top {MOVERS_N})",
            ["post", "text", "rise", "was", "now", "compared with (UTC)"],
            rows,
            "(no post has two view readings to compare)",
        )
    )
    if unreadable:
        s.blocks.append(
            _block(
                "Channels unreadable",
                ["channel", "error"],
                [["@" + u["username"], short(u["last_error"])] for u in unreadable],
            )
        )
    return s


def reddit(conn: sqlite3.Connection, w: Window) -> Section | None:
    if not _has(conn, "reddit_posts", "reddit_post_stats", "reddit_comments", "reddit_tracked"):
        return None
    s = Section("reddit", "Reddit", "/reddit")
    s.in_use = _n(conn, "SELECT COUNT(*) FROM reddit_tracked") > 0
    new_comments = {
        r["post_id"]: r["n"]
        for r in conn.execute(
            f"""SELECT post_id, COUNT(*) AS n FROM reddit_comments
                WHERE {_in("first_seen_at")} GROUP BY post_id""",
            w.args,
        )
    }
    spans = _spans(conn, "reddit_post_stats", "post_id", ("score", "num_comments"), w)
    rows: list[list[Cell]] = []
    tracked = {r[0] for r in conn.execute("SELECT post_id FROM reddit_tracked")}
    for post_id in sorted((set(spans) | set(new_comments)) & tracked):
        p = conn.execute(
            "SELECT subreddit, title, permalink FROM reddit_posts WHERE id = ?", (post_id,)
        ).fetchone()
        if p is None:
            continue
        link = p["permalink"] or ""
        if link.startswith("/"):
            link = "https://www.reddit.com" + link
        base, last = spans.get(post_id, (None, None))

        def move(col: str, base=base, last=last) -> str:
            if base is None or base[col] is None or last[col] is None:
                return ""
            return f"{base[col]} to {last[col]} ({last[col] - base[col]:+d})"

        rows.append(
            [
                Link(short(p["title"], 90), link or None, f"/reddit/{post_id}"),
                "r/" + p["subreddit"],
                move("score"),
                move("num_comments"),
                new_comments.get(post_id, 0),
            ]
        )
    s.counts = {
        "threads with new readings": len(set(spans) & tracked),
        "new comments": sum(n for post_id, n in new_comments.items() if post_id in tracked),
    }
    s.blocks.append(
        _block(
            "Tracked threads that moved",
            ["thread", "subreddit", "score", "comments", "new comments stored"],
            rows,
            "(no tracked thread was read twice or gained comments in the window)",
        )
    )
    return s


def domains(conn: sqlite3.Connection, w: Window) -> Section | None:
    if not _has(conn, "domain_domains", "domain_runs", "domain_changes"):
        return None
    s = Section("domains", "Domains", "/domains")
    s.in_use = _n(conn, "SELECT COUNT(*) FROM domain_domains") > 0
    changes = conn.execute(
        f"""SELECT noticed_at, domain, source, target, field, old_value, new_value
            FROM domain_changes WHERE {_in("noticed_at")}
            ORDER BY noticed_at DESC, id DESC""",
        w.args,
    ).fetchall()
    failures = conn.execute(
        f"""SELECT source, COUNT(*) AS n, COUNT(DISTINCT domain) AS d, MIN(error) AS sample
            FROM domain_runs WHERE status != 'ok' AND {_in("ran_at")}
            GROUP BY source ORDER BY n DESC, source""",
        w.args,
    ).fetchall()
    # an address moving inside the same hosting network is a pool rotating, not a move
    real = [c for c in changes if not c["field"].startswith(ROTATION_PREFIX)]
    s.counts = {
        "lookups": _n(conn, f"SELECT COUNT(*) FROM domain_runs WHERE {_in('ran_at')}", w.args),
        "changes": len(real),
        "address rotations": len(changes) - len(real),
        "failed lookups": sum(f["n"] for f in failures),
    }
    if real:
        changed = [c["domain"] for c in real]
        s.signals.append(
            f"{plural(len(real), 'infrastructure change')} on "
            f"{plural(len(set(changed)), 'domain')}: {names(changed)}"
        )
    for f in failures:
        s.problems.append(
            f"{plural(f['n'], f['source'] + ' lookup')} failed across "
            f"{plural(f['d'], 'domain')} ({short(f['sample'], 80)})"
        )
    s.blocks.append(
        _block(
            "Changes since the previous lookup",
            ["noticed (UTC)", "domain", "source", "field", "was", "now"],
            [
                [
                    c["noticed_at"],
                    Link(c["domain"], None, f"/domains/{quote(c['domain'])}"),
                    f"{c['source']} {c['target']}".strip(),
                    c["field"],
                    short(c["old_value"], 80),
                    short(c["new_value"], 80),
                ]
                for c in changes
            ],
            "(no registration, DNS, network or certificate change in the window)",
        )
    )
    if failures:
        s.blocks.append(
            _block(
                "Failed lookups",
                ["source", "failures", "domains", "example"],
                [[f["source"], f["n"], f["d"], short(f["sample"])] for f in failures],
            )
        )
    return s


def tracers(conn: sqlite3.Connection, w: Window) -> Section | None:
    has_trace = _has(conn, "trace_cases", "trace_pickups")
    has_cite = _has(conn, "cite_cases", "cite_candidates", "cite_edges")
    if not has_trace and not has_cite:
        return None
    s = Section("tracers", "Propagation and citations", "/trace")
    rows: list[list[Cell]] = []
    cases = found = edges = 0
    if has_trace:
        cases += _n(conn, "SELECT COUNT(*) FROM trace_cases")
        for r in conn.execute(
            f"""SELECT c.slug, COUNT(*) AS n,
                       SUM(CASE WHEN p.relevant = 1 THEN 1 ELSE 0 END) AS rel
                FROM trace_pickups p JOIN trace_cases c ON c.id = p.case_id
                WHERE {_in("p.created_at")} GROUP BY c.id ORDER BY n DESC, c.slug""",
            w.args,
        ):
            found += r["n"]
            rows.append(
                [Link(r["slug"], None, f"/trace/{r['slug']}"), "propagation", r["n"],
                 r["rel"] or 0, ""]
            )
    if has_cite:
        cases += _n(conn, "SELECT COUNT(*) FROM cite_cases")
        new_edges = {
            r["case_id"]: r["n"]
            for r in conn.execute(
                f"""SELECT e.case_id, COUNT(*) AS n FROM cite_edges e
                    JOIN cite_candidates k ON k.id = e.candidate_id
                    WHERE {_in("k.added_at")} GROUP BY e.case_id""",
                w.args,
            )
        }
        new_found = {
            r["case_id"]: r
            for r in conn.execute(
                f"""SELECT case_id, COUNT(*) AS n,
                           SUM(CASE WHEN relevant = 1 THEN 1 ELSE 0 END) AS rel
                    FROM cite_candidates WHERE {_in("added_at")} GROUP BY case_id""",
                w.args,
            )
        }
        for case_id in sorted(set(new_edges) | set(new_found)):
            slug = conn.execute(
                "SELECT slug FROM cite_cases WHERE id = ?", (case_id,)
            ).fetchone()["slug"]
            f = new_found.get(case_id)
            found += f["n"] if f else 0
            edges += new_edges.get(case_id, 0)
            rows.append(
                [
                    Link(slug, None, f"/cite/{slug}"),
                    "citation",
                    f["n"] if f else 0,
                    (f["rel"] or 0) if f else 0,
                    new_edges.get(case_id, 0),
                ]
            )
    s.in_use = cases > 0
    s.counts = {"new candidates": found, "citation edges on new candidates": edges}
    s.blocks.append(
        _block(
            "Cases with new material",
            ["case", "tracer", "new candidates", "of which relevant", "edges on new candidates"],
            rows,
            "(no case gained candidates or edges in the window)",
        )
    )
    return s


def collection(conn: sqlite3.Connection, w: Window) -> Section | None:
    s = Section("collection", "Collection health", "/runner")
    # a screenshot is the picture of a capture, not a request with an answer of its own
    shots = (
        "id NOT IN (SELECT capture_id FROM archiver_captures WHERE kind = 'screenshot')"
        if _has(conn, "archiver_captures")
        else "1 = 1"
    )
    by_tool = conn.execute(
        f"""SELECT tool, COUNT(*) AS n,
                   SUM(CASE WHEN status IS NULL OR status >= 400 THEN 1 ELSE 0 END) AS bad
            FROM captures WHERE {_in("captured_at")} AND {shots}
            GROUP BY tool ORDER BY n DESC, tool""",
        w.args,
    ).fetchall()
    s.counts = {"captures": sum(r["n"] for r in by_tool)}
    s.blocks.append(
        _block(
            "Captures stored by tool",
            ["tool", "captures", "without a 2xx or 3xx answer"],
            [[r["tool"], r["n"], r["bad"] or 0] for r in by_tool],
            "(nothing was captured in the window)",
        )
    )

    if _has(conn, "runner_runs", "runner_step_runs"):
        runs = _n(conn, f"SELECT COUNT(*) FROM runner_runs WHERE {_in('started_at')}", w.args)
        failed = conn.execute(
            f"""SELECT started_at, step, result, error FROM runner_step_runs
                WHERE status = 'failed' AND {_in("started_at")} ORDER BY id DESC""",
            w.args,
        ).fetchall()
        skipped = conn.execute(
            f"""SELECT step, result, COUNT(*) AS n FROM runner_step_runs
                WHERE status = 'skipped' AND {_in("started_at")}
                GROUP BY step, result ORDER BY n DESC, step""",
            w.args,
        ).fetchall()
        steps = [f for f in failed if f["step"] != GATE_STEP]
        # A hold is told by the steps it held back, not by the gate row's status: under
        # policy warn the check itself is recorded as ok while nothing is collected.
        held = conn.execute(
            f"""SELECT DISTINCT run_id FROM runner_step_runs
                WHERE status = 'skipped' AND result LIKE ? AND {_in("started_at")}
                ORDER BY run_id DESC""",
            (HELD_BACK + "%", *w.args),
        ).fetchall()
        s.counts.update({"runs": runs, "failed steps": len(steps), "gate holds": len(held)})
        if held:
            why = conn.execute(
                "SELECT result FROM runner_step_runs WHERE run_id = ? AND step = ?",
                (held[0]["run_id"], GATE_STEP),
            ).fetchone()
            s.problems.append(
                f"the opsec gate held the network steps back in {plural(len(held), 'run')} "
                f"({short(why['result'] if why else '', 100)})"
            )
        if steps:
            s.problems.append(
                f"{plural(len(steps), 'runner step')} failed: "
                + names([f"{f['step']} ({short(f['error'] or f['result'], 80)})" for f in steps])
            )
        offline_runs = _n(
            conn,
            f"""SELECT COUNT(DISTINCT run_id) FROM runner_step_runs
                WHERE status = 'skipped' AND result LIKE ? AND {_in("started_at")}""",
            (OFFLINE_SKIP + "%", *w.args),
        )
        if offline_runs:
            s.problems.append(
                f"TTW_OFFLINE was set: {plural(offline_runs, 'run')} skipped every network "
                "step, so nothing was collected by them"
            )
        last = conn.execute(
            "SELECT started_at FROM runner_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        scheduled = _n(conn, "SELECT COUNT(*) FROM runner_runs WHERE trigger = 'schedule'")
        if scheduled and last is not None and last["started_at"] <= _ago(w.end, SILENT_AFTER):
            s.problems.append(
                f"no run has started since {last['started_at']} (is the schedule still loaded?)"
            )
        if failed:
            s.blocks.append(
                _block(
                    "Failed steps",
                    ["started (UTC)", "step", "what happened"],
                    [[f["started_at"], f["step"], short(f["error"] or f["result"])]
                     for f in failed],
                )
            )
        if skipped:
            s.blocks.append(
                _block(
                    "Skipped steps",
                    ["step", "reason", "times"],
                    [[k["step"], short(k["result"]), k["n"]] for k in skipped],
                )
            )

    if _has(conn, "domain_opsec_runs"):
        last = conn.execute(
            "SELECT ran_at, verdict, network, country, egress_ip FROM domain_opsec_runs "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if last is not None:
            s.blocks.append(
                _block(
                    "Latest opsec check",
                    ["checked (UTC)", "verdict", "exit address", "exit network", "country"],
                    [[last["ran_at"], last["verdict"], last["egress_ip"], last["network"],
                      last["country"]]],
                )
            )

    if _has(conn, "app_jobs"):
        jobs = conn.execute(
            f"""SELECT id, tool, name FROM app_jobs
                WHERE status = 'failed' AND {_in("COALESCE(finished_at, created_at)")}
                ORDER BY id DESC""",
            w.args,
        ).fetchall()
        s.counts["failed app jobs"] = len(jobs)
        if jobs:
            s.problems.append(
                f"{plural(len(jobs), 'web app job')} failed: "
                + names([f"{j['tool']} {j['name']} (job {j['id']})" for j in jobs])
            )

    if _has(conn, "evidence_manifests") and _n(conn, "SELECT COUNT(*) FROM evidence_manifests"):
        # Day by day: a day's manifest must be at least as new as that day's last
        # capture. Today is left out (its manifest is not due yet), and so is a day no
        # manifest run has had the chance to revisit.
        today = w.end[:10]
        days = conn.execute(
            f"""SELECT substr(captured_at, 1, 10) AS day FROM captures
                WHERE {_in("captured_at")} GROUP BY day ORDER BY day""",
            w.args,
        ).fetchall()
        uncovered = []
        for d in (r["day"] for r in days if r["day"] < today):
            latest = conn.execute(
                "SELECT MAX(captured_at) FROM captures WHERE substr(captured_at, 1, 10) = ?", (d,)
            ).fetchone()[0]
            manifest = conn.execute(
                "SELECT generated_at FROM evidence_manifests WHERE date = ? AND superseded = 0 "
                "ORDER BY id DESC LIMIT 1",
                (d,),
            ).fetchone()
            revisited = _n(
                conn,
                "SELECT COUNT(*) FROM evidence_manifests WHERE generated_at > ? "
                "AND substr(generated_at, 1, 10) > ?",
                (latest, d),
            )
            if revisited and (manifest is None or manifest["generated_at"] < latest):
                uncovered.append(d)
        if uncovered:
            s.problems.append(
                f"captures of {names(uncovered)} are in no evidence manifest: the manifest for "
                "that day was written before them (or never) and later runs did not redo it"
            )
    return s


Reader = Callable[[sqlite3.Connection, Window], Section | None]
READERS: tuple[tuple[str, str, Reader], ...] = (
    ("archiver", "Page edits", archiver),
    ("watch", "Official sources", watch),
    ("bsky", "Bluesky", bsky),
    ("telegram", "Telegram", telegram),
    ("reddit", "Reddit", reddit),
    ("domains", "Domains", domains),
    ("tracers", "Propagation and citations", tracers),
    ("collection", "Collection health", collection),
)


def collect(conn: sqlite3.Connection, window: Window) -> list[Section]:
    """Every section that exists in this database, in reading order. A reader that
    breaks (a schema it does not expect) becomes a problem line, not a dead brief."""
    out = []
    for key, title, reader in READERS:
        try:
            section = reader(conn, window)
        except sqlite3.Error as exc:
            section = Section(key, title, "/")
            section.problems.append(f"{title} could not be read ({type(exc).__name__}: {exc})")
        if section is not None:
            out.append(section)
    return out
