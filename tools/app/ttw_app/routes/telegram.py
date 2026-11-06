"""Telegram collector pages: watchlist, pull, search, single post and digest jobs, posts."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from ttw_telegram import digest as tg_digest
from ttw_telegram import preview
from ttw_telegram.core import TelegramCollector

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core.timeutil import parse_interval

router = APIRouter(prefix="/telegram")
TOOL = "telegram-collector"


def _col(conn: sqlite3.Connection) -> TelegramCollector:
    return TelegramCollector(conn=conn, data_dir=data_dir())


def _since(text: str, default: int = 86400) -> int:
    text = (text or "").strip()
    return parse_interval(text) if text else default


@router.get("")
def index(
    request: Request,
    set_name: str = "",
    channel: str = "",
    since: str = "7d",
    ref: str = "",
    conn: sqlite3.Connection = Depends(get_conn),
):
    col = _col(conn)
    err = None
    try:
        since_s = _since(since, 7 * 86400)
    except ValueError as exc:
        since_s, err = 7 * 86400, str(exc)
    channel_filter = None
    if channel.strip():
        try:
            channel_filter = preview.normalise_username(channel)
        except ValueError as exc:
            err = str(exc)
    one = None
    if ref.strip():
        try:
            one = preview.post_ref(*preview.parse_post_ref(ref))
        except ValueError as exc:
            err = str(exc)
    return render(
        request,
        "telegram/index.html",
        active="telegram",
        watchlist=col.watchlist(),
        sets=col.sets(),
        set_name=set_name,
        channel=channel,
        since=since,
        err=err or request.query_params.get("err"),
        ref=one,
        # a link from search or a story names one post: show it however old it is
        posts=col.posts(ref=one, limit=1)
        if one
        else col.posts(
            set_name=set_name or None, since_seconds=since_s, channel=channel_filter, limit=150
        ),
        channels=col.channels(),
        edits=[
            {"seen_at": e["seen_at"], "ref": e["ref"], "sides": tg_digest.edit_sides(e, 600)}
            for e in col.edits(since_seconds=since_s)[:50]
        ],
        missing=col.missing(since_seconds=since_s)[:50],
    )


@router.post("/terms/add")
def add_term(query: str = Form(...), set_name: str = Form(...), conn=Depends(get_conn)):
    if not query.strip() or not set_name.strip():
        return redirect("/telegram", err="Both the query and the set name are needed.")
    _col(conn).add_term(query.strip(), set_name.strip())
    return redirect("/telegram", msg=f"Added term to set {set_name.strip()}.")


@router.post("/terms/{term_id}/remove")
def remove_term(term_id: int, conn=Depends(get_conn)):
    _col(conn).remove_term(term_id)
    return redirect("/telegram", msg="Term removed.")


@router.post("/channels/add")
def add_channel(request: Request, channel: str = Form(...), set_name: str = Form(...)):
    set_name = set_name.strip()
    try:
        username = preview.normalise_username(channel)
    except ValueError as exc:
        return redirect("/telegram", err=str(exc))
    if not set_name:
        return redirect("/telegram", err="The set name is needed.")

    def job(ctx: JobContext) -> str:
        row = _col(ctx.conn).add_channel(username, set_name)
        ctx.log(f"@{row['username']}: {row['title'] or '(no title)'}")
        if row["last_error"]:
            ctx.log("error: " + row["last_error"])
            return f"@{row['username']} added with an error: {row['last_error']}"
        return f"@{row['username']} added to {set_name} ({row['title']})"

    job_id = request.app.state.runner.submit(TOOL, "add-channel", job, {"channel": username})
    return redirect("/telegram", msg=f"Reading @{username} in job {job_id}.")


@router.post("/channels/{channel_id}/remove")
def remove_channel(channel_id: int, conn=Depends(get_conn)):
    _col(conn).remove_channel(channel_id)
    return redirect("/telegram", msg="Channel removed from the watchlist.")


@router.post("/pull")
def pull(request: Request, set_name: str = Form(""), since: str = Form("24h")):
    try:
        since_s = _since(since)
    except ValueError as exc:
        return redirect("/telegram", err=str(exc))

    def job(ctx: JobContext) -> str:
        s = _col(ctx.conn).pull(set_name=set_name or None, since_seconds=since_s)
        for e in s.errors:
            ctx.log("error: " + e)
        ctx.log(
            f"new={s.new_posts} seen_again={s.seen_again} edited={s.edited_posts} "
            f"missing={s.missing_posts} matches={s.matches} channels={s.channels_pulled} "
            f"requests={s.requests}"
        )
        return (
            f"{s.new_posts} new posts, {s.edited_posts} edited, {s.missing_posts} no longer "
            f"shown, {s.matches} matches, {len(s.errors)} errors"
        )

    job_id = request.app.state.runner.submit(
        TOOL, "pull", job, {"set": set_name, "since": since}
    )
    return redirect("/telegram", msg=f"Pull queued as job {job_id}.")


@router.post("/search")
def search(
    request: Request, channel: str = Form(...), query: str = Form(...), pages: int = Form(1)
):
    query = query.strip()
    try:
        username = preview.normalise_username(channel)
    except ValueError as exc:
        return redirect("/telegram", err=str(exc))
    if not query:
        return redirect("/telegram", err="A search query is needed.")

    def job(ctx: JobContext) -> str:
        s = _col(ctx.conn).search(username, query, pages=max(1, min(pages, 10)))
        for e in s.errors:
            ctx.log("error: " + e)
        ctx.log(f"posts={s.posts_seen} new={s.new_posts} requests={s.requests}")
        return f"{s.posts_seen} posts returned, {s.new_posts} new, {len(s.errors)} errors"

    job_id = request.app.state.runner.submit(
        TOOL, "search", job, {"channel": username, "query": query}
    )
    return redirect("/telegram", msg=f"Search queued as job {job_id}.")


@router.post("/post")
def post(request: Request, ref: str = Form(...)):
    try:
        username, post_id = preview.parse_post_ref(ref)
    except ValueError as exc:
        return redirect("/telegram", err=str(exc))

    def job(ctx: JobContext) -> str:
        p = _col(ctx.conn).post(f"{username}/{post_id}")
        state = "new" if p.new else ("edited since last seen" if p.edited else "seen before")
        ctx.log(f"{p.ref}: {state} (capture {p.capture_id})")
        return f"{p.ref}: {state}"

    job_id = request.app.state.runner.submit(TOOL, "post", job, {"ref": f"{username}/{post_id}"})
    return redirect("/telegram", msg=f"Post capture queued as job {job_id}.")


@router.post("/digest")
def digest(set_name: str = Form(""), since: str = Form("24h"), conn=Depends(get_conn)):
    try:
        since_s = _since(since)
    except ValueError as exc:
        return redirect("/telegram", err=str(exc))
    path = _col(conn).write_digest(set_name=set_name or None, since_seconds=since_s)
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")
