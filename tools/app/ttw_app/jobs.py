"""A single background worker for long tool commands (fetches, pulls, runs).

Jobs run one at a time so the shared SQLite database and the per-host rate
limiters behave exactly as they do from the CLI. Each job gets its own database
connection and a log() callback; the log is visible on the Jobs page while the
job runs. Queued jobs do not survive a restart: on startup anything still marked
queued or running is marked abandoned, so nothing looks like it is running when
it is not.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ttw_core import store
from ttw_core.timeutil import now_iso

MIGRATIONS = Path(__file__).parent / "migrations"


@dataclass
class JobContext:
    job_id: int
    conn: sqlite3.Connection
    data_dir: Path
    _lines: list[str] = field(default_factory=list)

    def log(self, line: str) -> None:
        self._lines.append(line.rstrip("\n"))
        self.conn.execute(
            "UPDATE app_jobs SET log = ? WHERE id = ?", ("\n".join(self._lines), self.job_id)
        )
        self.conn.commit()


JobFn = Callable[[JobContext], str | None]


class JobRunner:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.db_path = data_dir / "ttw.db"
        self._queue: queue.Queue[tuple[int, JobFn]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        conn = self.connect()
        conn.execute(
            "UPDATE app_jobs SET status = 'abandoned', finished_at = ? "
            "WHERE status IN ('queued', 'running')",
            (now_iso(),),
        )
        conn.commit()
        conn.close()

    def connect(self) -> sqlite3.Connection:
        conn = store.connect(self.db_path)
        store.migrate(conn, [MIGRATIONS])
        return conn

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._worker, name="ttw-jobs", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def submit(self, tool: str, name: str, fn: JobFn, params: dict | None = None) -> int:
        conn = self.connect()
        cur = conn.execute(
            "INSERT INTO app_jobs(tool, name, params_json, status, created_at) VALUES (?,?,?,?,?)",
            (tool, name, json.dumps(params or {}, ensure_ascii=False), "queued", now_iso()),
        )
        conn.commit()
        job_id = int(cur.lastrowid)
        conn.close()
        self._queue.put((job_id, fn))
        self.start()
        return job_id

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                job_id, fn = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            conn = self.connect()
            conn.execute(
                "UPDATE app_jobs SET status = 'running', started_at = ? WHERE id = ?",
                (now_iso(), job_id),
            )
            conn.commit()
            ctx = JobContext(job_id=job_id, conn=conn, data_dir=self.data_dir)
            try:
                result = fn(ctx)
                conn.execute(
                    "UPDATE app_jobs SET status = 'done', finished_at = ?, result = ? WHERE id = ?",
                    (now_iso(), result, job_id),
                )
            except Exception as exc:  # noqa: BLE001 - a job failure must not kill the worker
                conn.rollback()  # whatever the job left open is undone, not committed by the log
                ctx.log(traceback.format_exc())
                conn.execute(
                    "UPDATE app_jobs SET status = 'failed', finished_at = ?, error = ? "
                    "WHERE id = ?",
                    (now_iso(), f"{type(exc).__name__}: {exc}", job_id),
                )
            conn.commit()
            conn.close()
            self._queue.task_done()


def list_jobs(
    conn: sqlite3.Connection, limit: int = 50, tool: str | None = None
) -> list[sqlite3.Row]:
    if tool:
        return conn.execute(
            "SELECT * FROM app_jobs WHERE tool = ? ORDER BY id DESC LIMIT ?", (tool, limit)
        ).fetchall()
    return conn.execute("SELECT * FROM app_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM app_jobs WHERE id = ?", (job_id,)).fetchone()


def any_active(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) FROM app_jobs WHERE status IN ('queued', 'running')"
    ).fetchone()
    return bool(row[0])
