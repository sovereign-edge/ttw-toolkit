"""Official source watcher pages: sources, alerts, run, items, hits, pair check, digest."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from ttw_watch.core import OfficialWatch

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core.timeutil import parse_interval

router = APIRouter(prefix="/watch")
TOOL = "official-watch"


def _watch(conn: sqlite3.Connection) -> OfficialWatch:
    return OfficialWatch(conn=conn, data_dir=data_dir())


@router.get("")
def index(request: Request, since: str = "7d", conn: sqlite3.Connection = Depends(get_conn)):
    w = _watch(conn)
    try:
        since_s = parse_interval(since)
    except ValueError:
        since_s, since = 7 * 86400, "7d"
    return render(
        request,
        "watch/index.html",
        active="watch",
        sources=w.sources(),
        alerts=w.alerts(),
        items=w.items(since_seconds=since_s, limit=150),
        hits=w.alert_hits(since_seconds=since_s, limit=100),
        failures=w.failures(since_seconds=since_s),
        pairs=w.pairs(),
        since=since,
    )


@router.post("/sources/add")
def add_source(
    name: str = Form(...),
    url: str = Form(...),
    type: str = Form("html-index"),
    lang: str = Form("en"),
    pair_key: str = Form(""),
    selector: str = Form(""),
    every: str = Form("30m"),
    conn=Depends(get_conn),
):
    try:
        parse_interval(every)
    except ValueError as exc:
        return redirect("/watch", err=str(exc))
    _watch(conn).add_source(
        name.strip(),
        url.strip(),
        type,
        lang,
        pair_key.strip() or None,
        selector.strip() or None,
        every,
    )
    return redirect("/watch", msg=f"Source {name.strip()} added (unverified until its first run).")


@router.post("/sources/{name}/enable")
def enable_source(name: str, conn=Depends(get_conn)):
    _watch(conn).set_enabled(name, True)
    return redirect("/watch", msg=f"{name} enabled.")


@router.post("/sources/{name}/disable")
def disable_source(name: str, conn=Depends(get_conn)):
    _watch(conn).set_enabled(name, False)
    return redirect("/watch", msg=f"{name} disabled.")


@router.post("/alerts/add")
def add_alert(pattern: str = Form(...), lang: str = Form("any"), conn=Depends(get_conn)):
    if not pattern.strip():
        return redirect("/watch", err="Pattern is empty.")
    _watch(conn).add_alert(pattern.strip(), lang)
    return redirect("/watch", msg="Alert rule added.")


@router.post("/alerts/{rule_id}/remove")
def remove_alert(rule_id: int, conn=Depends(get_conn)):
    _watch(conn).remove_alert(rule_id)
    return redirect("/watch", msg="Alert rule removed.")


@router.post("/run")
def run(request: Request, force: str = Form(""), source: str = Form("")):
    names = [source] if source else None
    forced = bool(force)

    def job(ctx: JobContext) -> str:
        s = _watch(ctx.conn).run(source_names=names, force=forced)
        for it in s.new_items:
            ctx.log(f"new [{it['source']}] {it['title']} {it['url']}")
        for a in s.alerts:
            ctx.log(f"ALERT {a['pattern'] if 'pattern' in a.keys() else ''}: {a['sentence']}")
        for src, reason in s.failures:
            ctx.log(f"failed {src}: {reason}")
        if s.skipped_not_due:
            ctx.log("not due: " + ", ".join(s.skipped_not_due))
        return (
            f"{len(s.new_items)} new items, {len(s.alerts)} alert hits, "
            f"{len(s.failures)} failures, {s.archived} archived"
        )

    job_id = request.app.state.runner.submit(TOOL, "run", job, {"force": forced, "source": source})
    return redirect("/watch", msg=f"Run queued as job {job_id}.")


@router.get("/pair/{pair_key}")
def pair(request: Request, pair_key: str, conn: sqlite3.Connection = Depends(get_conn)):
    result = _watch(conn).pair_check(pair_key)
    return render(request, "watch/pair.html", active="watch", result=result)


@router.post("/digest")
def digest(since: str = Form("24h"), conn=Depends(get_conn)):
    try:
        since_s = parse_interval(since)
    except ValueError as exc:
        return redirect("/watch", err=str(exc))
    path = _watch(conn).write_digest(since_seconds=since_s)
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")
