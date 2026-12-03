import fcntl
from datetime import timedelta

import pytest
from ttw_runner.core import GATE_STEP, RunnerBusy, render_run

from .conftest import NOW, gate_returning, make_runner


def test_steps_start_from_defaults_and_can_be_changed(runner):
    steps = runner.steps()
    assert [s["name"] for s in steps] == ["net-a", "net-b", "local-c", "local-skip", "off-e"]
    a = steps[0]
    assert a["every"] == "1h" and a["enabled"] == 1 and a["network"] and a["due"]
    assert a["args"] == {"since": "24h"} and a["last_started_at"] is None and a["next_due"] is None
    assert steps[4]["enabled"] == 0 and not steps[4]["due"]
    assert runner.due() == ["net-a", "net-b", "local-c", "local-skip"]
    s = runner.set("net-a", every_seconds=1800, args={"since": "48H"})
    assert s["every"] == "30m" and s["args"] == {"since": "48h"}
    assert runner.set("net-a", args={"since": ""})["args"] == {"since": "24h"}  # back to the default
    assert runner.set("net-a", args={"since": "48h"})["args"] == {"since": "48h"}
    # a value the step could not use is refused when it is set, not on every later run
    for bad in ({"since": "1 day"}, {"since": "last"}, {"extra": "x"}):
        with pytest.raises(ValueError):
            runner.set("net-a", args=bad)
    with pytest.raises(ValueError, match="takes no arguments"):
        runner.set("local-c", args={"since": "24h"})
    with pytest.raises(ValueError, match="at most 366 days"):
        runner.set("net-a", every_seconds=999999 * 604800)
    assert runner.steps()[0]["every"] == "30m" and runner.steps()[0]["args"] == {"since": "48h"}
    assert runner.set("off-e", enabled=True)["enabled"] == 1
    assert runner.set("net-b", enabled=False)["due"] is False
    with pytest.raises(ValueError):
        runner.set("net-a", every_seconds=5)
    with pytest.raises(LookupError):
        runner.set("nope", enabled=True)
    assert runner.gate() == "fail" and runner.set_gate("warn") == "warn" and runner.gate() == "warn"
    with pytest.raises(ValueError):
        runner.set_gate("maybe")
    # the operator's settings survive a new Runner over the same database
    again = make_runner(runner.data_dir)
    assert again.steps()[0]["every"] == "30m" and again.gate() == "warn"


def test_first_run_executes_due_steps_in_order_and_records_everything(runner, calls):
    result = runner.run(trigger="schedule")
    assert [c[0] for c in calls] == ["net-a", "net-b", "local-c", "local-skip"]
    assert calls[0][1] == {"since": "24h"}
    assert result.run_id == 1 and result.trigger == "schedule" and result.opsec == "pass"
    assert [(s.step, s.status) for s in result.steps] == [
        (GATE_STEP, "ok"),
        ("net-a", "ok"),
        ("net-b", "failed"),
        ("local-c", "ok"),
        ("local-skip", "skipped"),
    ]
    assert result.steps[0].result == "pass: egress 198.51.100.7"
    assert result.steps[2].error == "RuntimeError: boom" and result.steps[4].result == "nothing to do"
    assert (result.count("ok"), result.count("failed"), result.count("skipped")) == (2, 1, 1)
    row = runner.runs()[0]
    assert (row["ok"], row["failed"], row["skipped"], row["opsec"]) == (2, 1, 1, "pass")
    assert row["started_at"] == "2026-11-05T09:00:00Z" and row["finished_at"] == "2026-11-05T09:00:00Z"
    assert [r["step"] for r in runner.step_runs(1)] == [GATE_STEP, "net-a", "net-b", "local-c", "local-skip"]
    by = {s["name"]: s for s in runner.steps()}
    assert by["net-a"]["last_status"] == "ok" and by["net-a"]["last_result"] == "net-a done"
    assert by["net-b"]["last_status"] == "failed" and by["net-b"]["last_result"] == "RuntimeError: boom"
    assert by["net-a"]["next_due"] == "2026-11-05T10:00:00Z" and not by["net-a"]["due"]
    assert by["off-e"]["last_status"] is None
    text = render_run(result)
    assert text.startswith("run 1 (schedule) 2026-11-05T09:00:00Z to 2026-11-05T09:00:00Z: 2 ok, 1 failed, 1 skipped; opsec pass")
    assert "  [failed] net-b: RuntimeError: boom" in text


