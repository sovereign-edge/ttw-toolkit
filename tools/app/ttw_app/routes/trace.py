"""Propagation tracer pages: cases, search and capture jobs, ledger, timeline, report."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from ttw_trace.core import Tracer

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core import store

router = APIRouter(prefix="/trace")
TOOL = "propagation-tracer"
ROWS_PER_PICKUP = 25  # the full ledger is in the written report


def _tracer(conn: sqlite3.Connection) -> Tracer:
    return Tracer(conn=conn, data_dir=data_dir())


@router.get("")
def index(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    t = _tracer(conn)
    return render(
        request, "trace/index.html", active="trace", cases=t.cases(), providers=t.providers_status()
    )


@router.post("/new")
async def new_case(
    request: Request,
    origin_url: str = Form(...),
    slug: str = Form(...),
    file: UploadFile | None = File(None),
):
    origin_url, slug = origin_url.strip(), slug.strip()
    if not slug or not origin_url.startswith(("http://", "https://")):
        return redirect("/trace", err="A slug and an http(s) origin URL are needed.")
    import_path: Path | None = None
    if file is not None and file.filename:
        body = await file.read()
        if body:
            incoming = data_dir() / "incoming" / TOOL
            incoming.mkdir(parents=True, exist_ok=True)
            import_path = incoming / Path(file.filename).name
            import_path.write_bytes(body)

    def job(ctx: JobContext) -> str:
        case = _tracer(ctx.conn).new_case(origin_url, slug, import_file=import_path)
        if import_path is not None:
            import_path.unlink(missing_ok=True)
        n = len(_tracer(ctx.conn).claims(slug))
        ctx.log(
            f"case #{case['id']} {slug}: origin capture {case['origin_capture_id']}, {n} claims"
        )
        return f"{n} claims extracted"

    job_id = request.app.state.runner.submit(TOOL, "new", job, {"slug": slug, "origin": origin_url})
    return redirect(f"/trace/{slug}", msg=f"Case creation queued as job {job_id}.")


@router.get("/{slug}")
def case_page(request: Request, slug: str, conn: sqlite3.Connection = Depends(get_conn)):
    t = _tracer(conn)
    case = t.case(slug)
    if case is None:
        raise HTTPException(404, "no such case")
    pickups = t.pickups(slug)
    ledger = t.ledger_rows(slug)
    by_pickup: dict[int, list] = {}
    for row in ledger:
        by_pickup.setdefault(row["pickup_id"], []).append(row)
    counts: dict[str, int] = {}
    for row in ledger:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    return render(
        request,
        "trace/case.html",
        active="trace",
        case=case,
        pickups=pickups,
        claims=t.claims(slug),
        by_pickup=by_pickup,
        kind_counts=counts,
        recurring=t.recurring_additions(slug)[:25],
        groups=t.duplicate_groups(slug),
        relevance={r["id"]: r for r in t.relevance(slug)},
        row_cap=ROWS_PER_PICKUP,
        timeline=t.timeline_rows(slug),
        providers=t.providers_status(),
    )


@router.post("/{slug}/search")
def search(
    request: Request,
    slug: str,
    terms: str = Form(...),
    langs: str = Form("en"),
    days: int = Form(7),
):
    term_list = [ln.strip() for ln in terms.splitlines() if ln.strip()]
    lang_list = [x.strip() for x in langs.split(",") if x.strip()] or ["en"]
    if not term_list:
        return redirect(f"/trace/{slug}", err="Give at least one search term, one per line.")

    def job(ctx: JobContext) -> str:
        s = _tracer(ctx.conn).search(slug, term_list, langs=lang_list, days=days)
        for e in s.errors:
            ctx.log("error: " + e)
        ctx.log(f"hits={s.hits} new={s.new_pickups} per_provider={s.per_provider}")
        return f"{s.hits} hits, {s.new_pickups} new pickups"

    params = {"slug": slug, "terms": term_list, "langs": lang_list, "days": days}
    job_id = request.app.state.runner.submit(TOOL, "search", job, params)
    return redirect(f"/trace/{slug}", msg=f"Search queued as job {job_id}.")


@router.post("/{slug}/capture")
def capture(request: Request, slug: str):
    def job(ctx: JobContext) -> str:
        s = _tracer(ctx.conn).capture(slug)
        for line in s.instructions:
            ctx.log(line)
        return f"{s.captured} captured, {s.refused} refused, {s.errors} errors, {s.skipped} skipped"

    job_id = request.app.state.runner.submit(TOOL, "capture", job, {"slug": slug})
    return redirect(f"/trace/{slug}", msg=f"Capture queued as job {job_id}.")


@router.post("/{slug}/import")
async def import_pickup(slug: str, url: str = Form(...), file: UploadFile = File(...)):
    body = await file.read()
    if not body:
        return redirect(f"/trace/{slug}", err="Empty file.")
    incoming = data_dir() / "incoming" / TOOL
    incoming.mkdir(parents=True, exist_ok=True)
    tmp = incoming / Path(file.filename or "saved.html").name
    tmp.write_bytes(body)
    conn = store.connect(data_dir() / "ttw.db")
    try:
        _tracer(conn).import_pickup(slug, url.strip(), tmp)
    finally:
        conn.close()
        tmp.unlink(missing_ok=True)
    return redirect(f"/trace/{slug}", msg=f"Imported copy of {url.strip()}.")


@router.post("/{slug}/ledger")
def ledger(request: Request, slug: str, min_shared: int = Form(2)):
    def job(ctx: JobContext) -> str:
        s = _tracer(ctx.conn).build_ledger(slug, min_shared_entities=min_shared)
        for text, n in s.recurring_additions[:15]:
            ctx.log(f"recurring addition x{n}: {text}")
        return (
            f"{s.pickups_compared} pickups compared: {s.additions} additions, "
            f"{s.omissions} omissions, {s.attribution_changes} attribution changes, "
            f"{s.quotes_not_in_origin} quotes not in origin, "
            f"{s.manual_comparison_required} need manual comparison"
        )

    job_id = request.app.state.runner.submit(TOOL, "ledger", job, {"slug": slug})
    return redirect(f"/trace/{slug}", msg=f"Ledger build queued as job {job_id}.")


@router.post("/{slug}/timeline")
def timeline(slug: str, conn=Depends(get_conn)):
    md, csv = _tracer(conn).write_timeline(slug)
    return redirect(f"/reports/{md.parent.name}/{md.name}", msg=f"Wrote {md.name} and {csv.name}.")


@router.post("/{slug}/report")
def report(slug: str, conn=Depends(get_conn)):
    path = _tracer(conn).write_report(slug)
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")
