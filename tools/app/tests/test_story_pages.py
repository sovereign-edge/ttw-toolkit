"""Search and story pages against a temporary data directory. No network."""

from __future__ import annotations

from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

CNN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"


@pytest.fixture
def client(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "reports" / "archiver").mkdir(parents=True)
    (data / "reports" / "archiver" / "2026-09-24_example.md").write_text(
        "# Example\n\n- Run at: 2026-09-24T07:00:00Z\n\nThe ship almost started a war.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TTW_DATA_DIR", str(data))
    from ttw_app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def _seed_tracked(client) -> int:
    """A tracked URL with one imported capture, through the archiver's own API."""
    from ttw_archiver.core import Archiver

    from ttw_core import store
    from ttw_core.paths import data_dir

    conn = store.connect(data_dir() / "ttw.db")
    tracked = Archiver(conn=conn, data_dir=data_dir()).track(CNN, label="cnn-ai-ship")
    conn.close()
    html = (
        b"<html lang='en'><body><article><p>"
        + b"The report was entirely false but it almost started a war with China. " * 10
        + b"</p></article></body></html>"
    )
    r = client.post(
        f"/archiver/{tracked['id']}/import",
        files={"file": ("saved.html", html, "text/html")},
        data={"captured_at": "2026-09-18T17:29:10Z"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    return int(tracked["id"])


def _loc(r) -> str:
    return unquote(r.headers["location"])


def _run_jobs(client) -> None:
    client.app.state.runner._queue.join()


def test_nav_and_empty_pages(client):
    r = client.get("/search")
    assert r.status_code == 200 and "0 documents indexed" in r.text
    assert 'href="/stories"' in r.text and 'href="/search"' in r.text
    r = client.get("/stories")
    assert r.status_code == 200 and "No stories yet." in r.text
    assert client.get("/stories/missing").status_code == 404


def test_search_page_index_job_and_results(client):
    tracked_id = _seed_tracked(client)
    r = client.post("/search/index", follow_redirects=False)
    assert r.status_code == 303 and "Indexing queued" in _loc(r)
    _run_jobs(client)
    r = client.get("/search")
    assert "2 documents indexed" in r.text and "capture 1" in r.text and "report 1" in r.text
    r = client.get("/search", params={"q": "almost started a war"})
    assert r.status_code == 200 and "2 hits" in r.text
    assert f'href="/archiver/{tracked_id}"' in r.text
    assert 'href="/reports/archiver/2026-09-24_example.md"' in r.text
    assert "<strong>almost started a war</strong>" in r.text
    r = client.get("/search", params={"q": "almost started a war", "kind": "report"})
    assert "1 hit for" in r.text and f'href="/archiver/{tracked_id}"' not in r.text
    r = client.get("/search", params={"q": "almost started a war", "tool": "archiver"})
    assert "2 hits" in r.text  # the capture, and the report under reports/archiver
    r = client.get("/search", params={"q": "almost started a war", "tool": "official-watch"})
    assert "No hits." in r.text
    r = client.get("/search", params={"q": "ab"})
    assert r.status_code == 200 and "at least 3 characters" in r.text
    r = client.get("/search", params={"q": "almost", "since": "soon"})
    assert "bad interval" in r.text
    r = client.get("/search", params={"q": '"unbalanced AND ('})
    assert r.status_code == 200 and "Bad FTS5 query" in r.text
    r = client.get("/search", params={"q": "nothing matches this"})
    assert "No hits." in r.text


def test_story_create_link_unlink_and_reports(client):
    tracked_id = _seed_tracked(client)
    r = client.post(
        "/stories/new",
        data={"slug": "ai-ship", "title": "AI ship", "notes": "n"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and _loc(r).startswith("/stories/ai-ship?msg=")
    r = client.post(
        "/stories/new", data={"slug": "ai-ship", "title": "again"}, follow_redirects=False
    )
    assert "err=" in _loc(r) and "already exists" in _loc(r)
    r = client.post("/stories/new", data={"slug": "bad slug", "title": "x"}, follow_redirects=False)
    assert "err=" in _loc(r)
    r = client.get("/stories")
    assert '<a href="/stories/ai-ship">ai-ship</a>' in r.text

    r = client.post(
        "/stories/ai-ship/link",
        data={"kind": "tracked_url", "ref": str(tracked_id), "note": "origin"},
        follow_redirects=False,
    )
    assert "Linked tracked_url" in _loc(r)
    r = client.post(
        "/stories/ai-ship/link",
        data={"kind": "report", "ref": "archiver/2026-09-24_example.md"},
        follow_redirects=False,
    )
    assert "Linked report" in _loc(r)
    r = client.post(
        "/stories/ai-ship/link", data={"kind": "watch_item", "ref": "9"}, follow_redirects=False
    )
    assert "err=No watch_item" in _loc(r)
    r = client.post(
        "/stories/ai-ship/link", data={"kind": "unicorn", "ref": "9"}, follow_redirects=False
    )
    assert "err=Unknown kind" in _loc(r)

    page = client.get("/stories/ai-ship")
    assert page.status_code == 200
    assert "cnn-ai-ship" in page.text and "<strong>tracked_url</strong>" in page.text
    assert "<strong>report</strong>" in page.text and "Example" in page.text
    assert "2026-09-18T17:29:10Z" in page.text and "manual_import" in page.text  # timeline row
    assert f'href="/archiver/{tracked_id}"' in page.text

    r = client.post("/stories/ai-ship/timeline", follow_redirects=False)
    assert r.status_code == 303
    assert _loc(r).startswith("/reports/story/") and "-timeline.md" in _loc(r)
    rep = client.get(_loc(r).split("?")[0])
    assert rep.status_code == 200 and "Story timeline: AI ship" in rep.text
    r = client.post("/stories/ai-ship/report", follow_redirects=False)
    assert _loc(r).startswith("/reports/story/") and "_ai-ship.md" in _loc(r)
    rep = client.get(_loc(r).split("?")[0])
    assert "Story report: AI ship" in rep.text and "Reports linked" in rep.text

    r = client.post(
        "/stories/ai-ship/unlink",
        data={"kind": "report", "ref": "archiver/2026-09-24_example.md"},
        follow_redirects=False,
    )
    assert "Unlinked report" in _loc(r)
    page = client.get("/stories/ai-ship")
    assert (
        "<strong>report</strong>" not in page.text and "<strong>tracked_url</strong>" in page.text
    )
    r = client.post(
        "/stories/ai-ship/unlink", data={"kind": "report", "ref": "x/y.md"}, follow_redirects=False
    )
    assert "was not linked" in _loc(r)
    r = client.post("/stories/missing/timeline", follow_redirects=False)
    assert _loc(r).startswith("/stories?err=")


def test_story_auto_link_job(client):
    tracked_id = _seed_tracked(client)
    client.post(
        "/stories/new", data={"slug": "ai-ship", "title": "AI ship"}, follow_redirects=False
    )
    r = client.post("/stories/ai-ship/auto", data={"urls": "", "terms": ""}, follow_redirects=False)
    assert "err=" in _loc(r)
    r = client.post(
        "/stories/ai-ship/auto",
        data={"urls": CNN + "\n", "terms": "almost started a war\nab\n"},
        follow_redirects=False,
    )
    assert "Auto-link queued" in _loc(r)
    _run_jobs(client)
    from ttw_app.jobs import list_jobs

    from ttw_core import store
    from ttw_core.paths import data_dir

    conn = store.connect(data_dir() / "ttw.db")
    job = list_jobs(conn, tool="story")[0]
    conn.close()
    assert job["status"] == "done", job["error"]
    assert job["result"].startswith("1 linked") and "indexing first" in job["log"]
    assert (
        f"linked tracked_url {tracked_id}" in job["log"] and "note: term 'ab' skipped" in job["log"]
    )
    page = client.get("/stories/ai-ship")
    assert "<strong>tracked_url</strong>" in page.text and 'class="tag warn">auto' in page.text
