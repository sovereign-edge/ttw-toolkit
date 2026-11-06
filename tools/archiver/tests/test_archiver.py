from datetime import timedelta

import httpx
import pytest

from ttw_core.testing import html_response

from .conftest import NOW, SITE, STORY, fx


def test_add_captures_and_records_earliest_snapshot(arch, data_dir):
    tracked, outcome, earliest = arch.add(STORY, label="story", every="6h")
    assert tracked["interval_seconds"] == 21600
    assert outcome.kind == "fetch" and outcome.status == 200 and outcome.changed is None
    cap = arch.captures_for(tracked["id"])[0]
    raw = data_dir / cap["raw_path"]
    assert raw.read_bytes() == fx("article_v1.html")
    assert cap["raw_path"].startswith("raw/archiver/2026/")
    assert cap["sha256"] == outcome.sha256 and len(cap["sha256"]) == 64
    assert cap["captured_at"].endswith("Z")
    assert cap["lang"] == "en"
    assert (data_dir / cap["text_path"]).read_text().startswith("US military nearly boarded")
    assert '"content-type"' in cap["headers_json"]
    assert earliest.archived_at == "2026-09-18T15:03:02Z"
    snaps = arch.snapshots_for(tracked["id"])
    assert len(snaps) == 1 and snaps[0]["kind"] == "earliest"


def test_add_twice_does_not_duplicate_tracked_row(arch):
    t1, _, _ = arch.add(STORY, label="a")
    t2, _, _ = arch.add(STORY, label="b", every="1h")
    assert t1["id"] == t2["id"]
    assert arch.conn.execute("SELECT COUNT(*) FROM tracked_urls").fetchone()[0] == 1
    assert t2["label"] == "b" and t2["interval_seconds"] == 3600
    # captures are a time series, so a second add is a second capture; snapshot row is unique
    assert len(arch.captures_for(t1["id"])) == 2
    assert len(arch.snapshots_for(t1["id"])) == 1


def test_change_detected_between_captures(arch, routes):
    tracked, _, _ = arch.add(STORY)
    routes[STORY] = html_response(fx("article_v1_template_churn.html"))
    o2 = arch.capture(tracked)
    assert o2.changed is False
    routes[STORY] = html_response(fx("article_v2.html"))
    o3 = arch.capture(tracked)
    assert o3.changed is True
    diffs = arch.diffs_for(tracked["id"])
    assert [(d["from_capture"], d["to_capture"], bool(d["changed"])) for d in diffs] == [
        (1, 2, False),
        (2, 3, True),
    ]
    assert "Special Operations Command Pacific" in diffs[1]["unified_diff"]
    # default diff is previous vs latest and is idempotent
    d = arch.diff(tracked)
    assert d["id"] == diffs[1]["id"]
    assert arch.conn.execute("SELECT COUNT(*) FROM text_diffs").fetchone()[0] == 2
    # explicit pair
    d13 = arch.diff(tracked, 1, 3)
    assert d13["changed"] and d13["from_capture"] == 1
    assert [r["id"] for r in arch.list_tracked(changed_only=True)] == [tracked["id"]]


def test_robots_refusal_recorded_with_instruction(arch, routes):
    routes[f"{SITE}/robots.txt"] = httpx.Response(200, content=b"User-agent: *\nDisallow: /\n")
    hits = []
    routes[STORY] = lambda req: (hits.append(1), html_response(b"<p>x</p>"))[1]
    tracked, outcome, _ = arch.add(STORY)
    assert outcome.kind == "refusal" and outcome.blocked
    assert outcome.status is None
    assert "robots.txt" in outcome.note
    assert "ttw-archive import" in outcome.instruction and STORY in outcome.instruction
    assert hits == []
    cap = arch.captures_for(tracked["id"])[0]
    assert cap["note"].startswith("refused:") and cap["text_path"] is None
    assert tracked["id"] and arch.resolve(STORY)["last_capture_at"] is not None


def test_http_403_recorded_as_refusal_with_body(arch, routes, data_dir):
    routes[STORY] = html_response(b"<h1>Access Denied</h1>", status=403)
    tracked, outcome, _ = arch.add(STORY)
    assert outcome.kind == "refusal" and outcome.status == 403
    cap = arch.captures_for(tracked["id"])[0]
    assert (data_dir / cap["raw_path"]).read_bytes() == b"<h1>Access Denied</h1>"
    assert cap["status"] == 403 and "403" in cap["note"]
    assert arch.diffs_for(tracked["id"]) == []


def test_network_error_recorded_as_error(arch, routes):
    routes[STORY] = httpx.ConnectError("no route")
    tracked, outcome, _ = arch.add(STORY)
    assert outcome.kind == "error" and outcome.status is None
    assert "ConnectError" in outcome.note
    assert outcome.instruction is None


