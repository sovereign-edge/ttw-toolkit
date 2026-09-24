"""Digest rendering: Markdown sections and the posts-per-hour sparkline. No I/O."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from ttw_bsky import xrpc
from ttw_core import report
from ttw_core.timeutil import iso_z, parse_dt

SPARK_CHARS = " ▁▂▃▄▅▆▇█"
TOP_N = 10
MOVERS_N = 5
TEXT_MAX = 280


def total(row: sqlite3.Row | dict) -> int:
    return (
        int(row["likes"] or 0)
        + int(row["reposts"] or 0)
        + int(row["replies"] or 0)
        + int(row["quotes"] or 0)
    )


def sparkline(counts: Sequence[int]) -> str:
    peak = max(counts) if counts else 0
    if peak <= 0:
        return " " * len(counts)
    top = len(SPARK_CHARS) - 1
    return "".join(SPARK_CHARS[0 if c <= 0 else max(1, round(c / peak * top))] for c in counts)


def hourly_counts(times: Iterable[str | None], start: datetime, end: datetime) -> list[int]:
    """Posts per hour from the hour containing start up to the hour containing end."""
    first = start.replace(minute=0, second=0, microsecond=0)
    hours = int((end - first).total_seconds() // 3600) + 1
    counts = [0] * max(hours, 1)
    for t in times:
        dt = parse_dt(t)
        if dt is None:
            continue
        idx = int((dt - first).total_seconds() // 3600)
        if 0 <= idx < len(counts):
            counts[idx] += 1
    return counts


def hourly_sparkline(times: Iterable[str | None], start: datetime, end: datetime) -> str:
    counts = hourly_counts(times, start, end)
    first = start.replace(minute=0, second=0, microsecond=0)
    last = first + timedelta(hours=len(counts))
    return f"{iso_z(first)} |{sparkline(counts)}| {iso_z(last)}  (max {max(counts)} per hour)"


def short(text: str, limit: int = TEXT_MAX) -> str:
    one = " ".join(text.split())
    return one if len(one) <= limit else one[: limit - 3].rstrip() + "..."


def post_line(row: sqlite3.Row | dict, extra: str = "") -> str:
    link = xrpc.post_url(row["author_handle"], row["uri"])
    when = row["created_at"] or "unknown time"
    eng = (
        f"likes {row['likes'] or 0}, reposts {row['reposts'] or 0}, "
        f"replies {row['replies'] or 0}, quotes {row['quotes'] or 0}"
    )
    text = short(row["text"]).replace("\n", " ")
    return f"- **@{row['author_handle']}** {when}: {text}  \n  {eng}{extra}. [link]({link})"


def render_set(
    set_name: str,
    terms: Sequence[sqlite3.Row],
    accounts: Sequence[sqlite3.Row],
    posts: Sequence[sqlite3.Row],
    movers: Sequence[dict],
    start: datetime,
    end: datetime,
) -> str:
    lines = [f"## Set: {set_name}", ""]
    lines.append(
        f"{len(posts)} posts between {iso_z(start)} and {iso_z(end)}; "
        f"{len(terms)} terms, {len(accounts)} accounts on the watchlist."
    )
    lines.append("")
    lines.append("### Posts per hour")
    lines.append("")
    lines.append(report.code_block(hourly_sparkline([p["created_at"] for p in posts], start, end)))
    lines.append("")

    lines.append("### New posts by term")
    lines.append("")
    by_term: dict[str, list[sqlite3.Row]] = {t["query"]: [] for t in terms}
    for p in posts:
        for q in (p["terms"] or "").split("\n"):
            if q in by_term:
                by_term[q].append(p)
    for query, rows in by_term.items():
        lines.append(f"#### `{query}` ({len(rows)})")
        lines.append("")
        if not rows:
            lines.append("- (no posts)")
        for p in sorted(rows, key=lambda r: r["created_at"] or "", reverse=True):
            lines.append(post_line(p))
        lines.append("")

    lines.append(f"### Top {TOP_N} by engagement")
    lines.append("")
    top = sorted(posts, key=lambda r: (total(r), r["created_at"] or ""), reverse=True)[:TOP_N]
    if not top:
        lines.append("- (no posts)")
    for i, p in enumerate(top, 1):
        lines.append(post_line(p, extra=f", total {total(p)}").replace("- **", f"{i}. **", 1))
    lines.append("")

    lines.append("### Watchlist accounts posting about a term")
    lines.append("")
    watched = {a["did"] for a in accounts if a["did"]} | {a["handle"] for a in accounts}
    hits = [
        p
        for p in posts
        if (p["author_did"] in watched or p["author_handle"] in watched) and p["terms"]
    ]
    if not hits:
        lines.append("- (none)")
    for p in hits:
        lines.append(post_line(p, extra=f"; terms: {p['terms'].replace(chr(10), '; ')}"))
    lines.append("")

    lines.append(
        f"### Movers (largest engagement rise since the previous snapshot, top {MOVERS_N})"
    )
    lines.append("")
    if not movers:
        lines.append("- (no post has two snapshots yet; run `ttw-bsky snapshot` later)")
    for m in movers[:MOVERS_N]:
        lines.append(
            post_line(
                m,
                extra=(
                    f"; +{m['delta']} since {m['previous_at']} "
                    f"(was {m['previous_total']}, now {total(m)})"
                ),
            )
        )
    lines.append("")
    return "\n".join(lines)
