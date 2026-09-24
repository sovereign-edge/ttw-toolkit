"""Evidence provenance pages: WARC sync and verify, daily manifests, timestamps, export."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import FileResponse
from ttw_evidence.core import Evidence

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core.report import slugify
from ttw_core.timeutil import parse_interval

router = APIRouter(prefix="/evidence")
TOOL = "evidence"


def _ev(conn: sqlite3.Connection) -> Evidence:
    return Evidence(conn=conn, data_dir=data_dir())


def _summary(obj) -> str:
    if hasattr(obj, "__dataclass_fields__"):
        return ", ".join(f"{k}={getattr(obj, k)}" for k in obj.__dataclass_fields__)
    return str(obj)


@router.get("")
def index(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    ev = _ev(conn)
    unwarced = conn.execute(
        "SELECT COUNT(*) FROM captures WHERE warc_record_id IS NULL"
    ).fetchone()[0]
    warc_dir = data_dir() / "warc"
    warc_files = sorted(warc_dir.rglob("*.warc.gz")) if warc_dir.exists() else []
    return render(
        request,
        "evidence/index.html",
        active="evidence",
        manifests=ev.manifests(),
        timestamps=ev.timestamps(),
        unwarced=unwarced,
        warc_files=[(p.relative_to(data_dir()), p.stat().st_size) for p in warc_files],
    )


@router.post("/warc/sync")
def warc_sync(request: Request):
    def job(ctx: JobContext) -> str:
        s = _ev(ctx.conn).warc_sync()
        ctx.log(_summary(s))
        return _summary(s)

    job_id = request.app.state.runner.submit(TOOL, "warc-sync", job, {})
    return redirect("/evidence", msg=f"WARC backfill queued as job {job_id}.")


@router.post("/warc/verify")
def warc_verify(request: Request, since: str = Form("7d")):
    try:
        parse_interval(since)
    except ValueError as exc:
        return redirect("/evidence", err=str(exc))

    def job(ctx: JobContext) -> str:
        checks = _ev(ctx.conn).warc_verify(since=since)
        bad = [c for c in checks if c.result != "ok"]
        for c in bad:
            ctx.log(f"{c.result} capture {c.capture_id}: {c.detail}")
        return f"{len(checks)} records checked, {len(bad)} not ok"

    job_id = request.app.state.runner.submit(TOOL, "warc-verify", job, {"since": since})
    return redirect("/evidence", msg=f"WARC verification queued as job {job_id}.")


@router.post("/manifest")
def manifest(request: Request, date: str = Form("")):
    day = date.strip() or None

    def job(ctx: JobContext) -> str:
        m = _ev(ctx.conn).manifest(date=day)
        ctx.log(_summary(m))
        return _summary(m)

    job_id = request.app.state.runner.submit(TOOL, "manifest", job, {"date": day})
    return redirect("/evidence", msg=f"Manifest generation queued as job {job_id}.")


@router.post("/timestamp")
def timestamp(request: Request, date: str = Form("")):
    day = date.strip() or None

    def job(ctx: JobContext) -> str:
        results = _ev(ctx.conn).timestamp(date=day)
        for t in results:
            ctx.log(_summary(t))
        ok = [t for t in results if t.verified]
        return f"{len(results)} timestamps obtained, {len(ok)} verified" + (
            "; " + "; ".join(t.error for t in results if t.error)
            if any(t.error for t in results)
            else ""
        )

    job_id = request.app.state.runner.submit(TOOL, "timestamp", job, {"date": day})
    return redirect("/evidence", msg=f"Timestamping queued as job {job_id}.")


@router.post("/verify")
def verify(request: Request, date: str = Form("")):
    day = date.strip() or None

    def job(ctx: JobContext) -> str:
        lines = _ev(ctx.conn).verify(date=day)
        bad = [x for x in lines if x.result != "ok"]
        for x in bad:
            ctx.log(f"{x.result} {x.kind} {x.path}: {x.detail}")
        return f"{len(lines)} checks, {len(bad)} not ok"

    job_id = request.app.state.runner.submit(TOOL, "verify", job, {"date": day})
    return redirect("/evidence", msg=f"Verification queued as job {job_id}.")


@router.post("/export")
def export(
    request: Request,
    url: str = Form(""),
    tool: str = Form(""),
    since: str = Form(""),
    story: str = Form(""),
    conn: sqlite3.Connection = Depends(get_conn),
):
    out_dir = data_dir() / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    kwargs = {}
    if url.strip():
        kwargs["url"] = url.strip()
    if tool.strip():
        kwargs["tool"] = tool.strip()
    if since.strip():
        try:
            parse_interval(since)
        except ValueError as exc:
            return redirect("/evidence", err=str(exc))
        kwargs["since"] = since.strip()
    if story.strip():
        kwargs["story"] = story.strip()
    if not kwargs:
        return redirect("/evidence", err="Choose a tracked URL, a tool and window, or a story.")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    label = slugify(url or story or tool or "bundle")
    out_file = out_dir / f"ttw-evidence_{label}_{stamp}.zip"
    try:
        result = _ev(conn).export(out=out_file, **kwargs)
    except Exception as exc:  # noqa: BLE001 - shown to the person, not hidden
        return redirect("/evidence", err=f"Export failed: {exc}")
    path = Path(result.path)
    return FileResponse(str(path), filename=path.name, media_type="application/zip")
