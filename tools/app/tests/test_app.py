"""Smoke tests for the web app against a temporary data directory. No network."""

from __future__ import annotations

from pathlib import Path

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