def test_import_enters_evidence_chain_and_diffs(arch, routes, tmp_path, data_dir):
    routes[STORY] = html_response(b"<h1>Access Denied</h1>", status=403)
    tracked, refusal, _ = arch.add(STORY, label="blocked")
    saved = tmp_path / "saved.html"
    saved.write_bytes(fx("article_v1.html"))
    o1 = arch.import_file(saved, STORY, captured_at="2026-09-23T13:00:00Z")
    assert o1.kind == "manual_import" and o1.note == "manual_import: saved.html"
    assert o1.changed is None  # first capture with text
    cap = arch.captures_for(tracked["id"])[1]
    assert cap["status"] is None and cap["captured_at"] == "2026-09-23T13:00:00Z"
    assert cap["raw_path"].startswith("raw/archiver/2026/09/23/")
    assert (data_dir / cap["text_path"]).exists()
    # same file again: no new rows
    o1b = arch.import_file(saved, STORY)
    assert o1b.capture_id == o1.capture_id
    assert len(arch.captures_for(tracked["id"])) == 2
    # a later, edited copy diffs against the first import
    saved2 = tmp_path / "saved2.html"
    saved2.write_bytes(fx("article_v2.html"))
    o2 = arch.import_file(saved2, STORY)
    assert o2.changed is True and o2.diff_id is not None


def test_import_untracked_url_registers_it(arch, tmp_path):
    saved = tmp_path / "x.html"
    saved.write_bytes(fx("article_v1.html"))
    o = arch.import_file(saved, "https://other.test/page")
    assert arch.resolve("https://other.test/page")["id"] == o.tracked_id


def test_run_respects_schedule(arch, routes):
    tracked, _, _ = arch.add(STORY, every="6h")
    manual, _, _ = arch.add(f"{SITE}/manual")  # no interval: never due
    assert arch.run(NOW + timedelta(hours=1)) == []
    outs = arch.run(NOW + timedelta(hours=6))
    assert [o.tracked_id for o in outs] == [tracked["id"]]
    assert len(arch.captures_for(tracked["id"])) == 2
    assert len(arch.captures_for(manual["id"])) == 1
    # last_capture_at is stamped with the fetch time (NOW via the fixture), so an
    # immediate re-run at the same instant is not due again
    assert arch.due(NOW) == []


def test_refusal_is_not_retried_before_interval(arch, routes):
    routes[STORY] = html_response(b"denied", status=403)
    tracked, _, _ = arch.add(STORY, every="6h")
    assert arch.run(NOW + timedelta(hours=1)) == []
    assert len(arch.run(NOW + timedelta(hours=6))) == 1


def test_wayback_save_links_latest_capture(arch):
    tracked, outcome, _ = arch.add(STORY)
    snap, result = arch.wayback_save(tracked)
    assert snap.archived_at == "2026-09-23T12:05:00Z"
    rows = arch.snapshots_for(tracked["id"])
    saved = [r for r in rows if r["kind"] == "saved"]
    assert len(saved) == 1 and saved[0]["capture_id"] == outcome.capture_id
    arch.wayback_save(tracked)
    assert len(arch.snapshots_for(tracked["id"])) == 2  # earliest + saved, no duplicate


def test_wayback_failure_is_recorded(arch, routes):
    tracked, _, _ = arch.add(STORY)
    routes[f"https://web.archive.org/save/{STORY}"] = httpx.Response(429, content=b"slow down")
    snap, result = arch.wayback_save(tracked)
    assert snap is None and result.status == 429
    attempts = arch.attempts_for(tracked["id"])
    assert len(attempts) == 1 and not attempts[0]["ok"] and attempts[0]["status"] == 429
    assert "429" in attempts[0]["detail"]
    assert [r["kind"] for r in arch.snapshots_for(tracked["id"])] == ["earliest"]
    body, _, counts = arch.report_markdown(tracked)
    assert "### Failed Save Page Now submissions" in body and "status 429" in body
    assert counts["failed wayback submissions"] == 1


def test_backdated_import_slots_into_timeline(arch, routes, tmp_path):
    # live capture first (NOW), then an archive copy from five days earlier is imported
    tracked, live, _ = arch.add(STORY)
    routes[STORY] = html_response(fx("article_v2.html"))
    old = tmp_path / "wayback_copy.html"
    old.write_bytes(fx("article_v1_template_churn.html"))
    imp = arch.import_file(old, STORY, captured_at="2026-09-18T17:29:10Z")
    assert imp.changed is None  # nothing earlier than it in time
    ordered = [c["id"] for c in arch.captures_for(tracked["id"])]
    assert ordered == [imp.capture_id, live.capture_id]
    d = arch.diff(tracked)  # default: previous vs latest in capture time
    assert (d["from_capture"], d["to_capture"]) == (imp.capture_id, live.capture_id)
    assert not d["changed"]
    # the backdated import must not make the URL due for a scheduled run
    arch.track(STORY, every="6h")
    assert arch.resolve(STORY)["last_capture_at"] == live_at(arch, live.capture_id)
    assert arch.due(NOW + timedelta(hours=1)) == []


def live_at(arch, capture_id):
    return arch.conn.execute(
        "SELECT captured_at FROM captures WHERE id = ?", (capture_id,)
    ).fetchone()[0]


