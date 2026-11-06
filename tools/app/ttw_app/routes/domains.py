"""Domain intel pages: domains under watch, lookups as jobs, profiles, shared
infrastructure, the opsec check and checklist."""

from __future__ import annotations

import json
import sqlite3
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from ttw_domain import opsec
from ttw_domain import sources as S
from ttw_domain.core import DomainIntel, profile_markdown

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext

router = APIRouter(prefix="/domains")
TOOL = "domain-intel"


def _intel(conn: sqlite3.Connection) -> DomainIntel:
    return DomainIntel(conn=conn, data_dir=data_dir())


def _split(text: str) -> list[str]:
    return [x.strip() for x in text.replace("\n", ",").split(",") if x.strip()]


@router.get("")
def index(request: Request, label: str = "", conn: sqlite3.Connection = Depends(get_conn)):
    intel = _intel(conn)
    rows = []
    for r in intel.domains(label or None):
        rdap = json.loads(r["rdap_json"]) if r["rdap_json"] else {}
        a = json.loads(r["a_json"]) if r["a_json"] else {}
        rows.append(
            {
                **dict(r),
                "registrar": rdap.get("registrar"),
                "addresses": ", ".join(a.get("records") or []),
            }
        )
    opsec_runs = intel.opsec_runs(5)
    last_opsec = json.loads(opsec_runs[0]["result_json"]) if opsec_runs else None
    return render(
        request,
        "domains/index.html",
        active="domains",
        label=label,
        labels=intel.labels(),
        domains=rows,
        shared=intel.shared(label or None) if len(rows) >= 2 else [],
        changes=intel.changes(label=label or None, limit=40),
        last_opsec=last_opsec,
        opsec_runs=opsec_runs,
    )


@router.get("/opsec/checklist")
def checklist(request: Request):
    return render(
        request, "domains/checklist.html", active="domains", checklist=opsec.checklist()
    )


@router.post("/opsec/check")
def opsec_check(request: Request):
    def job(ctx: JobContext) -> str:
        result = _intel(ctx.conn).opsec_check()
        for c in result["checks"]:
            ctx.log(f"[{c['state'].upper()}] {c['name']}: {c['detail']}")
        return f"{result['verdict'].upper()}: egress {result['egress'].get('ip') or 'unknown'}"

    job_id = request.app.state.runner.submit(TOOL, "opsec-check", job, {})
    return redirect("/domains", msg=f"Opsec check queued as job {job_id}.")


@router.post("/add")
def add(domains: str = Form(...), label: str = Form(""), conn=Depends(get_conn)):
    s = _intel(conn).add_many(_split(domains), label.strip() or None)
    if not s.added and not s.already:
        return redirect(
            "/domains", err="No domain found in the input: " + ", ".join(s.skipped)[:200]
        )
    msg = f"Added {len(s.added)}"
    if s.already:
        msg += f", {len(s.already)} already under watch"
    if s.skipped:
        msg += f", skipped {len(s.skipped)}"
    return redirect("/domains", msg=msg + ".")


@router.post("/add-case")
def add_case(kind: str = Form(...), slug: str = Form(...), conn=Depends(get_conn)):
    intel = _intel(conn)
    fn = {"trace": intel.add_from_trace, "cite": intel.add_from_cite, "story": intel.add_from_story}
    if kind not in fn:
        return redirect("/domains", err="Kind must be trace, cite or story.")
    try:
        s = fn[kind](slug.strip())
    except LookupError as exc:
        return redirect("/domains", err=str(exc))
    return redirect(
        f"/domains?label={quote(f'{kind}:{slug.strip()}')}",
        msg=f"{kind}:{slug.strip()}: added {len(s.added)}, already {len(s.already)}, "
        f"skipped {len(s.skipped)}.",
    )


@router.post("/run")
def run(request: Request, label: str = Form(""), domains: str = Form(""), ct: str = Form("1")):
    names = _split(domains)
    use_ct = ct == "1"

    def job(ctx: JobContext) -> str:
        s = _intel(ctx.conn).run(names or None, label=label.strip() or None, ct=use_ct)
        for e in s.errors:
            ctx.log("error: " + e)
        ctx.log(f"domains={s.domains} lookups={s.lookups} changes={s.changes}")
        return (
            f"{s.domains} domains, {s.lookups} lookups, {s.changes} changes, "
            f"{len(s.errors)} errors"
        )

    job_id = request.app.state.runner.submit(
        TOOL, "run", job, {"label": label, "domains": domains, "ct": use_ct}
    )
    return redirect(
        f"/domains?label={quote(label.strip())}", msg=f"Lookups queued as job {job_id}."
    )


@router.post("/report")
def report(label: str = Form(""), domains: str = Form(""), conn=Depends(get_conn)):
    path = _intel(conn).write_report(label.strip() or None, _split(domains) or None)
    return redirect(f"/reports/{path.parent.name}/{path.name}", msg=f"Wrote {path.name}.")


@router.get("/{domain}")
def detail(request: Request, domain: str, conn: sqlite3.Connection = Depends(get_conn)):
    intel = _intel(conn)
    try:
        p = intel.profile(domain)
    except (LookupError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from exc
    runs = conn.execute(
        "SELECT * FROM domain_runs WHERE domain = ? ORDER BY ran_at DESC, id DESC LIMIT 60",
        (p["domain"],),
    ).fetchall()
    return render(
        request,
        "domains/detail.html",
        active="domains",
        profile=p,
        profile_md="\n".join(profile_markdown(p)),
        runs=runs,
        rdap_url=S.rdap_domain_url(p["domain"]),
    )


@router.post("/{domain}/remove")
def remove(domain: str, conn=Depends(get_conn)):
    try:
        ok = _intel(conn).remove(domain)
    except ValueError as exc:
        return redirect("/domains", err=str(exc))
    return redirect("/domains", msg="Removed from the watchlist." if ok else "Not under watch.")
