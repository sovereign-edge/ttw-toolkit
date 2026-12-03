"""Offline fixtures: a runner over a temporary data directory with a fake step registry."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from ttw_runner.core import Runner
from ttw_runner.steps import DAY, HOUR, Skip, Step

from ttw_core import store
from ttw_core.testing import make_fetcher

NOW = datetime(2026, 11, 5, 9, 0, 0, tzinfo=UTC)


def fake_registry(calls: list) -> tuple[Step, ...]:
    def ok(name: str):
        def fn(ctx):
            calls.append((name, dict(ctx.args)))
            return f"{name} done"

        return fn

    def boom(ctx):
        calls.append(("net-b", dict(ctx.args)))
        raise RuntimeError("boom")

    def skip(ctx):
        calls.append(("local-skip", dict(ctx.args)))
        raise Skip("nothing to do")

    return (
        Step("net-a", "tool-a", "A network step.", HOUR, True, ok("net-a"), args={"since": "24h"}),
        Step("net-b", "tool-b", "A network step that fails.", 6 * HOUR, True, boom),
        Step("local-c", "tool-c", "A local step.", HOUR, False, ok("local-c")),
        Step("local-skip", "tool-d", "A local step with nothing to do.", DAY, False, skip),
        Step("off-e", "tool-e", "A step that starts disabled.", HOUR, False, ok("off-e"), enabled=False),
    )


def gate_returning(verdict: str, seen: list | None = None):
    def gate(ctx):
        if seen is not None:
            seen.append(verdict)
        checks = []
        if verdict != "pass":
            checks.append({"name": "exit network expected", "state": verdict, "detail": "is the VPN on?"})
        return {"verdict": verdict, "egress": {"ip": "198.51.100.7"}, "checks": checks}

    return gate


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


def make_runner(data_dir: Path, calls: list | None = None, now: datetime = NOW, **kw) -> Runner:
    conn = store.connect(data_dir / "ttw.db")
    kw.setdefault("registry", fake_registry(calls if calls is not None else []))
    # a fetcher with its own transport: the runner then knows nothing it runs can reach
    # the network, and TTW_OFFLINE (set for every test run) does not hold steps back
    kw.setdefault("fetcher", make_fetcher({}, now=lambda: now))
    kw.setdefault("gate", gate_returning("pass"))
    kw.setdefault("env", {})
    return Runner(conn=conn, data_dir=data_dir, now=now, **kw)


@pytest.fixture
def calls() -> list:
    return []


@pytest.fixture
def runner(data_dir, calls) -> Runner:
    r = make_runner(data_dir, calls)
    yield r
    r.conn.close()
