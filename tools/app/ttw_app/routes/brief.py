"""Brief page: one cross-tool view of a window of time, read live from the database."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from ttw_brief.core import DEFAULT_SINCE, LAST, Brief
from ttw_brief.render import counts_text
from ttw_brief.sections import Link

from ttw_app.deps import data_dir, get_conn, redirect, render, templates
from ttw_core.timeutil import iso_z

router = APIRouter(prefix="/brief")
WINDOWS = [
    ("24h", "the last 24 hours"),
    ("48h", "the last 48 hours"),
    ("7d", "the last 7 days"),
    (LAST, "since the last written brief"),
]

templates.env.tests["link"] = lambda cell: isinstance(cell, Link)
templates.env.filters["counts_text"] = counts_text


def _brief(conn: sqlite3.Connection) -> Brief:
    return Brief(conn=conn, data_dir=data_dir())


@router.get("")
def index(
    request: Request, since: str = DEFAULT_SINCE, conn: sqlite3.Connection = Depends(get_conn)
):
    brief = _brief(conn)
    since = since.strip().lower() or DEFAULT_SINCE
    ctx = {}
    try:
        data = brief.collect(since)
    except ValueError as exc:
        ctx["err"] = f"{exc}, or 'last'"
        since = DEFAULT_SINCE
        data = brief.collect(since)
    windows = WINDOWS if since in dict(WINDOWS) else [*WINDOWS, (since, f"the last {since}")]
    return render(
        request,
        "brief/index.html",
        active="brief",
        data=data,
        since=since,
        windows=windows,
        start=iso_z(data.start),
        end=iso_z(data.end),
        history=brief.history(10),
        **ctx,
    )


@router.post("/write")
def write(since: str = Form(LAST), conn: sqlite3.Connection = Depends(get_conn)):
    try:
        result = _brief(conn).write(since.strip().lower() or LAST)
    except ValueError as exc:
        return redirect("/brief", err=f"{exc}, or 'last'")
    return redirect(
        f"/reports/brief/{result.path.name}",
        msg=f"Brief written: {result.data.attention_text().splitlines()[0]}.",
    )
