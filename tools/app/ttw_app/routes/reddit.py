"""Reddit collector pages: credentials status, search, tracked threads, thread view, reports."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from ttw_reddit.core import RedditCollector

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core.timeutil import parse_interval

router = APIRouter(prefix="/reddit")
TOOL = "reddit-collector"


def _fixture_client():
    """The tool's own fixture client, for demos without credentials."""
    from pathlib import Path

    import ttw_reddit
    from ttw_reddit.client import FixtureClient

    base = Path(ttw_reddit.__file__).resolve().parent.parent / "tests" / "fixtures" / "reddit"
    return FixtureClient(base)


def _coll(conn: sqlite3.Connection, mode: str = "live") -> RedditCollector:
    client = _fixture_client() if mode == "fixtures" else None
    return RedditCollector(conn=conn, client=client, data_dir=data_dir())


@router.get("")
def index(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    coll = _coll(conn)
    present, explanation = coll.credentials_status()
    return render(
        request,
        "reddit/index.html",
        active="reddit",
        creds_present=present,
        creds_note=explanation,
        tracked=coll.tracked(),
        posts=coll.posts(limit=100),
    )


@router.post("/search")
def search(
    request: Request,
    query: str = Form(...),
    subs: str = Form(""),
    since: str = Form("7d"),
    limit: int = Form(100),
    mode: str = Form("live"),
    track_top: int = Form(0),
):
    try:
        since_s = parse_interval(since)
    except ValueError as exc:
        return redirect("/reddit", err=str(exc))
    sub_list = [s.strip() for s in subs.replace("r/", "").split(",") if s.strip()] or None

    def job(ctx: JobContext) -> str:
        coll = _coll(ctx.conn, mode)
        rows = coll.search(query, sub_list, since_seconds=since_s, limit=limit)
        for r in rows[:20]:
            ctx.log(
                f"{r['score'] if 'score' in r.keys() else '?':>6}  r/{r['subreddit']}  {r['title']}"
            )
        tracked = 0
        for r in rows[: track_top or 0]:
            coll.track(r["id"], every="12h")
            tracked += 1
        return f"{len(rows)} posts stored" + (f", {tracked} tracked" if tracked else "")

    params = {"query": query, "subs": subs, "since": since, "mode": mode}
    job_id = request.app.state.runner.submit(TOOL, "search", job, params)
    return redirect("/reddit", msg=f"Search queued as job {job_id}.")


@router.post("/thread")
def thread(request: Request, ref: str = Form(...), mode: str = Form("live"), track: str = Form("")):
    ref = ref.strip()

    def job(ctx: JobContext) -> str:
        coll = _coll(ctx.conn, mode)
        row = coll.thread(ref)
        if track:
            coll.track(row["id"], every="12h")
        return f"stored {row['id']} r/{row['subreddit']} {row['title']}"

    job_id = request.app.state.runner.submit(TOOL, "thread", job, {"ref": ref, "mode": mode})
    return redirect("/reddit", msg=f"Thread fetch queued as job {job_id}.")


@router.post("/run")
def run(request: Request, mode: str = Form("live")):
    def job(ctx: JobContext) -> str:
        ids = _coll(ctx.conn, mode).run()
        ctx.log("snapshotted: " + ", ".join(ids) if ids else "nothing due")
        return f"{len(ids)} threads snapshotted"

    job_id = request.app.state.runner.submit(TOOL, "run", job, {"mode": mode})
    return redirect("/reddit", msg=f"Snapshot run queued as job {job_id}.")


@router.post("/{post_id}/untrack")
def untrack(post_id: str, conn=Depends(get_conn)):
    _coll(conn).untrack(post_id)
    return redirect("/reddit", msg=f"{post_id} no longer tracked.")


@router.get("/{post_id}")
def post_page(request: Request, post_id: str, conn: sqlite3.Connection = Depends(get_conn)):
    coll = _coll(conn)
    post = coll.post(post_id)
    if post is None:
        raise HTTPException(404, "post not stored")
    return render(
        request,
        "reddit/post.html",
        active="reddit",
        post=post,
        stats=coll.stats_history(post_id),
        comments=coll.comments(post_id),
    )


@router.post("/{post_id}/report")
def report(post_id: str, anonymise: str = Form(""), conn=Depends(get_conn)):
    path = _coll(conn).write_report(post_id, anonymise=bool(anonymise))
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")


@router.post("/digest")
def digest(since: str = Form("24h"), anonymise: str = Form("1"), conn=Depends(get_conn)):
    try:
        since_s = parse_interval(since)
    except ValueError as exc:
        return redirect("/reddit", err=str(exc))
    path = _coll(conn).write_digest(since_seconds=since_s, anonymise=bool(anonymise))
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")