def test_nothing_due_leaves_no_run_row(runner, calls):
    runner.run()
    calls.clear()
    again = runner.run(trigger="schedule")
    assert again.nothing_due and again.steps == [] and calls == []
    assert len(runner.runs()) == 1
    assert render_run(again) == "2026-11-05T09:00:00Z nothing due"


def test_only_elapsed_intervals_run_later(data_dir, calls):
    make_runner(data_dir, calls).run()
    calls.clear()
    later = make_runner(data_dir, calls, now=NOW + timedelta(hours=1))
    assert later.due() == ["net-a", "local-c"]
    result = later.run()
    assert [c[0] for c in calls] == ["net-a", "local-c"] and result.run_id == 2
    calls.clear()
    much_later = make_runner(data_dir, calls, now=NOW + timedelta(days=2))
    assert much_later.due() == ["net-a", "net-b", "local-c", "local-skip"]


def test_named_and_forced_runs(runner, calls):
    result = runner.run(["off-e", "local-c"])
    # registry order, a disabled step runs when named, and no gate for local steps
    assert [c[0] for c in calls] == ["local-c", "off-e"] and result.opsec is None
    assert [s.step for s in result.steps] == ["local-c", "off-e"]
    calls.clear()
    forced = runner.run(force=True)
    assert [c[0] for c in calls] == ["net-a", "net-b", "local-c", "local-skip"]
    assert forced.trigger == "manual"
    with pytest.raises(LookupError):
        runner.run(["nope"])


def test_gate_fail_holds_network_steps_back_and_they_stay_due(data_dir, calls):
    seen = []
    r = make_runner(data_dir, calls, gate=gate_returning("fail", seen))
    result = r.run()
    assert seen == ["fail"] and result.opsec == "fail"
    assert [c[0] for c in calls] == ["local-c", "local-skip"]
    by = {s.step: s for s in result.steps}
    assert by[GATE_STEP].status == "failed"
    assert by[GATE_STEP].result == "fail: egress 198.51.100.7; exit network expected: is the VPN on?"
    assert by["net-a"].status == "skipped" and by["net-a"].result == "held back by the opsec gate (fail)"
    assert by["local-c"].status == "ok"
    assert result.count("skipped") == 3 and result.count("failed") == 0
    assert r.due() == ["net-a", "net-b"]  # still due: the next run tries again
    assert {s["name"]: s["last_status"] for s in r.steps()}["net-a"] is None


def test_gate_policies(data_dir, calls):
    seen = []
    r = make_runner(data_dir, calls, gate=gate_returning("warn", seen))
    assert r.run(["net-a"]).steps[1].status == "ok"  # policy fail lets a warning through
    r.set_gate("warn")
    held = r.run(["net-a"])
    assert held.opsec == "warn" and held.steps[1].result == "held back by the opsec gate (warn)"
    assert held.steps[0].status == "ok"  # the check itself ran fine
    r.set_gate("off")
    calls.clear()
    seen.clear()
    off = r.run(["net-a"])
    assert seen == [] and off.opsec is None and [s.step for s in off.steps] == ["net-a"]
    assert [c[0] for c in calls] == ["net-a"]


def test_gate_that_raises_counts_as_fail(data_dir, calls):
    def broken(ctx):
        raise OSError("offline")

    r = make_runner(data_dir, calls, gate=broken)
    result = r.run(["net-a", "local-c"])
    assert result.opsec == "fail" and [c[0] for c in calls] == ["local-c"]
    assert result.steps[0].result == "fail: the check itself failed (OSError: offline)"
    assert result.steps[1].status == "skipped"


