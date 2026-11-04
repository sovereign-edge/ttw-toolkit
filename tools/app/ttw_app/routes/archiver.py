"""Archiver pages: tracked URLs, per-URL timeline with diffs, actions as background jobs."""

from __future__ import annotations

import html
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core import store
from ttw_core.browser import availability as browser_availability
from ttw_core.timeutil import format_interval, parse_interval

router = APIRouter(prefix="/archiver")
TOOL = "archiver"


def _archiver(conn: sqlite3.Connection):
    from ttw_archiver.core import Archiver

    return Archiver(conn=conn, data_dir=data_dir())


def _describe(o) -> str:
    status = o.status if o.status is not None else "-"
    line = f"[{o.kind}] capture {o.capture_id} status={status} sha={o.sha256[:12]}"
    if o.changed is not None:
        line += " changed=" + ("YES" if o.changed else "no")
    if o.note:
        line += f" ({o.note})"
    return line


@router.get("")
def index(request: Request, changed: int = 0, conn: sqlite3.Connection = Depends(get_conn)):
    arch = _archiver(conn)
    rows = arch.list_tracked(changed_only=bool(changed))
    return render(
        request,
        "archiver/index.html",
        active="archiver",
        rows=rows,
        changed=changed,
        due=[r["id"] for r in arch.due()],
        format_interval=format_interval,
    )


@router.post("/add")
def add(
    request: Request,
    url: str = Form(...),
    label: str = Form(""),
    every: str = Form(""),
    browser: str = Form(""),
):
    url = url.strip()
    use_browser = browser.strip().lower() in ("1", "on", "true", "yes")
    if not url.startswith(("http://", "https://")):
        return redirect("/archiver", err="URL must start with http:// or https://")
    if every.strip():
        try:
            parse_interval(every)
        except ValueError as exc:
            return redirect("/archiver", err=str(exc))

    def job(ctx: JobContext) -> str:
        arch = _archiver(ctx.conn)
        tracked, outcome, earliest = arch.add(
            url, label=label.strip() or None, every=every.strip() or None, browser=use_browser
        )
        ctx.log(f"tracked #{tracked['id']} {url}" + (" (browser)" if tracked["browser"] else ""))
        ctx.log(_describe(outcome))
        if outcome.instruction:
            ctx.log(outcome.instruction)
        ctx.log(
            f"earliest wayback: {earliest.archived_at} {earliest.archive_url}"
            if earliest
            else "earliest wayback: none found"
        )
        return _describe(outcome)

    job_id = request.app.state.runner.submit(
        TOOL, "add", job, {"url": url, "label": label, "every": every, "browser": use_browser}
    )
    return redirect("/archiver", msg=f"Capturing {url} in job {job_id}.")


