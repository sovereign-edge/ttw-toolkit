"""The shipped registry against an empty database and a transport that answers 404."""

from ttw_runner.core import GATE_STEP, Runner
from ttw_runner.steps import REGISTRY

from ttw_core import store
from ttw_core.testing import make_fetcher

from .conftest import NOW


def _runner(data_dir, **kw) -> Runner:
    conn = store.connect(data_dir / "ttw.db")
    return Runner(conn=conn, data_dir=data_dir, now=NOW, fetcher=make_fetcher({}, now=lambda: NOW), env={}, **kw)


def test_registry_shape():
    names = [s.name for s in REGISTRY]
    assert len(names) == len(set(names)) == 15
    assert names[0] == "archiver-due" and names[-1] == "daily-brief"
    # every network step comes before every local one, so digests see the fresh data
    kinds = [s.network for s in REGISTRY]
    assert kinds == sorted(kinds, reverse=True)
    assert all(s.every >= 3600 and s.description.endswith(".") for s in REGISTRY)


def test_every_shipped_step_runs_on_an_empty_database(data_dir):
    r = _runner(data_dir)
    r.set_gate("off")
    r.set("watch-run", enabled=False)  # it would poll every shipped source
    result = r.run(force=True)
    by = {s.step: s for s in result.steps}
    assert GATE_STEP not in by and "watch-run" not in by
    assert by["archiver-due"].status == "ok" and by["archiver-due"].result == "nothing due"
    assert by["bsky-pull"].result.startswith("0 new posts") and by["telegram-pull"].result.startswith("0 new posts")
    assert by["bsky-snapshot"].result == "0 engagement rows"
    assert by["reddit-run"].status == "skipped" and "credentials" in by["reddit-run"].result
    assert by["domain-run"].result == "no domains under watch"
    assert by["search-index"].status == "ok" and "added" in by["search-index"].result
    assert by["evidence-warc-sync"].status == "ok"
    assert by["evidence-manifest"].status == "ok" and by["evidence-manifest"].result.startswith("manifest 2026-11-05")
    # a day with no captures gets no manifest of its own
    assert "2026-11-04" not in by["evidence-manifest"].result
    assert not (data_dir / "manifests" / "2026-11-04.sha256").exists()
    assert by["bsky-digest"].status == "skipped" and by["telegram-digest"].status == "skipped"
    assert by["watch-digest"].status == "ok" and by["watch-digest"].result.startswith("wrote 2026-11-05_digest")
    assert by["domain-report"].status == "skipped"
    # the brief closes the run and reports on it: nothing happened, nothing went wrong
    assert by["daily-brief"].result == "wrote 2026-11-05_brief-0900.md: 0 signals, 0 collection problems"
    assert result.count("failed") == 0, [(s.step, s.error) for s in result.steps if s.status == "failed"]
    assert (data_dir / "reports" / "official-watch").is_dir()


def test_steps_do_real_work_when_there_is_something_to_do(data_dir):
    from ttw_domain.core import DomainIntel
    from ttw_telegram.core import TelegramCollector

    r = _runner(data_dir)
    r.set_gate("off")
    TelegramCollector(conn=r.conn, data_dir=data_dir, now=NOW).add_term("x", "s")
    DomainIntel(conn=r.conn, data_dir=data_dir, now=NOW, env={}).add("desk.example")
    result = r.run(["telegram-digest", "domain-run", "domain-report"])
    by = {s.step: s for s in result.steps}
    assert by["telegram-digest"].result == "wrote 2026-11-05_digest-all.md"
    # every lookup gets a 404 from the transport: recorded as errors, not a failed step
    assert by["domain-run"].status == "ok" and by["domain-run"].result.startswith("1 domains, 8 lookups, 0 changes, 8 errors")
    assert by["domain-report"].result == "wrote 2026-11-05_domains-all.md"
    assert r.set("domain-run", args={"ct": "0"})["args"] == {"ct": "0"}
    assert r.run(["domain-run"]).steps[0].result.startswith("1 domains, 7 lookups")


def test_default_gate_fails_closed_when_nothing_answers(data_dir):
    r = _runner(data_dir)
    result = r.run(["telegram-pull", "search-index"])
    by = {s.step: s for s in result.steps}
    assert result.opsec == "fail" and by[GATE_STEP].status == "failed"
    assert by[GATE_STEP].result.startswith("fail: egress unknown; egress address: neither service answered")
    assert by["telegram-pull"].status == "skipped" and by["search-index"].status == "ok"
    # the check left its evidence: two egress captures and an opsec run row
    assert r.conn.execute("SELECT COUNT(*) FROM captures WHERE tool = 'domain-intel'").fetchone()[0] == 2
    assert r.conn.execute("SELECT verdict FROM domain_opsec_runs").fetchone()[0] == "fail"


def test_the_brief_step_reports_on_the_run_it_closes(data_dir):
    from ttw_brief.core import Brief

    r = _runner(data_dir)
    result = r.run(["telegram-pull", "daily-brief"])
    by = {s.step: s for s in result.steps}
    # the default gate fails closed here, and the brief written by the same run says so
    assert by["telegram-pull"].status == "skipped"
    assert by["daily-brief"].result == "wrote 2026-11-05_brief-0900.md: 0 signals, 1 collection problem"
    text = (data_dir / "reports" / "brief" / "2026-11-05_brief-0900.md").read_text(encoding="utf-8")
    assert "the opsec gate held the network steps back in 1 run" in text
    assert "| telegram-pull | held back by the opsec gate (fail) | 1 |" in text
    assert Brief(conn=r.conn, data_dir=data_dir, now=NOW).last()["window_end"] == "2026-11-05T09:00:00Z"
    assert r.set("daily-brief", args={"since": "48h"})["args"] == {"since": "48h"}


def test_the_manifest_step_goes_back_for_yesterdays_late_captures(data_dir):
    from ttw_evidence.core import Evidence

    r = _runner(data_dir)

    def capture(name: str, at: str) -> None:
        raw = store.write_raw(data_dir / "raw" / "archiver" / name, name.encode())
        store.insert_capture(
            r.conn,
            store.CaptureRow(
                tool="archiver", requested_url=f"https://desk.example/{name}", final_url=f"https://desk.example/{name}",
                status=200, captured_at=at, sha256=store.sha256_hex(name.encode()),
                raw_path=str(raw.relative_to(data_dir)), text_path=None, lang=None,
            ),
            data_dir,
        )

    capture("morning.html", "2026-11-04T08:00:00Z")
    yesterday = Evidence(conn=r.conn, data_dir=data_dir, now=NOW.replace(day=4))
    assert yesterday.manifest().lines >= 1  # yesterday's run, at 09:00
    capture("evening.html", "2026-11-04T15:00:00Z")  # arrives after that manifest
    capture("today.html", "2026-11-05T08:30:00Z")
    result = r.run(["evidence-manifest"]).steps[0]
    assert result.status == "ok"
    assert result.result.startswith("manifest 2026-11-05: ") and "; manifest 2026-11-04: " in result.result
    text = (data_dir / "manifests" / "2026-11-04.sha256").read_text(encoding="utf-8")
    assert "evening.html" in text and "morning.html" in text
    # nothing new for yesterday: only today's manifest is mentioned
    assert "2026-11-04" not in r.run(["evidence-manifest"]).steps[0].result