def test_second_process_is_refused_while_a_run_holds_the_lock(runner, calls, data_dir):
    handle = open(data_dir / "runner.lock", "w")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(RunnerBusy):
            runner.run()
        assert calls == [] and runner.runs() == []
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()
    assert runner.run().run_id == 1
    # nothing due does not need the lock
    handle = open(data_dir / "runner.lock", "a+")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert runner.run().nothing_due
        # a contender leaves the holder's line in the lock file alone
        handle.write("4242 holder\n")
        handle.flush()
        with pytest.raises(RunnerBusy):
            runner.run(["local-c"])
        assert (data_dir / "runner.lock").read_text().endswith("4242 holder\n")
    finally:
        handle.close()


def test_a_lock_that_cannot_be_taken_at_all_is_not_reported_as_busy(runner, monkeypatch):
    import errno

    def no_locks(handle, flags):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", no_locks)
    with pytest.raises(OSError, match="No locks available") as raised:
        runner.run()
    assert not isinstance(raised.value, RunnerBusy)


def test_what_to_run_is_decided_after_the_lock_is_held(data_dir, calls):
    """Process B asked what was due while A was still finishing; by the time B holds the
    lock A has run those steps, and B must not run them again."""
    b = make_runner(data_dir, calls)
    a = make_runner(data_dir, calls)
    take = b._lock

    def a_finishes_first():
        a.run()
        return take()

    b._lock = a_finishes_first
    result = b.run()
    assert result.nothing_due
    assert [c[0] for c in calls] == ["net-a", "net-b", "local-c", "local-skip"]


def test_an_hourly_step_runs_every_hour_on_a_half_hour_tick(data_dir, calls):
    """The scheduler fires a few seconds early or late each time, and a step starts
    after the gate and the steps before it. Neither may push an hourly step to 90
    minutes."""
    jitter = [7, 2, 9, 1, 4, 0, 8, 3, 6, 2, 5, 1, 7]  # seconds after each half hour
    ran_at = []
    for tick, late in enumerate(jitter):
        when = NOW + timedelta(minutes=30 * tick, seconds=late)
        r = make_runner(data_dir, calls, now=when)
        r.set("net-b", enabled=False)
        if any(s.step == "net-a" for s in r.run(trigger="schedule").steps):
            ran_at.append(tick)
        r.conn.close()
    assert ran_at == [0, 2, 4, 6, 8, 10, 12]
    row = make_runner(data_dir, calls, now=NOW + timedelta(hours=6, minutes=10)).steps()[0]
    assert row["anchor_at"] == "2026-11-05T15:00:07Z" and row["next_due"] == "2026-11-05T16:00:07Z"
    assert not row["due"]


def test_offline_skips_the_network_steps_and_the_check(data_dir, calls):
    """A runner on the real network with TTW_OFFLINE set (every test run sets it): the
    network steps are skipped and stay due, the opsec check is not run, and the local
    steps run as usual."""
    seen = []
    r = make_runner(data_dir, calls, fetcher=None, gate=gate_returning("pass", seen))
    assert r.offline()
    result = r.run(trigger="schedule")
    assert seen == [] and GATE_STEP not in [s.step for s in result.steps]
    assert [c[0] for c in calls] == ["local-c", "local-skip"]
    skipped = [s for s in result.steps if s.step in ("net-a", "net-b")]
    assert all(s.status == "skipped" and s.result == "skipped: TTW_OFFLINE is set; network steps stay due" for s in skipped)
    assert result.offline_skipped == 2 and result.held_back == 0 and result.needs_attention
    assert r.due() == ["net-a", "net-b"]


def test_offline_does_not_touch_a_runner_whose_fetcher_cannot_reach_the_network(runner):
    assert not runner.offline()  # the fixture's fetcher answers from a table
