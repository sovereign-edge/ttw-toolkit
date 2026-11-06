"""Digest rendering: Markdown sections per watch set. No I/O."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime

from ttw_core import report
from ttw_core.report import hourly_sparkline
from ttw_core.timeutil import iso_z
from ttw_telegram import preview

TOP_N = 10
MOVERS_N = 5
TEXT_MAX = 280


def short(text: str | None, limit: int = TEXT_MAX) -> str:
    """One line of a post's text for the digest, with Markdown markup escaped: what a
    channel wrote must show as written, not become an image or a relabelled link."""
    one = " ".join((text or "").split())
    return report.plain(one if len(one) <= limit else one[: limit - 3].rstrip() + "...")


def edit_sides(e: sqlite3.Row | dict, limit: int = 160) -> tuple[str, str, str]:
    """(what changed, was, now) for one edit row. When the words are the same the
    sides show what did change: the linked addresses, or what the post carries."""
    keys = e.keys()
    what = (e["what"] if "what" in keys else None) or "text"
    kinds = [w.strip() for w in what.split(",")]
    was: list[str] = []
    now: list[str] = []
    if "text" in kinds:
        was.append(short(e["old_text"], limit) or "(no text)")
        now.append(short(e["new_text"], limit) or "(no text)")
    if "links" in kinds:
        old = preview.link_signature(json.loads(e["old_links_json"] or "[]"))
        new = preview.link_signature(json.loads(e["new_links_json"] or "[]"))
        was.append("links: " + (", ".join(old) or "(none)"))
        now.append("links: " + (", ".join(new) or "(none)"))
    if "media" in kinds:
        old = preview.media_signature(json.loads(e["old_media_json"] or "{}"))
        new = preview.media_signature(json.loads(e["new_media_json"] or "{}"))
        was.append("carries: " + (", ".join(old) or "(nothing)"))
        now.append("carries: " + (", ".join(new) or "(nothing)"))
    return what, "; ".join(was), "; ".join(now)


def post_line(row: sqlite3.Row | dict, extra: str = "") -> str:
    link = preview.post_url(row["ref"])
    when = row["posted_at"] or "unknown time"
    views = row["views_raw"] if "views_raw" in row.keys() and row["views_raw"] else row["views"]
    bits = [f"views {views if views is not None else '?'}"]
    if row["forwarded_from"]:
        bits.append(f"forwarded from {row['forwarded_from']}")
    if row["reply_to"]:
        bits.append(f"reply to {row['reply_to']}")
    text = short(row["text"]) or "(no text, media only)"
    return f"- **@{row['channel']}** {when}: {text}  \n  {', '.join(bits)}{extra}. [link]({link})"


def render_set(
    set_name: str,
    channels: Sequence[sqlite3.Row],
    terms: Sequence[sqlite3.Row],
    posts: Sequence[sqlite3.Row],
    movers: Sequence[dict],
    edits: Sequence[sqlite3.Row],
    missing: Sequence[sqlite3.Row],
    subscribers: Mapping[str, dict | None],
    start: datetime,
    end: datetime,
) -> str:
    lines = [f"## Set: {set_name}", ""]
    lines.append(
        f"{len(posts)} posts between {iso_z(start)} and {iso_z(end)}; "
        f"{len(channels)} channels, {len(terms)} terms on the watchlist."
    )
    lines.append("")

    lines.append("### Channels")
    lines.append("")
    if not channels:
        lines.append("- (none)")
    else:
        rows = []
        per_channel = Counter(p["channel"] for p in posts)
        for c in channels:
            s = subscribers.get(c["username"])
            subs = s["subscribers"] if s else ""
            delta = ""
            if s and s["delta"] is not None:
                delta = f"{s['delta']:+d} since {s['previous_at']}"
            rows.append(
                [
                    "@" + c["username"],
                    c["title"] or "",
                    subs,
                    delta,
                    per_channel.get(c["username"], 0),
                    c["last_error"] or "",
                ]
            )
        lines.append(
            report.table(
                ["channel", "title", "subscribers", "change", "posts in window", "last error"],
                rows,
            )
        )
    lines.append("")

    lines.append("### Posts per hour")
    lines.append("")
    lines.append(report.code_block(hourly_sparkline([p["posted_at"] for p in posts], start, end)))
    lines.append("")

    lines.append("### New posts by term")
    lines.append("")
    by_term: dict[str, list[sqlite3.Row]] = {t["query"]: [] for t in terms}
    for p in posts:
        for q in (p["terms"] or "").split("\n"):
            if q in by_term:
                by_term[q].append(p)
    if not by_term:
        lines.append("- (no terms on the watchlist)")
    for query, rows in by_term.items():
        lines.append(f"#### `{query}` ({len(rows)})")
        lines.append("")
        if not rows:
            lines.append("- (no posts)")
        for p in sorted(rows, key=lambda r: r["posted_at"] or "", reverse=True):
            lines.append(post_line(p))
        lines.append("")

    lines.append(f"### Top {TOP_N} by views")
    lines.append("")
    top = sorted(posts, key=lambda r: (r["views"] or 0, r["posted_at"] or ""), reverse=True)
    top = top[:TOP_N]
    if not top:
        lines.append("- (no posts)")
    for i, p in enumerate(top, 1):
        lines.append(post_line(p).replace("- **", f"{i}. **", 1))
    lines.append("")

    lines.append("### Forwarded from")
    lines.append("")
    sources = Counter(p["forwarded_from"] for p in posts if p["forwarded_from"])
    if not sources:
        lines.append("- (no forwards in the window)")
    else:
        lines.append(
            report.table(["source", "forwards"], sorted(sources.items(), key=lambda x: -x[1]))
        )
    lines.append("")

    lines.append("### Edited posts")
    lines.append("")
    if not edits:
        lines.append("- (none seen in the window)")
    for e in edits:
        what, was, now = edit_sides(e)
        lines.append(
            f"- **@{e['channel']}** {e['ref']} edited ({what}) by {e['seen_at']}: "
            f"was: {was}  \n  now: {now}. [link]({preview.post_url(e['ref'])})"
        )
    lines.append("")

    lines.append("### Posts no longer shown")
    lines.append("")
    if not missing:
        lines.append("- (none noticed in the window)")
    for p in missing:
        lines.append(
            f"- **@{p['channel']}** {p['ref']} posted {p['posted_at'] or '?'}, "
            f"not shown since {p['missing_since']}: {short(p['text'], 160)}"
        )
    lines.append("")

    lines.append(f"### Movers (largest rise in views since the previous reading, top {MOVERS_N})")
    lines.append("")
    if not movers:
        lines.append("- (no post has two readings yet; pull again later)")
    for m in movers[:MOVERS_N]:
        lines.append(
            post_line(
                m,
                extra=(
                    f"; +{m['delta']} since {m['previous_at']} "
                    f"(was {m['previous_views']}, now {m['views']})"
                ),
            )
        )
    lines.append("")
    return "\n".join(lines)