def test_report_renders(arch, routes, data_dir):
    tracked, _, _ = arch.add(STORY, label="story")
    routes[STORY] = html_response(fx("article_v2.html"))
    arch.capture(tracked)
    arch.wayback_save(tracked)
    path = arch.write_report(tracked)
    assert path == data_dir / "reports" / "archiver" / "2026-09-23_story.md"
    text = path.read_text()
    assert text.startswith("# Archive timeline: story")
    assert "| id | captured (UTC) | status | sha256 | kind | changed | note |" in text
    assert "| first |" in text and "| yes |" in text
    assert "### Capture 1 to 2: CHANGED" in text
    assert "```diff" in text and "+Editor's note" in text
    assert "- earliest: 2026-09-18T15:03:02Z" in text
    assert "- saved: 2026-09-23T12:05:00Z" in text
    assert "—" not in text


def test_cli_smoke(arch, data_dir, monkeypatch):
    from click.testing import CliRunner
    from ttw_archiver import cli

    monkeypatch.setattr(cli, "Archiver", lambda: arch)
    r = CliRunner().invoke(cli.main, ["add", STORY, "--label", "story", "--every", "6h"])
    assert r.exit_code == 0, r.output
    assert "[fetch] capture 1 status=200" in r.output
    assert "earliest wayback: 2026-09-18T15:03:02Z" in r.output
    r = CliRunner().invoke(cli.main, ["list"])
    assert "every=6h" in r.output
    r = CliRunner().invoke(cli.main, ["diff", "1"])
    assert r.exit_code != 0 and "only one capture" in r.output
    r = CliRunner().invoke(cli.main, ["run"])
    assert r.exit_code == 0 and r.output == ""
    r = CliRunner().invoke(cli.main, ["report", "story"])
    assert r.exit_code != 0  # label is not a valid ref; ids and URLs are
    r = CliRunner().invoke(cli.main, ["report", "1"])
    assert r.exit_code == 0 and "wrote" in r.output


def test_record_result_archives_without_refetch(arch, routes):
    hits = []
    routes[STORY] = lambda req: (hits.append(1), html_response(fx("article_v1.html")))[1]
    result = arch.fetcher.get(STORY)
    assert len(hits) == 1
    o = arch.record_result(STORY, result, label="from-watch")
    assert o.kind == "fetch" and o.status == 200 and len(hits) == 1
    tracked = arch.resolve(STORY)
    assert tracked["label"] == "from-watch" and tracked["interval_seconds"] is None
    assert len(arch.captures_for(tracked["id"])) == 1


def test_wayback_save_uses_spn2_when_keys_are_set(arch, monkeypatch):
    from ttw_archiver import wayback as wb

    from .conftest import FIXTURES

    monkeypatch.setenv("WAYBACK_ACCESS_KEY", "k")
    monkeypatch.setenv("WAYBACK_SECRET_KEY", "s")
    tracked, outcome, _ = arch.add(STORY)
    calls = []
    base_client = arch.fetcher.client

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "POST" and str(request.url) == wb.SPN2_URL:
            return httpx.Response(200, content=(FIXTURES / "spn2_submit.json").read_bytes())
        if str(request.url).startswith(wb.SPN2_STATUS_URL):
            return httpx.Response(200, content=(FIXTURES / "spn2_status_success.json").read_bytes())
        return base_client.send(request)

    arch.fetcher.client = httpx.Client(transport=httpx.MockTransport(handler))
    arch._sleep = lambda s: None
    snap, result = arch.wayback_save(tracked)
    assert snap.archived_at == "2026-09-24T12:05:00Z"
    attempts = arch.attempts_for(tracked["id"])
    assert (
        len(attempts) == 1
        and attempts[0]["ok"]
        and attempts[0]["detail"] == "spn2: job spn2-a1b2c3d4 success"
    )
    assert calls[0] == ("POST", wb.SPN2_URL)
    saved = [r for r in arch.snapshots_for(tracked["id"]) if r["kind"] == "saved"]
    assert saved[0]["capture_id"] == outcome.capture_id


def test_wayback_anonymous_attempt_detail_names_method(arch, monkeypatch):
    monkeypatch.delenv("WAYBACK_ACCESS_KEY", raising=False)
    monkeypatch.delenv("WAYBACK_SECRET_KEY", raising=False)
    tracked, _, _ = arch.add(STORY)
    arch.wayback_save(tracked)
    assert arch.attempts_for(tracked["id"])[0]["detail"] == "anonymous: saved"


def test_an_imported_time_is_stored_in_the_one_format_everything_compares(arch, tmp_path):
    saved = tmp_path / "saved.html"
    for n, given in enumerate(("2026-11-05 09:00", "2026-11-05T01:00:00-08:00", "2026-11-05T09:00:00Z")):
        saved.write_text(f"<html><body><article><p>Copy number {n} of the page.</p></article></body></html>")
        o = arch.import_file(saved, STORY, captured_at=given)
        stored = arch.conn.execute("SELECT captured_at FROM captures WHERE id = ?", (o.capture_id,)).fetchone()[0]
        assert stored == "2026-11-05T09:00:00Z", given
    with pytest.raises(ValueError, match="not a date or time"):
        arch.import_file(saved, STORY, captured_at="zzzz")
