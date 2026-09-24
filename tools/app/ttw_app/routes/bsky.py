"""Bluesky monitor pages: watchlist, pull and snapshot jobs, posts, digest."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from ttw_bsky.core import BskyMonitor

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core.timeutil import parse_interval

router = APIRouter(prefix="/bsky")
TOOL = "bsky-monitor"


def _mon(conn: sqlite3.Connection) -> BskyMonitor:
    return BskyMonitor(conn=conn, data_dir=data_dir())


def _since(text: str, default: int = 86400) -> int:
    text = (text or "").strip()
    return parse_interval(text) if text else default


@router.get("")
def index(
    request: Request,
    set_name: str = "",
    since: str = "7d",
    conn: sqlite3.Connection = Depends(get_conn),
):
    mon = _mon(conn)
    try:
        since_s = _since(since, 7 * 86400)
    except ValueError:
        since_s = 7 * 86400
    return render(
        request,
        "bsky/index.html",
        active="bsky",
        watchlist=mon.watchlist(),
        sets=mon.sets(),
        set_name=set_name,
        since=since,
        posts=mon.posts(set_name=set_name or None, since_seconds=since_s, limit=150),
    )


@router.post("/terms/add")
def add_term(query: str = Form(...), set_name: str = Form(...), conn=Depends(get_conn)):
    if not query.strip() or not set_name.strip():
        return redirect("/bsky", err="Both the query and the set name are needed.")
    _mon(conn).add_term(query.strip(), set_name.strip())
    return redirect("/bsky", msg=f"Added term to set {set_name.strip()}.")


@router.post("/terms/{term_id}/remove")
def remove_term(term_id: int, conn=Depends(get_conn)):
    _mon(conn).remove_term(term_id)
    return redirect("/bsky", msg="Term removed.")


@router.post("/accounts/add")
def add_account(request: Request, handle: str = Form(...), set_name: str = Form(...)):
    handle, set_name = handle.strip().lstrip("@"), set_name.strip()
    if not handle or not set_name:
        return redirect("/bsky", err="Both the handle and the set name are needed.")

    def job(ctx: JobContext) -> str:
        row = _mon(ctx.conn).add_account(handle, set_name)
        ctx.log(f"{row['handle']} -> {row['did']}")
        return f"{row['handle']} added to {set_name}"

    job_id = request.app.state.runner.submit(TOOL, "add-account", job, {"handle": handle})
    return redirect("/bsky", msg=f"Resolving {handle} in job {job_id}.")


@router.post("/accounts/{account_id}/remove")
def remove_account(account_id: int, conn=Depends(get_conn)):
    _mon(conn).remove_account(account_id)
    return redirect("/bsky", msg="Account removed.")


@router.post("/pull")
def pull(request: Request, set_name: str = Form(""), since: str = Form("24h")):
    try:
        since_s = _since(since)
    except ValueError as exc:
        return redirect("/bsky", err=str(exc))

    def job(ctx: JobContext) -> str:
        s = _mon(ctx.conn).pull(set_name=set_name or None, since_seconds=since_s)
        for e in s.errors:
            ctx.log("error: " + e)
        ctx.log(
            f"new={s.new_posts} updated={s.updated_posts} matches={s.matches} "
            f"accounts={s.accounts_pulled} requests={s.requests}"
        )
        return f"{s.new_posts} new posts, {s.matches} matches, {len(s.errors)} errors"

    job_id = request.app.state.runner.submit(TOOL, "pull", job, {"set": set_name, "since": since})
    return redirect("/bsky", msg=f"Pull queued as job {job_id}.")


@router.post("/snapshot")
def snapshot(request: Request):
    def job(ctx: JobContext) -> str:
        n = _mon(ctx.conn).snapshot(days=7)
        ctx.log(f"{n} engagement rows written")
        return f"{n} engagement rows"

    job_id = request.app.state.runner.submit(TOOL, "snapshot", job, {})
    return redirect("/bsky", msg=f"Engagement snapshot queued as job {job_id}.")


@router.post("/thread")
def thread(request: Request, uri: str = Form(...)):
    uri = uri.strip()

    def job(ctx: JobContext) -> str:
        s = _mon(ctx.conn).thread(uri)
        ctx.log(f"root {s.root_uri}: {s.posts_stored} posts stored")
        return f"{s.posts_stored} posts stored"

    job_id = request.app.state.runner.submit(TOOL, "thread", job, {"uri": uri})
    return redirect("/bsky", msg=f"Thread capture queued as job {job_id}.")


@router.post("/digest")
def digest(set_name: str = Form(""), since: str = Form("24h"), conn=Depends(get_conn)):
    try:
        since_s = _since(since)
    except ValueError as exc:
        return redirect("/bsky", err=str(exc))
    path = _mon(conn).write_digest(set_name=set_name or None, since_seconds=since_s)
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")