@router.get("/{tracked_id}")
def detail(request: Request, tracked_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    arch = _archiver(conn)
    tracked = arch.resolve(tracked_id)
    if tracked is None:
        raise HTTPException(404, "not tracked")
    caps = arch.captures_for(tracked_id)
    diffs = arch.diffs_for(tracked_id)
    changed_by_to = {d["to_capture"]: bool(d["changed"]) for d in diffs}
    return render(
        request,
        "archiver/detail.html",
        active="archiver",
        t=tracked,
        caps=caps,
        diffs=diffs,
        changed_by_to=changed_by_to,
        snaps=arch.snapshots_for(tracked_id),
        attempts=[a for a in arch.attempts_for(tracked_id) if not a["ok"]],
        format_interval=format_interval,
        diff_html=_diff_html,
    )


def _diff_html(text: str) -> str:
    out = []
    for line in (text or "").splitlines():
        esc = html.escape(line)
        if line.startswith("+++") or line.startswith("---"):
            out.append(f'<span class="hunk">{esc}</span>')
        elif line.startswith("@@"):
            out.append(f'<span class="hunk">{esc}</span>')
        elif line.startswith("+"):
            out.append(f'<span class="add">{esc}</span>')
        elif line.startswith("-"):
            out.append(f'<span class="del">{esc}</span>')
        else:
            out.append(esc)
    return "\n".join(out) or "(identical text)"


@router.post("/{tracked_id}/capture")
def capture(request: Request, tracked_id: int):
    def job(ctx: JobContext) -> str:
        arch = _archiver(ctx.conn)
        o = arch.capture(tracked_id)
        ctx.log(_describe(o))
        if o.instruction:
            ctx.log(o.instruction)
        return _describe(o)

    job_id = request.app.state.runner.submit(TOOL, "capture", job, {"tracked_id": tracked_id})
    return redirect(f"/archiver/{tracked_id}", msg=f"Capture queued as job {job_id}.")


@router.post("/{tracked_id}/capture-browser")
def capture_browser(request: Request, tracked_id: int):
    a = browser_availability()
    if not a.ok:
        return redirect(f"/archiver/{tracked_id}", err=f"Headless browser {a}")

    def job(ctx: JobContext) -> str:
        arch = _archiver(ctx.conn)
        o = arch.capture(tracked_id, browser=True)
        ctx.log(_describe(o))
        if o.screenshot_capture_id:
            ctx.log(f"screenshot stored as capture {o.screenshot_capture_id}")
        if o.instruction:
            ctx.log(o.instruction)
        return _describe(o)

    job_id = request.app.state.runner.submit(
        TOOL, "capture-browser", job, {"tracked_id": tracked_id}
    )
    return redirect(f"/archiver/{tracked_id}", msg=f"Browser capture queued as job {job_id}.")


_MEDIA = {
    "html": "text/html; charset=utf-8",
    "png": "image/png",
    "txt": "text/plain; charset=utf-8",
}


@router.get("/capture/{capture_id}/file")
def capture_file(capture_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    """Serve a capture's raw file as stored (a screenshot, or the HTML itself)."""
    row = conn.execute(
        "SELECT raw_path FROM captures WHERE id = ? AND tool = ?", (capture_id, TOOL)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "no such archiver capture")
    base = data_dir().resolve()
    path = (base / row["raw_path"]).resolve()
    if not str(path).startswith(str(base)) or not path.is_file():
        raise HTTPException(404, "raw file missing")
    ext = path.suffix.lstrip(".").lower()
    return FileResponse(
        str(path), media_type=_MEDIA.get(ext, "application/octet-stream"), filename=path.name
    )


@router.post("/{tracked_id}/wayback")
def wayback(request: Request, tracked_id: int):
    def job(ctx: JobContext) -> str:
        arch = _archiver(ctx.conn)
        snap, result = arch.wayback_save(tracked_id)
        if snap:
            ctx.log(f"saved: {snap.archived_at} {snap.archive_url}")
            return f"saved {snap.archive_url}"
        status = result.status if result.status is not None else "no response"
        msg = (
            f"Save Page Now failed (status {status}) {result.error or result.reason or ''}".strip()
        )
        ctx.log(msg)
        raise RuntimeError(msg)

    job_id = request.app.state.runner.submit(TOOL, "wayback", job, {"tracked_id": tracked_id})
    return redirect(f"/archiver/{tracked_id}", msg=f"Wayback submission queued as job {job_id}.")


@router.post("/{tracked_id}/report")
def report(tracked_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    arch = _archiver(conn)
    try:
        path = arch.write_report(tracked_id)
    except LookupError as exc:
        return redirect(f"/archiver/{tracked_id}", err=str(exc))
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")


@router.post("/{tracked_id}/import")
async def import_copy(
    request: Request,
    tracked_id: int,
    file: UploadFile = File(...),
    captured_at: str = Form(""),
):
    body = await file.read()
    if not body:
        return redirect(f"/archiver/{tracked_id}", err="Empty file.")
    conn = store.connect(data_dir() / "ttw.db")
    try:
        arch = _archiver(conn)
        tracked = arch.resolve(tracked_id)
        if tracked is None:
            raise HTTPException(404, "not tracked")
        incoming = data_dir() / "incoming" / TOOL
        incoming.mkdir(parents=True, exist_ok=True)
        name = Path(file.filename or "saved.html").name
        tmp = incoming / name
        tmp.write_bytes(body)
        o = arch.import_file(tmp, tracked["url"], captured_at=captured_at.strip() or None)
        tmp.unlink(missing_ok=True)
    finally:
        conn.close()
    return redirect(f"/archiver/{tracked_id}", msg=_describe(o))


@router.post("/run")
def run_due(request: Request):
    def job(ctx: JobContext) -> str:
        arch = _archiver(ctx.conn)
        outcomes = arch.run()
        for o in outcomes:
            ctx.log(_describe(o) + f" {o.url}")
        return f"{len(outcomes)} captured" if outcomes else "nothing due"

    job_id = request.app.state.runner.submit(TOOL, "run", job, {})
    return redirect("/archiver", msg=f"Scheduled run queued as job {job_id}.")


@router.get("/{tracked_id}/diff")
def diff_view(
    request: Request,
    tracked_id: int,
    from_id: int | None = None,
    to_id: int | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    arch = _archiver(conn)
    tracked = arch.resolve(tracked_id)
    if tracked is None:
        raise HTTPException(404, "not tracked")
    try:
        d = arch.diff(tracked, from_id, to_id)
    except LookupError as exc:
        return redirect(f"/archiver/{tracked_id}", err=str(exc))
    return redirect(f"/archiver/{tracked_id}#diff-{d['id']}")
