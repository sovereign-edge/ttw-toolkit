"""Offline tests: tool registration and the database-only tools against a temp data dir."""

from __future__ import annotations

import asyncio

import pytest
from ttw_mcp import tools
from ttw_mcp.server import TOOLS, build_server
from ttw_mcp.tools_evidence import EVIDENCE_TOOLS


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    (d / "reports" / "archiver").mkdir(parents=True)
    (d / "reports" / "archiver" / "2026-09-24_x.md").write_text("# X\n\nbody\n", encoding="utf-8")
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


def test_every_tool_is_registered_with_a_description():
    server = build_server()
    listed = asyncio.run(server.list_tools())
    names = {t.name for t in listed}
    assert names == {fn.__name__ for fn, _ in [*TOOLS, *EVIDENCE_TOOLS]}
    assert all(t.description for t in listed)
    assert len(names) >= 40


def test_status_and_reports(data_dir):
    s = tools.toolkit_status()
    assert "captures (all tools)" in s and "REDDIT_CLIENT_ID" in s and "—" not in s
    assert "2026-09-24_x.md" in tools.reports_list()
    assert tools.reports_list("bsky-monitor") == "No reports yet."
    assert tools.report_read("archiver", "2026-09-24_x.md").startswith("# X")
    assert "No such report" in tools.report_read("archiver", "../../ttw.db")


def test_archive_import_and_report_without_network(data_dir, tmp_path):
    saved = tmp_path / "saved.html"
    saved.write_bytes(
        b"<html lang='en'><body><article><p>"
        + b"The vessel was boarded on Monday according to four sources. " * 8
        + b"</p></article></body></html>"
    )
    out = tools.archive_import(
        str(saved), "https://x.test/story", captured_at="2026-09-18T17:29:10Z"
    )
    assert out.startswith("[manual_import] capture 1")
    assert "https://x.test/story" in tools.archive_list()
    assert "only one capture" in tools.archive_diff("https://x.test/story")
    report = tools.archive_report("https://x.test/story")
    assert report.startswith("# Archive timeline") and "Written to" in report
    assert "File not found" in tools.archive_import(
        str(tmp_path / "missing.html"), "https://x.test/a"
    )


def test_bsky_and_watch_read_tools_on_empty_db(data_dir):
    assert tools.bsky_watchlist() == "Watchlist is empty."
    assert "No stored posts" in tools.bsky_posts()
    assert tools.telegram_watchlist() == "Watchlist is empty."
    assert "No stored posts" in tools.telegram_posts()
    assert "Term #1 in set s: hotline" == tools.telegram_add_term("hotline", "s")
    assert "- term #1: hotline" in tools.telegram_watchlist()
    assert tools.telegram_post("nonsense").startswith("Not captured: not a Telegram post reference")
    assert "No sets on the watchlist" not in tools.telegram_digest("s") and "Telegram posts" in tools.toolkit_status()
    steps = tools.runner_steps()
    assert steps.startswith("Opsec gate: fail") and "| archiver-due | on | network | 1h |" in steps
    assert tools.runner_history() == "No runs yet."
    assert tools.runner_set("search-index", every="2h") == "search-index: on, every 2h"
    assert "unknown step" in tools.runner_set("nope", enabled=False)
    assert tools.runner_gate("off").startswith("Opsec gate: off.") and "must be one of" in tools.runner_gate("x")
    out = tools.runner_run("search-index, evidence-manifest")
    assert out.startswith("run 1 (manual)") and "[ok] search-index" in out and "[ok] evidence-manifest" in out
    assert tools.runner_history().startswith("run 1 (manual)") and "unknown step" in tools.runner_run("nope")
    plist = tools.runner_launchd("1h")
    assert "<integer>3600</integer>" in plist and "launchctl bootstrap" in plist
    assert tools.domain_list() == "No domains under watch."
    assert tools.domain_add("https://www.desk.example/x, desk.example, nonsense", "c").startswith("Added 1: desk.example.")
    assert "| desk.example | c | never |" in tools.domain_list("c")
    assert "not under watch" in tools.domain_show("other.example")
    assert tools.domain_changes() == "No changes recorded." and tools.domain_shared("c").startswith("Nothing in common")
    assert tools.domain_add_case("nope", "x") == "kind must be trace, cite or story."
    assert "no propagation cases" in tools.domain_add_case("trace", "x")
    assert tools.opsec_checklist().startswith("# Operator opsec checklist")
    assert "domains under watch" in tools.toolkit_status() and "TTW_OPSEC_EXPECT" in tools.toolkit_status()
    assert "No alert rules" in tools.watch_alert_rules()
    assert "Alert rule #" in tools.watch_add_alert("hotline", "en")
    assert "hotline" in tools.watch_alert_rules()
    assert "No alert hits" in tools.watch_alert_hits()
    assert tools.trace_cases() == "No cases."


def test_reddit_fixture_search_and_report(data_dir):
    out = tools.reddit_search(
        '"AI" "Chinese ship" CNN', "r/worldnews, r/CredibleDefense", since="30d", fixtures=True
    )
    assert "| id |" in out and "r/" in out
    first_id = out.splitlines()[2].split("|")[1].strip()
    assert tools.reddit_thread(first_id, fixtures=True).startswith("Stored ")
    report = tools.reddit_report(first_id, anonymise=True)
    assert report.startswith("# Reddit thread report") and "user_1" in report
    assert "credentials" in tools.reddit_status().lower()


def test_brief_tools(data_dir):
    assert tools.brief_history() == "No brief written yet."
    shown = tools.brief()
    assert shown.startswith("# Brief: ") and "## Needs attention" in shown and "- (none)" in shown
    assert "or 'last'" in tools.brief("yesterday")
    assert tools.brief_history() == "No brief written yet."  # showing one writes nothing
    tools.telegram_add_term("hotline", "s")
    written = tools.brief("last", write=True)
    assert "- window: 24h (no earlier brief)" in written and "Written to " in written
    assert list((data_dir / "reports" / "brief").glob("*_brief-*.md"))
    assert "| 0 | 0 |" in tools.brief_history()
    assert "daily-brief" in tools.runner_steps()
    assert chr(0x2014) not in shown + written


def test_the_connector_reads_the_repo_env_before_serving(monkeypatch):
    from ttw_mcp import server

    seen = []

    class Stub:
        def run(self, transport):
            seen.append(transport)

    monkeypatch.setattr(server.envfile, "load_repo_env", lambda: seen.append("env") or [])
    monkeypatch.setattr(server, "build_server", lambda: Stub())
    server.main()
    assert seen == ["env", "stdio"]


def test_status_and_schedule_say_when_offline(data_dir, monkeypatch):
    assert "Network: OFFLINE (TTW_OFFLINE is set)" in tools.toolkit_status()
    assert "TTW_OFFLINE is set: runs skip the network steps" in tools.runner_steps()
    monkeypatch.delenv("TTW_OFFLINE")
    assert "Network: online" in tools.toolkit_status()
    assert "TTW_OFFLINE is set" not in tools.runner_steps()
