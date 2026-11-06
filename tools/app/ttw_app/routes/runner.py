"""Schedule page: the periodic steps, the opsec gate, runs as jobs, history, launchd."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from ttw_runner import launchd
from ttw_runner.core import GATE_POLICIES, Runner, RunnerBusy, render_run

from ttw_app.deps import data_dir, get_conn, redirect, render
from ttw_app.jobs import JobContext
from ttw_core import paths
from ttw_core.timeutil import parse_interval

router = APIRouter(prefix="/runner")
TOOL = "runner"
PLIST_EVERY = 1800


def _runner(conn: sqlite3.Connection) -> Runner:
    return Runner(conn=conn, data_dir=data_dir())


@router.get("")
def index(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    r = _runner(conn)
    history = [{"run": dict(row), "steps": r.step_runs(row["id"])} for row in r.runs(10)]
    root = paths.repo_root() or data_dir().parent
    return render(
        request,
        "runner/index.html",
        active="runner",
        steps=r.steps(),
        gate=r.gate(),
        policies=GATE_POLICIES,
        history=history,
        plist=launchd.plist(PLIST_EVERY, root, data_dir()),
        instructions=launchd.instructions(None, PLIST_EVERY, root, data_dir=data_dir()),
    )


@router.post("/steps/{name}")
def set_step(
    name: str,
    every: str = Form(...),
    enabled: str = Form("0"),
    since: str = Form(""),
    conn=Depends(get_conn),
):
    try:
        _runner(conn).set(
            name,
            every_seconds=parse_interval(every),
            enabled=enabled == "1",
            args={"since": since.strip()} if since.strip() else None,
        )
    except (LookupError, ValueError) as exc:
        return redirect("/runner", err=str(exc))
    return redirect("/runner", msg=f"Updated {name}.")


@router.post("/gate")
def set_gate(policy: str = Form(...), conn=Depends(get_conn)):
    try:
        _runner(conn).set_gate(policy)
    except ValueError as exc:
        return redirect("/runner", err=str(exc))
    return redirect("/runner", msg=f"Opsec gate set to {policy}.")


@router.post("/run")
def run(request: Request, mode: str = Form("due"), steps: str = Form("")):
    names = [x.strip() for x in steps.replace("\n", ",").split(",") if x.strip()]
    if mode == "named" and not names:
        return redirect("/runner", err="Name at least one step.")

    def job(ctx: JobContext) -> str:
        runner = _runner(ctx.conn)
        try:
            result = runner.run(
                names if mode == "named" else None, force=mode == "all", trigger="manual"
            )
        except RunnerBusy as exc:
            ctx.log(str(exc))
            return "busy: another run is in progress"
        ctx.log(render_run(result))
        if result.nothing_due:
            return "nothing due"
        return (
            f"run {result.run_id}: {result.count('ok')} ok, {result.count('failed')} failed, "
            f"{result.count('skipped')} skipped"
        )

    job_id = request.app.state.runner.submit(TOOL, f"run-{mode}", job, {"steps": names})
    return redirect("/runner", msg=f"Run queued as job {job_id}.")
