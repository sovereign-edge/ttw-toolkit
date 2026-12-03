"""Scheduled runner Python API. The CLI, the web app and the connector call this.

A run takes the steps that are due (or the ones named), holds the network steps back
behind the opsec gate, executes each in registry order through the tool's own API, and
records what happened. One run at a time per data directory: a second process that
starts while a run is in progress stops with RunnerBusy instead of doubling the request
rate to every host.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import sqlite3
import traceback
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ttw_core import paths, store
from ttw_core.fetch import Fetcher
from ttw_core.offline import offline as offline_switch
from ttw_core.timeutil import (
    format_interval,
    is_due,
    iso_z,
    parse_dt,
    parse_interval,
    utcnow,
)
from ttw_runner.steps import REGISTRY, Skip, Step, StepContext

MIGRATIONS = Path(__file__).parent / "migrations"
GATE_STEP = "opsec-gate"
GATE_POLICIES = ("fail", "warn", "off")
OK, FAILED, SKIPPED = "ok", "failed", "skipped"
HELD_BACK = "held back by the opsec gate"
OFFLINE_SKIP = "skipped: TTW_OFFLINE is set"
MAX_EVERY = 366 * 86400


def slack(every_seconds: int) -> int:
    """How much earlier than the full interval a step already counts as due. A scheduler
    fires a little late or early each time; without slack a step due "every hour" on a
    30 minute tick misses its tick by seconds and runs every 90 minutes."""
    return min(300, every_seconds // 20)


class RunnerBusy(RuntimeError):
    """Another run holds the lock for this data directory."""


@dataclass
class StepResult:
    step: str
    status: str
    result: str | None = None
    error: str | None = None
    started_at: str = ""
    finished_at: str = ""


@dataclass
class RunResult:
    run_id: int | None
    trigger: str
    started_at: str
    finished_at: str = ""
    opsec: str | None = None
    steps: list[StepResult] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for s in self.steps if s.status == status and s.step != GATE_STEP)

    @property
    def held_back(self) -> int:
        """Network steps the opsec gate kept from running."""
        return sum(
            1 for s in self.steps if s.status == SKIPPED and (s.result or "").startswith(HELD_BACK)
        )

    @property
    def offline_skipped(self) -> int:
        """Network steps not run because TTW_OFFLINE is set."""
        return sum(
            1
            for s in self.steps
            if s.status == SKIPPED and (s.result or "").startswith(OFFLINE_SKIP)
        )

    @property
    def needs_attention(self) -> bool:
        return (
            any(s.status == FAILED for s in self.steps)
            or self.held_back > 0
            or self.offline_skipped > 0
        )

    @property
    def nothing_due(self) -> bool:
        return self.run_id is None


def default_gate(ctx: StepContext) -> dict:
    """Run the opsec check through domain-intel and return its result dict."""
    from ttw_domain.core import DomainIntel

    kw = ctx.tool_kwargs()
    kw["env"] = ctx.env
    return DomainIntel(**kw).opsec_check()


class Runner:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
        fetcher: Fetcher | None = None,
        registry: tuple[Step, ...] | None = None,
        env: Mapping[str, str] | None = None,
        gate=default_gate,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._now = now
        self._fetcher = fetcher
        self.registry = registry if registry is not None else REGISTRY
        self.env = env if env is not None else os.environ
        self._gate = gate
        self._by_name = {s.name: s for s in self.registry}
        for step in self.registry:
            self.conn.execute(
                "INSERT OR IGNORE INTO runner_steps(name, every_seconds, enabled, args_json) "
                "VALUES (?,?,?,?)",
                (
                    step.name,
                    step.every,
                    int(step.enabled),
                    json.dumps(step.args) if step.args else None,
                ),
            )
        self.conn.commit()

    def now(self) -> datetime:
        return self._now or utcnow()

    def offline(self) -> bool:
        """TTW_OFFLINE is set and this runner's steps would use the real network. A
        runner given a fetcher with its own transport (the tests) is not affected."""
        if not offline_switch():
            return False
        return self._fetcher is None or getattr(self._fetcher, "guarded", True)

    # schedule ------------------------------------------------------------------------------

    def _row(self, name: str) -> sqlite3.Row:
        if name not in self._by_name:
            raise LookupError(
                f"unknown step {name!r}; one of {', '.join(s.name for s in self.registry)}"
            )
        return self.conn.execute("SELECT * FROM runner_steps WHERE name = ?", (name,)).fetchone()

    def _args(self, row: sqlite3.Row) -> dict:
        step = self._by_name[row["name"]]
        try:
            stored = json.loads(row["args_json"]) if row["args_json"] else {}
        except json.JSONDecodeError:
            stored = {}
        return {**step.args, **stored}

    def steps(self) -> list[dict]:
        """Every step in run order with its schedule, last outcome and whether it is due."""
        now = self.now()
        out = []
        for step in self.registry:
            row = self._row(step.name)
            every = row["every_seconds"]
            anchor = row["anchor_at"] or row["last_started_at"]
            due = bool(row["enabled"]) and is_due(anchor, max(1, every - slack(every)), now)
            last = parse_dt(anchor)
            out.append(
                {
                    **dict(row),
                    "tool": step.tool,
                    "description": step.description,
                    "network": step.network,
                    "every": format_interval(row["every_seconds"]),
                    "args": self._args(row),
                    "due": due,
                    "next_due": iso_z(last + timedelta(seconds=row["every_seconds"]))
                    if last is not None
                    else None,
                }
            )
        return out

    def set(
        self,
        name: str,
        every_seconds: int | None = None,
        enabled: bool | None = None,
        args: dict | None = None,
    ) -> dict:
        row = self._row(name)
        if every_seconds is not None:
            if every_seconds < 60:
                raise ValueError("the interval must be at least 60 seconds")
            if every_seconds > MAX_EVERY:
                raise ValueError("the interval must be at most 366 days")
        if args is not None:
            args = self._checked_args(name, args)
        if every_seconds is not None:
            self.conn.execute(
                "UPDATE runner_steps SET every_seconds = ? WHERE name = ?", (every_seconds, name)
            )
        if enabled is not None:
            self.conn.execute(
                "UPDATE runner_steps SET enabled = ? WHERE name = ?", (int(enabled), name)
            )
        if args is not None:
            merged = {**self._args(row), **args}
            merged = {k: v for k, v in merged.items() if v not in (None, "")}
            self.conn.execute(
                "UPDATE runner_steps SET args_json = ? WHERE name = ?",
                (json.dumps(merged, ensure_ascii=False), name),
            )
        self.conn.commit()
        return next(s for s in self.steps() if s["name"] == name)

    def _checked_args(self, name: str, args: dict) -> dict:
        """Reject an argument the step does not take or a value it could not use: stored
        as given it would make the step fail on every interval from then on."""
        known = self._by_name[name].args
        out = {}
        for key, value in args.items():
            if key not in known:
                takes = ", ".join(known) or "no arguments"
                raise ValueError(f"step {name} does not take {key!r} (it takes {takes})")
            text = "" if value is None else str(value).strip()
            if text == "":
                out[key] = ""
            elif key == "since":
                if not (text.lower() == "last" and str(known[key]).lower() == "last"):
                    parse_interval(text)
                out[key] = text.lower()
            elif key == "days":
                if not text.isdigit() or not 1 <= int(text) <= 365:
                    raise ValueError("days must be a whole number from 1 to 365")
                out[key] = int(text)
            elif key == "ct":
                if text.lower() not in ("0", "1", "true", "false", "yes", "no"):
                    raise ValueError("ct must be 1 or 0")
                out[key] = text.lower()
            else:
                out[key] = text
        return out

    def gate(self) -> str:
        row = self.conn.execute(
            "SELECT value FROM runner_settings WHERE key = 'gate'"
        ).fetchone()
        return row["value"] if row is not None and row["value"] in GATE_POLICIES else "fail"

    def set_gate(self, policy: str) -> str:
        if policy not in GATE_POLICIES:
            raise ValueError(f"gate policy must be one of {', '.join(GATE_POLICIES)}")
        self.conn.execute(
            "INSERT INTO runner_settings(key, value) VALUES ('gate', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (policy,),
        )
        self.conn.commit()
        return policy

    def due(self) -> list[str]:
        return [s["name"] for s in self.steps() if s["due"]]

    # running -------------------------------------------------------------------------------

    def _context(self, row: sqlite3.Row | None) -> StepContext:
        return StepContext(
            conn=self.conn,
            data_dir=self.data_dir,
            args=self._args(row) if row is not None else {},
            env=self.env,
            fetcher=self._fetcher,
            clock=self._now,
        )

    def _lock(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        handle = open(self.data_dir / "runner.lock", "a+")  # noqa: SIM115 - held for the run
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise RunnerBusy("another run is in progress for this data directory") from exc
            raise  # a filesystem that cannot lock is a fault to see, not a busy runner
        # only the holder writes: a contender must not wipe the holder's line
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()} {iso_z(self.now())}\n")
        handle.flush()
        return handle

    def run(
        self,
        names: list[str] | None = None,
        force: bool = False,
        trigger: str = "manual",
    ) -> RunResult:
        """Run the named steps, or with no names the ones that are due (all enabled
        steps with force). Returns what each did. Raises RunnerBusy when another run
        holds the lock, LookupError for an unknown step name.

        The opsec gate runs once before the first network step unless the policy is
        off. With policy fail (the default) a failing check holds every network step
        back; with policy warn a warning does too. Held-back steps stay due, so the
        next run tries again. A step that fails or is skipped for its own reasons is
        marked as run and waits for its next interval.
        """
        for name in names or []:
            self._row(name)
        started = iso_z(self.now())
        result = RunResult(run_id=None, trigger=trigger, started_at=started)
        if not names and not force and not self.due():
            result.finished_at = started
            return result  # nothing to do needs no lock
        # What to run is decided under the lock: before it, another run may still be
        # finishing the very steps that look due.
        lock = self._lock()
        try:
            if names:
                selected = [s for s in self.registry if s.name in names]
            elif force:
                selected = [s for s in self.registry if self._row(s.name)["enabled"]]
            else:
                due = set(self.due())
                selected = [s for s in self.registry if s.name in due]
            if not selected:
                result.finished_at = started
                return result
            cur = self.conn.execute(
                "INSERT INTO runner_runs(trigger, started_at) VALUES (?, ?)", (trigger, started)
            )
            self.conn.commit()
            result.run_id = int(cur.lastrowid)
            blocked_reason = None
            policy = self.gate()
            if self.offline():
                # nothing would reach the network anyway: no check, no steps that need it
                blocked_reason = f"{OFFLINE_SKIP}; network steps stay due"
            elif policy != "off" and any(s.network for s in selected):
                gate_result = self._run_gate()
                result.steps.append(gate_result)
                self._record(result.run_id, gate_result)
                result.opsec = gate_result.result.split(":", 1)[0] if gate_result.result else "fail"
                if result.opsec == "fail" or (policy == "warn" and result.opsec == "warn"):
                    blocked_reason = f"{HELD_BACK} ({result.opsec})"
            for step in selected:
                if step.network and blocked_reason:
                    now = iso_z(self.now())
                    sr = StepResult(step.name, SKIPPED, blocked_reason, None, now, now)
                    result.steps.append(sr)
                    self._record(result.run_id, sr)
                    continue
                sr = self._run_step(step)
                result.steps.append(sr)
                self._record(result.run_id, sr)
                self.conn.execute(
                    "UPDATE runner_steps SET last_started_at = ?, last_finished_at = ?, "
                    "last_status = ?, last_result = ?, anchor_at = ? WHERE name = ?",
                    (
                        sr.started_at,
                        sr.finished_at,
                        sr.status,
                        sr.result or sr.error,
                        started,
                        step.name,
                    ),
                )
                self.conn.commit()
            result.finished_at = iso_z(self.now())
            self.conn.execute(
                "UPDATE runner_runs SET finished_at = ?, opsec = ?, ok = ?, failed = ?, "
                "skipped = ? WHERE id = ?",
                (
                    result.finished_at,
                    result.opsec,
                    result.count(OK),
                    result.count(FAILED),
                    result.count(SKIPPED),
                    result.run_id,
                ),
            )
            self.conn.commit()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        return result

    def _run_gate(self) -> StepResult:
        started = iso_z(self.now())
        try:
            check = self._gate(self._context(None))
            verdict = str(check.get("verdict") or "fail")
            egress = (check.get("egress") or {}).get("ip") or "unknown"
            bad = [c for c in check.get("checks") or [] if c.get("state") != "pass"]
            detail = "; ".join(f"{c['name']}: {c['detail']}" for c in bad[:3])
            text = f"{verdict}: egress {egress}" + (f"; {detail}" if detail else "")
            status = OK if verdict != "fail" else FAILED
            return StepResult(GATE_STEP, status, text, None, started, iso_z(self.now()))
        except Exception as exc:  # noqa: BLE001 - a broken check must hold the network back
            self.conn.rollback()
            return StepResult(
                GATE_STEP,
                FAILED,
                f"fail: the check itself failed ({type(exc).__name__}: {exc})",
                traceback.format_exc(limit=3),
                started,
                iso_z(self.now()),
            )

    def _run_step(self, step: Step) -> StepResult:
        started = iso_z(self.now())
        ctx = self._context(self._row(step.name))
        try:
            text = step.fn(ctx)
            return StepResult(step.name, OK, text, None, started, iso_z(self.now()))
        except Skip as exc:
            return StepResult(step.name, SKIPPED, str(exc), None, started, iso_z(self.now()))
        except ImportError as exc:
            return StepResult(
                step.name, SKIPPED, f"{step.tool} is not installed ({exc})", None, started,
                iso_z(self.now()),
            )
        except Exception as exc:  # noqa: BLE001 - one step failing must not stop the run
            self.conn.rollback()
            return StepResult(
                step.name,
                FAILED,
                None,
                f"{type(exc).__name__}: {exc}",
                started,
                iso_z(self.now()),
            )

    def _record(self, run_id: int, sr: StepResult) -> None:
        self.conn.execute(
            "INSERT INTO runner_step_runs(run_id, step, started_at, finished_at, status, "
            "result, error) VALUES (?,?,?,?,?,?,?)",
            (run_id, sr.step, sr.started_at, sr.finished_at, sr.status, sr.result, sr.error),
        )
        self.conn.commit()

    # history -------------------------------------------------------------------------------

    def runs(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM runner_runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()

    def step_runs(self, run_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM runner_step_runs WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()


def render_run(result: RunResult) -> str:
    """Plain text summary of one run for the CLI, the log file and the connector."""
    if result.nothing_due:
        return f"{result.started_at} nothing due"
    lines = [
        f"run {result.run_id} ({result.trigger}) {result.started_at} to {result.finished_at}: "
        f"{result.count(OK)} ok, {result.count(FAILED)} failed, {result.count(SKIPPED)} skipped"
        + (f"; opsec {result.opsec}" if result.opsec else "")
    ]
    for s in result.steps:
        lines.append(f"  [{s.status}] {s.step}: {s.result or s.error or ''}")
    return "\n".join(lines)
