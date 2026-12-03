"""The shared per-host rate limit: one interval per host across threads and processes."""

from __future__ import annotations

import subprocess
import sys
import threading
import time

from ttw_core.fetch import SharedRateLimiter


def _assert_spaced(stamps: list[float], interval: float) -> None:
    """Stamps are taken just after each wait returns, outside the lock, so one can be
    late by a scheduler tick and two can swap places. What the limit guarantees is the
    total: n requests take at least n - 1 intervals. Without a shared clock the two
    callers interleave and the total halves, so this still tells the two apart; the
    smallest gap may shrink by jitter but never to nothing."""
    stamps = sorted(stamps)
    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    assert stamps[-1] - stamps[0] >= (len(stamps) - 1) * interval * 0.97, gaps
    assert min(gaps) >= interval * 0.5, gaps


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))
        self.t += seconds


def test_file_names_are_readable_and_never_collide():
    name = SharedRateLimiter.file_name
    assert name("t.me") == "t.me.last" and name("RDAP.org") == "rdap.org.last"
    port, v6 = name("example.com:8443"), name("[2001:db8::1]:443")
    assert port.startswith("example.com_8443-") and port.endswith(".last")
    assert v6.startswith("_2001_db8__1__443-")
    assert name("a:b") != name("a_b") and name("a:b") != name("a?b")


def test_the_interval_is_measured_from_the_last_request_to_that_host(tmp_path):
    c = Clock()
    lim = SharedRateLimiter(default_interval=2.0, host_intervals={"slow.example": 5.0},
                            sleep=c.sleep, lock_dir=tmp_path, wall_clock=c)
    assert lim.wait("a.example") == 0.0  # never contacted
    c.t += 0.5
    assert lim.wait("a.example") == 1.5
    assert lim.wait("b.example") == 0.0  # another host does not wait
    assert lim.wait("slow.example") == 0.0 and lim.wait("slow.example") == 5.0
    c.t += 10
    assert lim.wait("a.example") == 0.0
    assert (tmp_path / "a.example.last").read_text().strip() == f"{c.t:.6f}"
    # a time in the future (clock set back) waits one interval at most
    (tmp_path / "a.example.last").write_text(f"{c.t + 3600:.6f}\n")
    assert lim.wait("a.example") == 2.0
    # a damaged file is no record
    (tmp_path / "a.example.last").write_text("garbage\n")
    assert lim.wait("a.example") == 0.0
    assert lim.degraded is None


def test_a_second_limiter_in_another_process_sees_the_same_clock(tmp_path):
    c = Clock()
    first = SharedRateLimiter(default_interval=2.0, sleep=c.sleep, lock_dir=tmp_path, wall_clock=c)
    second = SharedRateLimiter(default_interval=2.0, sleep=c.sleep, lock_dir=tmp_path, wall_clock=c)
    first.wait("t.me")
    c.t += 0.25
    assert second.wait("t.me") == 1.75


def test_a_lock_directory_that_cannot_be_used_falls_back_to_this_process(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    c = Clock()
    lim = SharedRateLimiter(default_interval=2.0, sleep=c.sleep, lock_dir=blocker / "hosts", wall_clock=c)
    assert lim.wait("t.me") == 0.0 and lim.degraded and "per process" in lim.degraded


def test_threads_in_one_process_are_spaced(tmp_path):
    lim = SharedRateLimiter(default_interval=0.12, lock_dir=tmp_path)
    stamps: list[float] = []
    guard = threading.Lock()

    def worker():
        for _ in range(3):
            lim.wait("busy.example")
            with guard:
                stamps.append(time.time())

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _assert_spaced(stamps, 0.12)


SCRIPT = """
import sys, time
from pathlib import Path
from ttw_core.fetch import SharedRateLimiter
lim = SharedRateLimiter(default_interval=float(sys.argv[2]), lock_dir=Path(sys.argv[1]))
for _ in range(int(sys.argv[3])):
    lim.wait("shared.example")
    print(f"{time.time():.6f}", flush=True)
"""


def test_two_processes_together_send_no_more_than_one_request_per_interval(tmp_path):
    """The web app's job worker and a scheduled run are separate processes. Before this
    each kept its own clock, so together they could reach a host twice per interval."""
    interval, each = 0.15, 5
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", SCRIPT, str(tmp_path), str(interval), str(each)],
            stdout=subprocess.PIPE, text=True,
        )
        for _ in range(2)
    ]
    stamps = [float(x) for p in procs for x in p.communicate(timeout=60)[0].split()]
    assert len(stamps) == 2 * each
    _assert_spaced(stamps, interval)
