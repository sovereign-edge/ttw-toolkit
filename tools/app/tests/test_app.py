"""Smoke tests for the web app against a temporary data directory. No network."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "reports" / "archiver").mkdir(parents=True)
    (data / "reports" / "archiver" / "2026-09-24_example.md").write_text(
        "# Example\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n", encoding="utf-8"
    )
    monkeypatch.setenv("TTW_DATA_DIR", str(data))
    from ttw_app.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/archiver",
        "/archiver?changed=1",
        "/jobs",
        "/reports",
        "/settings",
        "/bsky",
        "/telegram",
        "/telegram?set_name=x&channel=@abc&since=7d",
        "/telegram?since=soon",
        "/domains",
        "/domains?label=x",
        "/domains/opsec/checklist",
        "/runner",
        "/brief",
        "/brief?since=7d",
        "/brief?since=last",
        "/brief?since=soon",
        "/watch",
        "/reddit",
        "/trace",
    ],
)
def test_pages_render(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text[:200]
    assert "ttw-toolkit" in r.text


def test_report_renders_markdown_and_raw(client):
    r = client.get("/reports/archiver/2026-09-24_example.md")
    assert r.status_code == 200 and "<table>" in r.text
    r = client.get("/reports/archiver/2026-09-24_example.md?raw=1")
    assert r.status_code == 200 and r.text.startswith("# Example")
    assert client.get("/reports/archiver/../../ttw.db").status_code in (404, 400)
    assert client.get("/reports/archiver/missing.md").status_code == 404


def test_archiver_add_validates_and_queues(client):
    r = client.post(
        "/archiver/add", data={"url": "ftp://x", "label": "", "every": ""}, follow_redirects=False
    )
    assert r.status_code == 303 and "err=" in r.headers["location"]
    r = client.post(
        "/archiver/add",
        data={"url": "https://x.test/a", "label": "", "every": "soon"},
        follow_redirects=False,
    )
    assert "err=" in r.headers["location"]


def test_archiver_import_creates_capture(client, tmp_path):
    from ttw_archiver.core import Archiver

    from ttw_core import store
    from ttw_core.paths import data_dir

    conn = store.connect(data_dir() / "ttw.db")
    tracked = Archiver(conn=conn, data_dir=data_dir()).track("https://x.test/story", label="s")
    conn.close()
    html = (
        b"<html lang='en'><body><article><p>"
        + b"Sentence number one about a ship. " * 10
        + b"</p></article></body></html>"
    )
    r = client.post(
        f"/archiver/{tracked['id']}/import",
        files={"file": ("saved.html", html, "text/html")},
        data={"captured_at": "2026-09-18T17:29:10Z"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "manual_import" in r.headers["location"]
    page = client.get(f"/archiver/{tracked['id']}")
    assert "2026-09-18T17:29:10Z" in page.text and "manual_import" in page.text
    assert not (Path(data_dir()) / "incoming" / "archiver" / "saved.html").exists()


def test_job_runner_records_failure(client):
    from ttw_app.jobs import get_job

    from ttw_core import store
    from ttw_core.paths import data_dir

    runner = client.app.state.runner

    def boom(ctx):
        ctx.log("about to fail")
        raise RuntimeError("nope")

    job_id = runner.submit("archiver", "test", boom, {"x": 1})
    runner._queue.join()
    conn = store.connect(data_dir() / "ttw.db")
    job = get_job(conn, job_id)
    assert job["status"] == "failed" and "nope" in job["error"] and "about to fail" in job["log"]
    r = client.get(f"/jobs/{job_id}")
    assert r.status_code == 200 and "failed" in r.text


def test_telegram_forms_validate_and_queue(client):
    r = client.post("/telegram/terms/add", data={"query": " ", "set_name": "s"}, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"]
    r = client.post("/telegram/terms/add", data={"query": '"AI hotline"', "set_name": "s"}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    r = client.get("/telegram")
    assert '"AI hotline"' in r.text and "No stored posts" in r.text
    r = client.post("/telegram/channels/add", data={"channel": "no spaces", "set_name": "s"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    assert "not a Telegram channel handle" in unquote(r.headers["location"])
    r = client.post("/telegram/pull", data={"set_name": "", "since": "soon"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = client.post("/telegram/post", data={"ref": "nonsense"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = client.post("/telegram/digest", data={"set_name": "s", "since": "24h"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/reports/telegram-collector/")
    r = client.post("/telegram/terms/1/remove", follow_redirects=False)
    assert "msg=" in r.headers["location"]


def test_domain_forms_and_profile_page(client):
    r = client.post("/domains/add", data={"domains": "not a domain", "label": ""}, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"]
    r = client.post("/domains/add", data={"domains": "https://www.desk.example/x\nmirror.example", "label": "c"}, follow_redirects=False)
    assert "msg=" in r.headers["location"] and "Added 2" in unquote(r.headers["location"])
    r = client.get("/domains?label=c")
    assert "desk.example" in r.text and "mirror.example" in r.text and "never" in r.text
    r = client.get("/domains/desk.example")
    assert r.status_code == 200 and "Runs: 0" in r.text
    assert client.get("/domains/unknown.example").status_code == 404
    r = client.post("/domains/add-case", data={"kind": "trace", "slug": "nope"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and "no propagation cases" in unquote(r.headers["location"])
    r = client.post("/domains/add-case", data={"kind": "weird", "slug": "x"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = client.post("/domains/report", data={"label": "c"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/reports/domain-intel/")
    r = client.post("/domains/mirror.example/remove", follow_redirects=False)
    assert "msg=" in r.headers["location"]
    assert "mirror.example" not in client.get("/domains?label=c").text


def test_runner_page_forms(client):
    r = client.get("/runner")
    assert "archiver-due" in r.text and "Opsec gate" in r.text and "No runs yet." in r.text
    assert "com.sovereignedge.ttw-run" in r.text and "launchctl bootstrap" in r.text
    r = client.post("/runner/steps/search-index", data={"every": "2h", "enabled": "1", "since": ""}, follow_redirects=False)
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    assert "2h" in client.get("/runner").text
    r = client.post("/runner/steps/search-index", data={"every": "soon", "enabled": "1", "since": ""}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = client.post("/runner/steps/nope", data={"every": "1h", "enabled": "1", "since": ""}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = client.post("/runner/gate", data={"policy": "off"}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    r = client.post("/runner/gate", data={"policy": "x"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = client.post("/runner/run", data={"steps": "search-index", "mode": "named"}, follow_redirects=False)
    assert r.status_code == 303 and "queued" in unquote(r.headers["location"])
    client.app.state.runner._queue.join()
    page = client.get("/runner").text
    assert "run 1" in page and "search-index" in page and "manual" in page
    r = client.post("/runner/run", data={"steps": "", "mode": "named"}, follow_redirects=False)
    assert "err=" in r.headers["location"]


def test_brief_page_and_write(client, tmp_path):
    import sqlite3

    from ttw_core.timeutil import now_iso

    page = client.get("/brief").text
    assert "Signals" in page and "No brief written yet." in page and "Collection health" in page
    assert "bad interval" in client.get("/brief?since=soon").text
    home = client.get("/").text
    assert "signals, last 24h" in home and "collection problems, last 24h" in home

    client.get("/telegram")  # creates the Telegram tables
    now = now_iso()
    db = sqlite3.connect(tmp_path / "data" / "ttw.db")
    db.execute("INSERT INTO telegram_watch_channels(set_name, username, created_at) VALUES ('s', 'examplenewsdesk', ?)", (now,))
    db.execute(
        "INSERT INTO telegram_posts(ref, channel, post_id, text, first_seen_at, last_seen_at) "
        "VALUES ('examplenewsdesk/8', 'examplenewsdesk', 8, 'now <b>this</b>', ?, ?)",
        (now, now),
    )
    db.execute(
        "INSERT INTO telegram_post_edits(ref, seen_at, old_text, new_text) VALUES ('examplenewsdesk/8', ?, 'was that', 'now <b>this</b>')",
        (now,),
    )
    db.commit()
    db.close()
    page = client.get("/brief").text
    assert "1 Telegram post edited in @examplenewsdesk" in page
    assert '<a href="/telegram?channel=examplenewsdesk">examplenewsdesk/8</a>' in page
    assert 'href="https://t.me/examplenewsdesk/8" rel="noreferrer noopener"' in page
    assert "now &lt;b&gt;this&lt;/b&gt;" in page and "<b>this</b>" not in page  # stored text is escaped

    r = client.post("/brief/write", data={"since": "24h"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/reports/brief/")
    assert "1 signal, 0 collection problems" in unquote(r.headers["location"])
    report = client.get(r.headers["location"].split("?")[0])
    assert report.status_code == 200 and "Needs attention" in report.text
    assert "_brief-" in client.get("/brief").text and "No brief written yet." not in client.get("/brief").text
    r = client.post("/brief/write", data={"since": "soon"}, follow_redirects=False)
    assert "err=" in r.headers["location"]


def test_the_app_command_reads_the_repo_env_before_serving(monkeypatch):
    from click.testing import CliRunner
    from ttw_app import cli

    seen = []
    monkeypatch.setattr(cli.envfile, "load_repo_env", lambda: seen.append("env") or [])
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: seen.append("serve"))
    assert CliRunner().invoke(cli.main, ["--no-browser"]).exit_code == 0
    assert seen == ["env", "serve"]


def test_a_link_to_one_telegram_post_shows_it_whatever_its_age(client, tmp_path):
    import sqlite3

    client.get("/telegram")
    db = sqlite3.connect(tmp_path / "data" / "ttw.db")
    db.execute(
        "INSERT INTO telegram_posts(ref, channel, post_id, posted_at, text, first_seen_at, last_seen_at) "
        "VALUES ('examplenewsdesk/8', 'examplenewsdesk', 8, '2025-01-01T00:00:00Z', 'An old post found by search', ?, ?)",
        ("2025-01-01T00:00:00Z", "2025-01-01T00:00:00Z"),
    )
    db.commit()
    db.close()
    assert "An old post found by search" not in client.get("/telegram?channel=examplenewsdesk").text
    page = client.get("/telegram?channel=examplenewsdesk&ref=examplenewsdesk/8").text
    assert "An old post found by search" in page and "Showing the one post" in page
    assert "not a Telegram post reference" in client.get("/telegram?ref=nonsense").text
    # the edits table says what changed when the words did not
    db = sqlite3.connect(tmp_path / "data" / "ttw.db")
    db.execute(
        "INSERT INTO telegram_post_edits(ref, seen_at, old_text, new_text, what, old_links_json, new_links_json) "
        "VALUES ('examplenewsdesk/8', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'same', 'same', 'links', ?, ?)",
        ('[{"url": "https://a.example/1"}]', '[{"url": "https://b.example/2"}]'),
    )
    db.commit()
    db.close()
    page = client.get("/telegram").text
    assert "links: https://a.example/1" in page and "links: https://b.example/2" in page


def test_a_failed_job_leaves_none_of_its_half_done_writes(client):
    from ttw_core import store
    from ttw_core.paths import data_dir

    runner = client.app.state.runner

    def half_done(ctx):
        ctx.conn.execute(
            "INSERT INTO tracked_urls(url, label, created_at) VALUES ('https://half.example/', 'half', '2026-11-05T00:00:00Z')"
        )
        raise RuntimeError("stopped in the middle")

    client.get("/archiver")
    job_id = runner.submit("archiver", "half", half_done, {})
    runner._queue.join()
    conn = store.connect(data_dir() / "ttw.db")
    assert conn.execute("SELECT status FROM app_jobs WHERE id = ?", (job_id,)).fetchone()[0] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM tracked_urls WHERE label = 'half'").fetchone()[0] == 0


def test_a_report_never_makes_the_browser_fetch_an_image(client, tmp_path):
    report = tmp_path / "data" / "reports" / "archiver" / "2026-11-05_quoted.md"
    report.write_text(
        "# Quoted\n\nA post said ![.](https://collector.example/p.png) and <img src=x> and [a link](https://ok.example/).\n",
        encoding="utf-8",
    )
    page = client.get("/reports/archiver/2026-11-05_quoted.md").text
    assert "<img" not in page and "collector.example/p.png" in page  # shown as text, not loaded
    assert '<a href="https://ok.example/">a link</a>' in page


def test_the_dashboard_opens_even_when_the_brief_cannot(client, monkeypatch):
    from ttw_brief.core import Brief

    def broken(self, since="24h"):
        raise RuntimeError("brief is broken")

    monkeypatch.setattr(Brief, "collect", broken)
    r = client.get("/")
    assert r.status_code == 200 and "captures, all tools" in r.text and "signals, last 24h" not in r.text


def test_every_page_says_when_the_toolkit_is_offline(client, monkeypatch):
    # every test run is offline
    page = client.get("/").text
    assert "Offline: TTW_OFFLINE is set" in page
    assert "TTW_OFFLINE is set: a run skips every network step" in client.get("/runner").text
    settings = client.get("/settings").text
    assert "offline</span> TTW_OFFLINE is set" in settings and "shared by every process" in settings
    monkeypatch.delenv("TTW_OFFLINE")
    assert "Offline: TTW_OFFLINE is set" not in client.get("/").text
    assert "online</span>" in client.get("/settings").text
