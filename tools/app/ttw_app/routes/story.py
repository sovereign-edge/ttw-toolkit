"""Story pages: list and create, links by kind, auto-link job, timeline and report."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from ttw_story.stories import LINK_KINDS, Stories

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext

router = APIRouter(prefix="/stories")
TOOL = "story"


def _stories(conn: sqlite3.Connection) -> Stories:
    return Stories(conn=conn, data_dir=data_dir())


@router.get("")
def index(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    return render(request, "story/index.html", active="stories", stories=_stories(conn).list())


@router.post("/new")
def new_story(
    slug: str = Form(...),
    title: str = Form(...),
    notes: str = Form(""),
    conn: sqlite3.Connection = Depends(get_conn),
):
    try:
        row = _stories(conn).new(slug.strip(), title.strip(), notes)
    except ValueError as exc:
        return redirect("/stories", err=str(exc))
    return redirect(f"/stories/{row['slug']}", msg=f"Story {row['slug']} created.")


@router.get("/{slug}")
def story_page(request: Request, slug: str, conn: sqlite3.Connection = Depends(get_conn)):
    st = _stories(conn)
    story = st.get(slug)
    if story is None:
        raise HTTPException(404, "no such story")
    links = st.links(slug)
    by_kind: dict[str, list[dict]] = {}
    for link in links:
        by_kind.setdefault(link["kind"], []).append(link)
    return render(
        request,
        "story/detail.html",
        active="stories",
        story=story,
        links=links,
        by_kind=by_kind,
        kinds=LINK_KINDS,
        timeline=st.timeline_rows(slug),
        indexed=sum(st.search.counts().values()),
    )


@router.post("/{slug}/link")
def add_link(
    slug: str,
    kind: str = Form(...),
    ref: str = Form(...),
    note: str = Form(""),
    conn: sqlite3.Connection = Depends(get_conn),
):
    try:
        link, created = _stories(conn).link(slug, kind, ref.strip(), note=note)
    except (LookupError, ValueError) as exc:
        return redirect(f"/stories/{slug}", err=str(exc))
    verb = "Linked" if created else "Already linked"
    return redirect(f"/stories/{slug}", msg=f"{verb} {kind} {ref.strip()}: {link['title']}")


@router.post("/{slug}/unlink")
def remove_link(
    slug: str,
    kind: str = Form(...),
    ref: str = Form(...),
    conn: sqlite3.Connection = Depends(get_conn),
):
    try:
        removed = _stories(conn).unlink(slug, kind, ref)
    except LookupError as exc:
        return redirect("/stories", err=str(exc))
    msg = f"Unlinked {kind} {ref}." if removed else f"{kind} {ref} was not linked."
    return redirect(f"/stories/{slug}", msg=msg)


@router.post("/{slug}/auto")
def auto_link(request: Request, slug: str, urls: str = Form(""), terms: str = Form("")):
    url_list = [x.strip() for x in urls.splitlines() if x.strip()]
    term_list = [x.strip() for x in terms.splitlines() if x.strip()]
    if not url_list and not term_list:
        return redirect(f"/stories/{slug}", err="Give at least one URL or term, one per line.")

    def job(ctx: JobContext) -> str:
        st = Stories(conn=ctx.conn, data_dir=ctx.data_dir)
        if not st.search.counts():
            ctx.log("search index is empty; indexing first")
            st.search.index()
        s = st.auto_link(slug, urls=url_list, terms=term_list)
        for note in s.notes:
            ctx.log("note: " + note)
        for link in s.linked:
            matched = "; ".join(link["matched"])
            ctx.log(f"linked {link['kind']} {link['ref']}: {link['title']} [{matched}]")
        return (
            f"{len(s.linked)} linked, {s.already} already linked, {s.skipped} skipped as redundant"
        )

    params = {"slug": slug, "urls": url_list, "terms": term_list}
    job_id = request.app.state.runner.submit(TOOL, "auto-link", job, params)
    return redirect(f"/stories/{slug}", msg=f"Auto-link queued as job {job_id}.")


@router.post("/{slug}/timeline")
def timeline(slug: str, conn: sqlite3.Connection = Depends(get_conn)):
    try:
        md, csv_path = _stories(conn).write_timeline(slug)
    except LookupError as exc:
        return redirect("/stories", err=str(exc))
    return redirect(
        f"/reports/{md.parent.name}/{md.name}", msg=f"Wrote {md.name} and {csv_path.name}."
    )


@router.post("/{slug}/report")
def report(slug: str, conn: sqlite3.Connection = Depends(get_conn)):
    try:
        path = _stories(conn).write_report(slug)
    except LookupError as exc:
        return redirect("/stories", err=str(exc))
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")
