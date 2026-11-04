"""Cross-tool search page: query form, results with snippets and app links, index job."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from ttw_story.search import KINDS, QueryError, Search

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core.timeutil import parse_interval

router = APIRouter(prefix="/search")
TOOL = "story"
TOOL_NAMES = [
    "archiver",
    "bsky-monitor",
    "telegram-collector",
    "official-watch",
    "reddit-collector",
    "propagation-tracer",
    "story",
]


def _search(conn: sqlite3.Connection) -> Search:
    return Search(conn=conn, data_dir=data_dir())


@router.get("")
def index(
    request: Request,
    q: str = "",
    kind: str = "",
    tool: str = "",
    since: str = "",
    limit: int = 30,
    conn: sqlite3.Connection = Depends(get_conn),
):
    s = _search(conn)
    hits, err = [], None
    since_s = None
    if since.strip():
        try:
            since_s = parse_interval(since)
        except ValueError as exc:
            err = str(exc)
    if q.strip() and err is None:
        try:
            hits = s.query(
                q,
                kind=kind or None,
                tool=tool or None,
                since_seconds=since_s,
                limit=max(1, min(limit, 200)),
            )
        except QueryError as exc:
            err = str(exc)
    counts = s.counts()
    return render(
        request,
        "search/index.html",
        active="search",
        q=q,
        kind=kind,
        tool=tool,
        since=since,
        limit=limit,
        kinds=KINDS,
        tool_names=TOOL_NAMES,
        hits=hits,
        counts=counts,
        total=sum(counts.values()),
        err=err or request.query_params.get("err"),
    )


@router.post("/index")
def run_index(request: Request):
    def job(ctx: JobContext) -> str:
        summary = Search(conn=ctx.conn, data_dir=ctx.data_dir).index()
        for kind, c in sorted(summary.by_kind.items()):
            ctx.log(f"{kind}: added {c['added']}, updated {c['updated']}, skipped {c['skipped']}")
        return (
            f"{summary.added} added, {summary.updated} updated, {summary.skipped} unchanged "
            f"({summary.total} documents)"
        )

    job_id = request.app.state.runner.submit(TOOL, "index", job, {})
    return redirect("/search", msg=f"Indexing queued as job {job_id}.")
