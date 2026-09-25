"""Citation tracer pages against a temporary data directory. No network: the jobs run
against imported fixture pages, and discovery uses the local provider only."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).resolve().parents[2] / "citation_tracer" / "tests" / "fixtures"
CNN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
PICKUP_A = "https://pickup-a.test/ai-hallucination-almost-started-a-war"
PICKUP_B = "https://pickup-b.test/us-nearly-boarded-chinese-ship-report"


@pytest.fixture
def client(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(data))
    for var in ("BRAVE_SEARCH_KEY", "GOOGLE_CSE_KEY", "GOOGLE_CSE_CX"):
        monkeypatch.delenv(var, raising=False)
    from ttw_app.main import create_app

    with TestClient(create_app()) as c:
        yield c


def _loc(r) -> str:
    return unquote(r.headers["location"])


def _run_jobs(client) -> None:
    client.app.state.runner._queue.join()


def _last_job(tool="citation-tracer"):
    from ttw_app.jobs import list_jobs

    from ttw_core import store
    from ttw_core.paths import data_dir

    conn = store.connect(data_dir() / "ttw.db")
    job = list_jobs(conn, tool=tool)[0]
    conn.close()
    return job


def _seed_archiver(url: str, fixture: str, when: str) -> None:
    """Put a fixture page into the archiver so capture reuses it without a fetch."""
    from ttw_archiver.core import Archiver

    from ttw_core import store
    from ttw_core.paths import data_dir

    conn = store.connect(data_dir() / "ttw.db")
    Archiver(conn=conn, data_dir=data_dir()).import_file(FIXTURES / fixture, url, captured_at=when)
    conn.close()


def test_index_and_nav(client):
    r = client.get("/cite")
    assert r.status_code == 200 and "No cases yet." in r.text and 'href="/cite"' in r.text
    assert "gdelt" in r.text and "BRAVE_SEARCH_KEY not set" in r.text
    assert client.get("/cite/missing").status_code == 404
    r = client.post(
        "/cite/new", data={"slug": "", "title": "t", "origins": CNN}, follow_redirects=False
    )
    assert "err=" in _loc(r)
    r = client.post(
        "/cite/new", data={"slug": "x", "title": "t", "origins": "ftp://x"}, follow_redirects=False
    )
    assert "err=Every origin" in _loc(r)


def test_case_flow_with_imported_pages(client):
    # the origin: uploaded as a saved copy, so no fetch happens
    with (FIXTURES / "origin_cnn.html").open("rb") as fh:
        r = client.post(
            "/cite/new",
            data={"slug": "ai-ship-cite", "title": "Who cited CNN", "origins": CNN + "\n"},
            files={"file": ("origin.html", fh, "text/html")},
            follow_redirects=False,
        )
    assert r.status_code == 303 and _loc(r).startswith(
        "/cite/ai-ship-cite?msg=Case creation queued"
    )
    _run_jobs(client)
    job = _last_job()
    assert job["status"] == "done", job["error"]
    assert job["result"] == "1 origins captured" and "origin #1 CNN" in job["log"]
    page = client.get("/cite/ai-ship-cite")
    assert page.status_code == 200 and "US military nearly boarded Chinese ship" in page.text
    assert "2026-09-18T16:55:50Z" in page.text and "No candidates yet" in page.text

    # candidates: one by hand plus one imported; the other is seeded in the archiver
    _seed_archiver(PICKUP_A, "link_page.html", "2026-09-19T00:30:00Z")
    r = client.post(
        "/cite/ai-ship-cite/add", data={"url": PICKUP_A, "note": "seen"}, follow_redirects=False
    )
    assert "Candidate #1 pickup-a.test added" in _loc(r)
    r = client.post("/cite/ai-ship-cite/add", data={"url": CNN}, follow_redirects=False)
    assert "err=that URL is an origin" in _loc(r)
    with (FIXTURES / "attribution_en.html").open("rb") as fh:
        r = client.post(
            "/cite/ai-ship-cite/import",
            data={"url": PICKUP_B},
            files={"file": ("b.html", fh, "text/html")},
            follow_redirects=False,
        )
    assert "Imported copy of" in _loc(r)
    r = client.post("/cite/ai-ship-cite/origin", data={"url": "nope"}, follow_redirects=False)
    assert "err=" in _loc(r)

    r = client.post(
        "/cite/ai-ship-cite/discover",
        data={"days": 14, "langs": "en", "providers": ["local"], "outlinks_depth": 0},
        follow_redirects=False,
    )
    assert "Discovery queued" in _loc(r)
    r = client.post(
        "/cite/ai-ship-cite/discover", data={"outlinks_depth": 0}, follow_redirects=False
    )
    assert "err=Pick at least one provider" in _loc(r)
    r = client.post("/cite/ai-ship-cite/capture", follow_redirects=False)
    assert "Capture queued" in _loc(r)
    r = client.post("/cite/ai-ship-cite/analyse", data={"min_relevance": 3}, follow_redirects=False)
    assert "Analysis queued" in _loc(r)
    _run_jobs(client)
    job = _last_job()
    assert job["status"] == "done", job["error"]
    assert job["result"].startswith("2 analysed: 1 link, 0 headline, 2 attribution")

    page = client.get("/cite/ai-ship-cite")
    assert page.status_code == 200
    assert (
        "<strong>pickup-a.test</strong>" in page.text
        and "<strong>pickup-b.test</strong>" in page.text
    )
    assert 'class="tag">gen 1</span>' in page.text and 'class="tag ok" title="href' in page.text
    assert "according to CNN" in page.text and 'href="/archiver/' in page.text
    assert "Search log (last" in page.text and "scan tracked_urls" in page.text
    assert "Excluded" not in page.text.split("Candidates (")[1]

    r = client.post("/cite/ai-ship-cite/graph", follow_redirects=False)
    assert _loc(r).startswith("/reports/citation-tracer/") and "-graph.md" in _loc(r)
    rep = client.get(_loc(r).split("?")[0])
    assert rep.status_code == 200 and "Citation graph: Who cited CNN" in rep.text
    r = client.post("/cite/ai-ship-cite/report", follow_redirects=False)
    assert _loc(r).startswith("/reports/citation-tracer/2026-") or "_ai-ship-cite.md" in _loc(r)
    rep = client.get(_loc(r).split("?")[0])
    assert (
        "Citation trace: Who cited CNN" in rep.text and "Citation edges are confirmed" in rep.text
    )
    r = client.post("/cite/missing/graph", follow_redirects=False)
    assert _loc(r).startswith("/cite?err=")
    index = client.get("/cite")
    assert '<a href="/cite/ai-ship-cite">ai-ship-cite</a>' in index.text
