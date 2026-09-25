"""Citation tracer pages: cases, origins, discover, capture and analyse jobs, graph, report."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from ttw_cite.core import DEFAULT_PROVIDERS, PROVIDER_NAMES, CitationTracer, OriginRefused

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core import store

router = APIRouter(prefix="/cite")
TOOL = "citation-tracer"


def _tracer(conn: sqlite3.Connection) -> CitationTracer:
    return CitationTracer(conn=conn, data_dir=data_dir())


async def _save_upload(file: UploadFile | None) -> Path | None:
    if file is None or not file.filename:
        return None
    body = await file.read()
    if not body:
        return None
    incoming = data_dir() / "incoming" / TOOL
    incoming.mkdir(parents=True, exist_ok=True)
    path = incoming / Path(file.filename).name
    path.write_bytes(body)
    return path


@router.get("")
def index(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    t = _tracer(conn)
    return render(
        request, "cite/index.html", active="cite", cases=t.cases(), providers=t.providers_status()
    )


@router.post("/new")
async def new_case(
    request: Request,
    slug: str = Form(""),
    title: str = Form(""),
    origins: str = Form(""),
    file: UploadFile | None = File(None),
):
    slug, title = slug.strip(), title.strip()
    origin_list = [x.strip() for x in origins.splitlines() if x.strip()]
    if not slug or not title or not origin_list:
        return redirect("/cite", err="A slug, a title and at least one origin URL are needed.")
    if not all(u.startswith(("http://", "https://")) for u in origin_list):
        return redirect("/cite", err="Every origin must be an http(s) URL.")
    import_path = await _save_upload(file)

    def job(ctx: JobContext) -> str:
        t = _tracer(ctx.conn)
        try:
            t.new_case(slug, title, origin_list, import_file=import_path)
        except OriginRefused as exc:
            ctx.log(exc.instruction)
            return f"origin refused: {exc.url}"
        finally:
            if import_path is not None:
                import_path.unlink(missing_ok=True)
        for o in t.origins(slug):
            ctx.log(
                f"origin #{o['id']} {o['outlet']}: capture {o['capture_id']}, {o['headline']!r}"
            )
        return f"{len(t.origins(slug))} origins captured"

    job_id = request.app.state.runner.submit(
        TOOL, "new", job, {"slug": slug, "origins": origin_list}
    )
    return redirect(f"/cite/{slug}", msg=f"Case creation queued as job {job_id}.")


@router.get("/{slug}")
def case_page(request: Request, slug: str, conn: sqlite3.Connection = Depends(get_conn)):
    t = _tracer(conn)
    case = t.case(slug)
    if case is None:
        raise HTTPException(404, "no such case")
    cands = t.candidates(slug)
    edges = t.edges(slug)
    by_cand: dict[int, list] = {}
    for e in edges:
        by_cand.setdefault(e["candidate_id"], []).append(e)
    groups = {g.representative_id: g for g in t.duplicate_groups(slug)}
    return render(
        request,
        "cite/case.html",
        active="cite",
        case=case,
        origins=t.origins(slug),
        candidates=cands,
        by_cand=by_cand,
        generations=t.generations(slug),
        groups=groups,
        excluded=[k for k in cands if k["status"] == "excluded"],
        refused=[k for k in cands if k["status"] in ("refused", "error")],
        searches=t.searches(slug)[-30:],
        providers=t.providers_status(),
        provider_names=PROVIDER_NAMES,
        default_providers=DEFAULT_PROVIDERS,
    )


@router.post("/{slug}/origin")
async def add_origin(
    slug: str,
    url: str = Form(...),
    aliases: str = Form(""),
    file: UploadFile | None = File(None),
):
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        return redirect(f"/cite/{slug}", err="The origin must be an http(s) URL.")
    alias_list = [a.strip() for a in aliases.split(",") if a.strip()]
    import_path = await _save_upload(file)
    conn = store.connect(data_dir() / "ttw.db")
    try:
        o = _tracer(conn).add_origin(slug, url, outlet_aliases=alias_list, import_file=import_path)
    except OriginRefused as exc:
        return redirect(f"/cite/{slug}", err=exc.instruction.replace("\n", " "))
    except (LookupError, ValueError) as exc:
        return redirect(f"/cite/{slug}", err=str(exc))
    finally:
        conn.close()
        if import_path is not None:
            import_path.unlink(missing_ok=True)
    return redirect(f"/cite/{slug}", msg=f"Origin #{o['id']} {o['outlet']} added.")


@router.post("/{slug}/add")
def add_candidate(slug: str, url: str = Form(...), note: str = Form("")):
    conn = store.connect(data_dir() / "ttw.db")
    try:
        k = _tracer(conn).add_candidate(slug, url.strip(), note=note.strip() or None)
    except (LookupError, ValueError) as exc:
        return redirect(f"/cite/{slug}", err=str(exc))
    finally:
        conn.close()
    return redirect(f"/cite/{slug}", msg=f"Candidate #{k['id']} {k['outlet']} added.")


@router.post("/{slug}/import")
async def import_candidate(slug: str, url: str = Form(...), file: UploadFile = File(...)):
    path = await _save_upload(file)
    if path is None:
        return redirect(f"/cite/{slug}", err="Empty file.")
    conn = store.connect(data_dir() / "ttw.db")
    try:
        _tracer(conn).import_candidate(slug, url.strip(), path)
    except (LookupError, ValueError) as exc:
        return redirect(f"/cite/{slug}", err=str(exc))
    finally:
        conn.close()
        path.unlink(missing_ok=True)
    return redirect(f"/cite/{slug}", msg=f"Imported copy of {url.strip()}.")


@router.post("/{slug}/discover")
def discover(
    request: Request,
    slug: str,
    days: int = Form(14),
    langs: str = Form("en"),
    providers: list[str] = Form([]),
    outlinks_depth: int = Form(1),
):
    lang_list = [x.strip() for x in langs.split(",") if x.strip()] or ["en"]
    wanted = [p for p in providers if p in PROVIDER_NAMES]
    if not wanted and outlinks_depth <= 0:
        return redirect(f"/cite/{slug}", err="Pick at least one provider or an outlinks depth.")

    def job(ctx: JobContext) -> str:
        s = _tracer(ctx.conn).discover(
            slug, days=days, langs=lang_list, providers=wanted, outlinks_depth=outlinks_depth
        )
        for e in s.errors:
            ctx.log("error: " + e)
        ctx.log(f"per provider: {s.per_provider}")
        return f"{s.candidates_found} found, {s.new} new, {s.searches} searches"

    params = {"slug": slug, "days": days, "langs": lang_list, "providers": wanted}
    job_id = request.app.state.runner.submit(TOOL, "discover", job, params)
    return redirect(f"/cite/{slug}", msg=f"Discovery queued as job {job_id}.")


@router.post("/{slug}/capture")
def capture(request: Request, slug: str):
    def job(ctx: JobContext) -> str:
        s = _tracer(ctx.conn).capture(slug)
        for line in s.instructions:
            ctx.log(line)
        return f"{s.captured} captured, {s.refused} refused, {s.errors} errors, {s.skipped} skipped"

    job_id = request.app.state.runner.submit(TOOL, "capture", job, {"slug": slug})
    return redirect(f"/cite/{slug}", msg=f"Capture queued as job {job_id}.")


@router.post("/{slug}/analyse")
def analyse(request: Request, slug: str, min_relevance: int = Form(3)):
    def job(ctx: JobContext) -> str:
        s = _tracer(ctx.conn).analyse(slug, min_relevance=min_relevance)
        if s.story_slug:
            ctx.log(f"story {s.story_slug}: {s.story_links} new auto links")
        return (
            f"{s.analysed} analysed: {s.linked} link, {s.headline} headline, "
            f"{s.attributed} attribution, {s.retold} retell; {s.excluded} excluded, "
            f"{s.orphans} orphans, {s.duplicate_groups} duplicate groups, "
            f"max generation {s.max_generation}"
        )

    job_id = request.app.state.runner.submit(TOOL, "analyse", job, {"slug": slug})
    return redirect(f"/cite/{slug}", msg=f"Analysis queued as job {job_id}.")


@router.post("/{slug}/graph")
def graph(slug: str, conn: sqlite3.Connection = Depends(get_conn)):
    try:
        md, csv_path = _tracer(conn).write_graph(slug)
    except LookupError as exc:
        return redirect("/cite", err=str(exc))
    return redirect(
        f"/reports/{md.parent.name}/{md.name}", msg=f"Wrote {md.name} and {csv_path.name}."
    )


@router.post("/{slug}/report")
def report(slug: str, conn: sqlite3.Connection = Depends(get_conn)):
    try:
        path = _tracer(conn).write_report(slug)
    except LookupError as exc:
        return redirect("/cite", err=str(exc))
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")
