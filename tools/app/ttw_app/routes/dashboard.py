from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from ttw_app.deps import data_dir, get_conn, render
from ttw_app.jobs import list_jobs
from ttw_app.routes.reports import scan_reports

router = APIRouter()


def _count(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.OperationalError:
        return 0


def _attention(conn: sqlite3.Connection) -> list[tuple[str, int, str]]:
    """What the brief would put on top for the last 24 hours."""
    try:
        from ttw_brief.core import Brief
    except ImportError:
        return []
    try:
        data = Brief(conn=conn, data_dir=data_dir()).collect("24h")
    except Exception:  # noqa: BLE001 - the dashboard must open even if the brief cannot
        return []
    return [
        ("signals, last 24h", len(data.signals), "/brief"),
        ("collection problems, last 24h", len(data.problems), "/brief"),
    ]


@router.get("/")
def dashboard(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    stats = [
        ("captures, all tools", _count(conn, "SELECT COUNT(*) FROM captures"), "/archiver"),
        ("tracked URLs", _count(conn, "SELECT COUNT(*) FROM tracked_urls"), "/archiver"),
        (
            "URLs with text changes",
            _count(conn, "SELECT COUNT(DISTINCT tracked_id) FROM text_diffs WHERE changed = 1"),
            "/archiver?changed=1",
        ),
        ("Bluesky posts", _count(conn, "SELECT COUNT(*) FROM bsky_posts"), "/bsky"),
        ("Telegram posts", _count(conn, "SELECT COUNT(*) FROM telegram_posts"), "/telegram"),
        ("official items", _count(conn, "SELECT COUNT(*) FROM watch_items"), "/watch"),
        ("official alert hits", _count(conn, "SELECT COUNT(*) FROM watch_alerts"), "/watch"),
        ("Reddit posts", _count(conn, "SELECT COUNT(*) FROM reddit_posts"), "/reddit"),
        ("propagation cases", _count(conn, "SELECT COUNT(*) FROM trace_cases"), "/trace"),
        ("domains under watch", _count(conn, "SELECT COUNT(*) FROM domain_domains"), "/domains"),
    ]
    stats = _attention(conn) + stats
    reports = scan_reports()[:8]
    return render(
        request,
        "dashboard.html",
        active="dashboard",
        stats=stats,
        jobs=list_jobs(conn, 8),
        reports=reports,
    )
