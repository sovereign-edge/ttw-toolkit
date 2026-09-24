from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request

from ttw_app.deps import get_conn, render
from ttw_app.jobs import any_active, get_job, list_jobs

router = APIRouter()


@router.get("/jobs")
def jobs_page(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    return render(
        request, "jobs.html", active="jobs", jobs=list_jobs(conn, 100), active_any=any_active(conn)
    )


@router.get("/jobs/{job_id}")
def job_page(request: Request, job_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    job = get_job(conn, job_id)
    if job is None:
        raise HTTPException(404, "no such job")
    return render(request, "job.html", active="jobs", job=job)
