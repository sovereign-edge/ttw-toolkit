"""Offline tests for the citation tracer MCP tools against a temp data dir."""

from __future__ import annotations

from pathlib import Path

import pytest
from ttw_mcp import tools

FIXTURES = Path(__file__).resolve().parents[2] / "citation_tracer" / "tests" / "fixtures"
CNN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
PICKUP_A = "https://pickup-a.test/ai-hallucination-almost-started-a-war"
PICKUP_B = "https://pickup-b.test/us-nearly-boarded-chinese-ship-report"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    for var in ("BRAVE_SEARCH_KEY", "GOOGLE_CSE_KEY", "GOOGLE_CSE_CX"):
        monkeypatch.delenv(var, raising=False)
    return d


def test_cite_tools_flow(data_dir):
    assert tools.cite_cases() == "No citation cases."
    assert "No citation case" in tools.cite_show("missing")
    assert "no case" in tools.cite_discover("missing")
    assert "no case" in tools.cite_capture("missing")
    assert "no case" in tools.cite_analyse("missing")
    assert "no case" in tools.cite_graph("missing")
    assert "no case" in tools.cite_report("missing")
    assert "slug" in tools.cite_new("bad slug", "t", CNN)
    out = tools.cite_new(
        "ai-ship-cite", "Who cited CNN", CNN + "\n", import_file=str(FIXTURES / "origin_cnn.html")
    )
    assert out.startswith("Case #1 ai-ship-cite: Who cited CNN")
    assert "origin #1 CNN: capture 1, headline 'US military nearly boarded" in out
    assert "| ai-ship-cite | Who cited CNN | 1 | 0 | 0 | 0 |" in tools.cite_cases()
    # existing archiver captures are reused by cite_capture, so no fetch is needed
    assert tools.archive_import(
        str(FIXTURES / "link_page.html"), PICKUP_A, captured_at="2026-09-19T00:30:00Z"
    ).startswith("[manual_import]")
    assert tools.archive_import(
        str(FIXTURES / "attribution_en.html"), PICKUP_B, captured_at="2026-09-19T08:15:00Z"
    ).startswith("[manual_import]")
    assert tools.cite_add("ai-ship-cite", PICKUP_A, note="hand").startswith(
        "Candidate #1 pickup-a.test (manual)"
    )
    assert "is an origin" in tools.cite_add("ai-ship-cite", CNN)
    out = tools.cite_discover("ai-ship-cite", providers="local,brave", outlinks_depth=0)
    assert "local:" in out and "error: brave: skipped (BRAVE_SEARCH_KEY not set)" in out
    assert "pickup-b.test" in tools.cite_show("ai-ship-cite")  # found by the local provider
    out = tools.cite_capture("ai-ship-cite")
    assert out.startswith("2 captured, 0 refused") and "reused archiver capture" in out
    out = tools.cite_analyse("ai-ship-cite")
    assert out.startswith("Citation edges are confirmed from captured HTML")
    assert "2 analysed: 1 link, 0 headline, 2 attribution, 0 retell; 0 excluded, 0 orphans" in out
    show = tools.cite_show("ai-ship-cite")
    assert (
        "| 1 | pickup-a.test | captured | 1 | attribution,link |" in show
        or "| 1 | pickup-a.test | captured | 1 | link,attribution |" in show
    )
    graph = tools.cite_graph("ai-ship-cite")
    assert "## Generation tree" in graph and "```mermaid" in graph and "Written to" in graph
    assert list((data_dir / "reports" / "citation-tracer").glob("*-edges.csv"))
    rep = tools.cite_report("ai-ship-cite")
    assert (
        rep.startswith("# Citation trace: Who cited CNN")
        and "## Excluded" in rep
        and "Written to" in rep
    )
    assert "Origin #1 CNN" in tools.cite_add_origin(
        "ai-ship-cite", CNN, outlet_aliases="Cable News, CNN Politics"
    )
    assert "no case" in tools.cite_add_origin("missing", CNN)
