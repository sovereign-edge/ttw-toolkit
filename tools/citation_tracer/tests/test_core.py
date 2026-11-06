"""CitationTracer end to end against a temp data directory and a mock fetcher."""

from __future__ import annotations

import json

import httpx
import pytest
from ttw_cite.core import CitationTracer, OriginRefused
from ttw_cite.providers.gdelt import GdeltProvider, queries_for
from ttw_cite.providers.local import LocalProvider
from ttw_story.stories import Stories
from ttw_trace.providers.gdelt import build_query, build_url

from ttw_core import store
from ttw_core.testing import FakeSleep, html_response, json_response, make_fetcher

from .conftest import GIZMODO, HEADLINE, NOW, ORIGIN, fx, origin_info

PICKUP_A = "https://pickup-a.test/ai-hallucination-almost-started-a-war"
PICKUP_B = "https://pickup-b.test/us-nearly-boarded-chinese-ship-report"
ZH = "https://zh.test/news/ai-ship"
BRIEF = "https://brief.test/morning"
RETELL = "https://retell.test/how-a-chatbot-nearly-started-a-war"
COINCIDENCE = "https://coincidence.test/evening-ai-digest"
SECONDHAND = "https://secondhand.test/reaction"
SYNDICATED = "https://syndicated.test/us-nearly-boarded-chinese-ship"
BLOCKED = "https://blocked.test/story"
EXPLAINER = "https://explainer.test/chatbot-near-miss"
ROBOTS = b"User-agent: *\nDisallow: /private/\n"


@pytest.fixture
def routes():
    o = origin_info()
    qs = queries_for(o)
    r = {
        ORIGIN: html_response(fx("origin_cnn.html")),
        GIZMODO: html_response(fx("origin_gizmodo.html")),
        PICKUP_A: html_response(fx("link_page.html")),
        PICKUP_B: html_response(fx("attribution_en.html")),
        ZH: html_response(fx("attribution_zh.html")),
        BRIEF: html_response(fx("headline_page.html")),
        RETELL: html_response(fx("retell.html")),
        COINCIDENCE: html_response(fx("coincidence.html")),
        SECONDHAND: html_response(fx("secondhand.html")),
        SYNDICATED: html_response(fx("syndicated.html")),
        EXPLAINER: html_response(fx("cites_gizmodo.html")),
        BLOCKED: html_response(b"<h1>Access Denied</h1>", status=403),
        build_url(build_query(qs[0], "english"), 14): json_response(fx("gdelt_artlist.json")),
        build_url(build_query(qs[1], "english"), 14): json_response(b'{"articles": []}'),
    }
    for url in list(r):
        host = httpx.URL(url).host
        r[f"https://{host}/robots.txt"] = httpx.Response(200, content=ROBOTS)
    return r


@pytest.fixture
def tracer(data_dir, routes):
    sleep = FakeSleep()
    fetcher = make_fetcher(routes, sleep=sleep, now=lambda: NOW)
    conn = store.connect(data_dir / "ttw.db")
    t = CitationTracer(
        conn=conn,
        fetcher=fetcher,
        data_dir=data_dir,
        now=NOW,
        providers=[GdeltProvider(fetcher, sleep=sleep), LocalProvider(conn, data_dir)],
    )
    yield t
    conn.close()


def _ids(rows) -> dict[str, int]:
    return {r["url"]: r["id"] for r in rows}


def test_new_case_captures_origin_and_extracts_metadata(tracer):
    case = tracer.new_case("ai-ship-cite", "Who cited CNN", [ORIGIN])
    assert case["slug"] == "ai-ship-cite" and case["title"] == "Who cited CNN"
    origins = tracer.origins("ai-ship-cite")
    assert len(origins) == 1
    o = origins[0]
    assert o["outlet"] == "CNN" and o["headline"] == HEADLINE
    assert o["published_at"] == "2026-09-18T16:55:50Z" and o["capture_id"] and o["tracked_id"]
    assert (
        o["url_norm"]
        == "https://cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
    )
    # idempotent: same slug and origin again does not re-capture
    n_caps = tracer.conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
    tracer.new_case("ai-ship-cite", "Who cited CNN", [ORIGIN + "?utm_source=x"])
    assert tracer.conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0] == n_caps
    assert len(tracer.origins("ai-ship-cite")) == 1
    assert tracer.cases()[0]["n_origins"] == 1
    with pytest.raises(ValueError):
        tracer.new_case("bad slug", "t", [ORIGIN])
    with pytest.raises(ValueError):
        tracer.new_case("x", "", [ORIGIN])
    with pytest.raises(ValueError):
        tracer.new_case("x", "t", [])
    with pytest.raises(ValueError):
        tracer.new_case("x", "t", ["ftp://x"])
    with pytest.raises(LookupError):
        tracer.origins("missing")


def test_origin_refused_then_imported(tracer, tmp_path):
    with pytest.raises(OriginRefused) as info:
        tracer.new_case("blocked", "Blocked origin", [BLOCKED])
    assert "ttw-cite new blocked" in info.value.instruction
    assert tracer.case("blocked") is not None
    o = tracer.origins("blocked")[0]
    assert o["capture_id"] is None and o["outlet"] == "blocked.test"
    saved = tmp_path / "saved.html"
    saved.write_bytes(fx("origin_cnn.html"))
    tracer.new_case("blocked", "Blocked origin", [BLOCKED], import_file=saved)
    o = tracer.origins("blocked")[0]
    assert o["capture_id"] is not None and o["headline"] == HEADLINE


def test_add_origin_aliases_and_candidate_promotion(tracer):
    tracer.new_case("c", "t", [ORIGIN])
    tracer.add_candidate("c", GIZMODO, note="seen on Bluesky")
    assert len(tracer.candidates("c")) == 1
    o = tracer.add_origin("c", GIZMODO, outlet_aliases=["Giz", "Gizmodo Daily"])
    assert json.loads(o["outlet_aliases"]) == ["Giz", "Gizmodo Daily"]
    assert tracer.candidates("c") == []  # promoted to origin
    o = tracer.add_origin("c", GIZMODO, outlet_aliases=["Giz", "GZ"])
    assert json.loads(o["outlet_aliases"]) == ["Giz", "Gizmodo Daily", "GZ"]
    with pytest.raises(ValueError):
        tracer.add_candidate("c", ORIGIN)
    with pytest.raises(ValueError):  # the same article under another subdomain or query
        tracer.add_candidate("c", ORIGIN.replace("www.", "edition.") + "?cid=ios_app")
    with pytest.raises(ValueError):
        tracer.add_candidate("c", "not a url")
    k = tracer.add_candidate("c", PICKUP_A, note="hand")
    assert k["source_provider"] == "manual" and k["discovery_query"] == "hand"
    k2 = tracer.add_candidate("c", PICKUP_A + "/?utm_source=z", note="again")
    assert k2["id"] == k["id"] and k2["note"] == "again"


def test_full_flow_single_origin(tracer, data_dir):
    tracer.new_case("ai-ship-cite", "Who cited CNN", [ORIGIN])
    Stories(conn=tracer.conn, data_dir=data_dir, now=NOW).new("ai-ship-cite", "AI ship story")
    s = tracer.discover("ai-ship-cite", days=14, providers=["gdelt", "local", "brave", "nope"])
    assert s.per_provider["gdelt"] == 4 and s.per_provider["local"] == 0
    assert s.per_provider["outlinks"] == 0  # nothing confirmed yet
    assert s.new == 3  # the origin itself is never a candidate
    assert any("unknown provider 'nope'" in e for e in s.errors)
    assert any("brave" in e and "skipped" in e for e in s.errors)
    assert s.searches >= 2
    searches = tracer.searches("ai-ship-cite")
    assert [x["provider"] for x in searches[:2]] == ["gdelt", "gdelt"]
    assert searches[0]["hits"] == 4 and searches[0]["capture_id"] is not None
    for url in (ZH, BRIEF, RETELL, SECONDHAND, SYNDICATED, BLOCKED, EXPLAINER):
        tracer.add_candidate("ai-ship-cite", url)
    # gizmodo is a candidate found by hand; the explainer attributes to it
    tracer.add_candidate("ai-ship-cite", GIZMODO)
    cap = tracer.capture("ai-ship-cite", limit=2)
    assert cap.captured == 2 and cap.skipped == 0
    cap = tracer.capture("ai-ship-cite")
    assert cap.captured == 8 and cap.refused == 1 and cap.errors == 0 and cap.skipped == 2
    assert any("ttw-cite import ai-ship-cite " + BLOCKED in i for i in cap.instructions)
    by_url = {k["url"]: k for k in tracer.candidates("ai-ship-cite")}
    assert by_url[BLOCKED]["status"] == "refused"
    assert all(k["status"] == "captured" for u, k in by_url.items() if u != BLOCKED)

    a = tracer.analyse("ai-ship-cite")
    assert a.analysed == 10
    assert a.linked == 3  # link page, secondhand (to pickup-a), gizmodo (to the origin)
    assert a.headline == 1 and a.attributed >= 4 and a.retold == 1
    assert a.excluded == 1 and a.orphans == 0 and a.duplicate_groups == 1
    assert a.max_generation == 2
    assert a.story_slug == "ai-ship-cite" and a.story_links == 1 + 9

    by_url = {k["url"]: k for k in tracer.candidates("ai-ship-cite")}
    assert by_url[PICKUP_A]["generation"] == 1 and "link" in by_url[PICKUP_A]["kinds"]
    assert by_url[PICKUP_B]["generation"] == 1 and by_url[PICKUP_B]["kinds"] == "attribution"
    assert by_url[ZH]["generation"] == 1 and by_url[ZH]["kinds"] == "attribution"
    assert by_url[BRIEF]["generation"] == 1 and by_url[BRIEF]["kinds"] == "headline"
    assert by_url[RETELL]["generation"] == 1 and by_url[RETELL]["kinds"] == "retell"
    assert by_url[RETELL]["relevant"] == 1
    assert by_url[SECONDHAND]["generation"] == 2 and by_url[SECONDHAND]["kinds"] == "link"
    assert by_url[GIZMODO]["generation"] == 1 and set(by_url[GIZMODO]["kinds"].split(",")) == {
        "link",
        "attribution",
    }
    assert by_url[EXPLAINER]["generation"] == 2 and by_url[EXPLAINER]["kinds"] == "attribution"
    assert by_url[COINCIDENCE]["status"] == "excluded" and by_url[COINCIDENCE]["generation"] is None
    assert by_url[COINCIDENCE]["exclude_reason"].startswith("keyword coincidence")
    assert by_url[SYNDICATED]["dup_of"] == by_url[PICKUP_B]["id"]
    assert by_url[SYNDICATED]["dup_group"] == by_url[PICKUP_B]["dup_group"] == 1
    assert by_url[SYNDICATED]["generation"] == 1 and by_url[SYNDICATED]["kinds"] == "attribution"
    assert by_url[BLOCKED]["status"] == "refused" and by_url[BLOCKED]["generation"] is None
    assert all(k["minhash"] for u, k in by_url.items() if u != BLOCKED)
    groups = tracer.duplicate_groups("ai-ship-cite")
    assert len(groups) == 1 and groups[0].label == "same text carried by 2 outlets"
    edges = tracer.edges("ai-ship-cite")
    e = next(e for e in edges if e["candidate_id"] == by_url[SYNDICATED]["id"])
    assert e["evidence"].startswith("inherited from duplicate representative")
    e = next(e for e in edges if e["candidate_id"] == by_url[SECONDHAND]["id"])
    assert e["target_kind"] == "candidate" and e["target_id"] == by_url[PICKUP_A]["id"]
    assert "ref=secondhand" in e["evidence"]
    e = next(e for e in edges if e["candidate_id"] == by_url[EXPLAINER]["id"])
    assert e["target_kind"] == "candidate" and e["target_id"] == by_url[GIZMODO]["id"]
    gens = tracer.generations("ai-ship-cite")
    assert sorted(gens) == [1, 2] and len(gens[2]) == 2
    assert all(k["generation"] == 1 for k in gens[1])

    # story links: origin plus every confirmed citer, source auto
    links = Stories(conn=tracer.conn, data_dir=data_dir, now=NOW).links("ai-ship-cite")
    assert len(links) == 10 and all(x["source"] == "auto" for x in links)
    assert any(x["note"] == "citation-tracer origin" for x in links)
    # analyse is deterministic and replaces its previous result
    a2 = tracer.analyse("ai-ship-cite")
    assert a2.story_links == 0 and len(tracer.edges("ai-ship-cite")) == len(edges)

    # a second discover round follows the confirmed citers' outbound links
    s2 = tracer.discover("ai-ship-cite", providers=["local"], outlinks_depth=1)
    assert s2.per_provider["outlinks"] >= 1
    assert s2.per_provider["local"] >= 1  # the pickups now sit in the archiver as tracked URLs
    assert s2.new == 0  # everything those links point at is already known
    outlinks = [x for x in tracer.searches("ai-ship-cite") if x["provider"] == "outlinks"]
    assert outlinks and all(x["query"].startswith("outlinks of candidate") for x in outlinks)

    md = tracer.graph_markdown("ai-ship-cite")
    assert md.startswith("**Citation edges are confirmed from captured HTML")
    assert "## Generation tree" in md and "**CNN** | gen 0 | 2026-09-18T16:55:50Z" in md
    assert "- **pickup-a.test** | gen 1 |" in md and "    - **secondhand.test** | gen 2 |" in md
    assert "same text carried by 2 outlets" in md
    assert (
        "```mermaid" in md and "graph LR" in md and f"C{by_url[PICKUP_A]['id']} -->|link| O1" in md
    )
    md_path, csv_path = tracer.write_graph("ai-ship-cite")
    assert (
        md_path.name == "2026-09-24_ai-ship-cite-graph.md"
        and csv_path.name == "2026-09-24_ai-ship-cite-edges.csv"
    )
    rows = csv_path.read_text(encoding="utf-8").splitlines()
    assert rows[0].startswith("candidate_id,candidate_url,candidate_outlet,generation,target_kind")
    assert len(rows) == 1 + len(edges)
    body, params, counts = tracer.report_markdown("ai-ship-cite")
    assert counts["confirmed by link"] == 3 and counts["confirmed by retell"] == 1
    assert counts["excluded"] == 1 and counts["refused"] == 1 and counts["max generation"] == 2
    assert "## Excluded" in body and "keyword coincidence" in body
    assert "## Refusals and errors" in body and "ttw-cite import ai-ship-cite" in body
    assert "never scraped" in body and "Story `ai-ship-cite` exists" in body
    path = tracer.write_report("ai-ship-cite")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Citation trace: Who cited CNN") and "confirmed by attribution" in text
    assert chr(0x2014) not in text and chr(0x2014) not in md
    assert tracer.cases()[0]["n_confirmed"] == 9 and tracer.cases()[0]["max_generation"] == 2


def test_import_candidate_and_capture_reuse(tracer, tmp_path):
    tracer.new_case("c", "t", [ORIGIN])
    tracer.add_candidate("c", BLOCKED)
    cap = tracer.capture("c")
    assert cap.refused == 1
    saved = tmp_path / "blocked.html"
    saved.write_bytes(fx("attribution_en.html"))
    k = tracer.import_candidate("c", BLOCKED, saved)
    assert k["status"] == "captured" and k["capture_id"]
    a = tracer.analyse("c")
    assert a.attributed == 1 and a.excluded == 0
    # a URL the archiver already holds with text is reused, not fetched again
    tracer.add_candidate("c", PICKUP_A)
    n = tracer.conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
    tracer.capture("c")
    assert tracer.conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0] == n + 1
    tracer.conn.execute("UPDATE cite_candidates SET status = 'found', capture_id = NULL")
    tracer.conn.commit()
    cap = tracer.capture("c")
    assert cap.captured == 2 and all(
        i.startswith("reused archiver capture") for i in cap.instructions
    )
    assert tracer.conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0] == n + 1


def test_multi_origin_edges_split_between_origins(tracer):
    tracer.new_case("multi", "Two origins", [ORIGIN, GIZMODO])
    origins = tracer.origins("multi")
    assert [o["outlet"] for o in origins] == ["CNN", "Gizmodo"]
    for url in (PICKUP_A, EXPLAINER, SECONDHAND):
        tracer.add_candidate("multi", url)
    tracer.capture("multi")
    a = tracer.analyse("multi")
    assert a.max_generation == 2 and a.orphans == 0
    by_url = {k["url"]: k for k in tracer.candidates("multi")}
    edges = tracer.edges("multi")
    cnn_id = origins[0]["id"]
    giz_id = origins[1]["id"]
    targets = {(e["candidate_id"], e["target_kind"], e["target_id"]) for e in edges}
    # pickup-a links to CNN only; the explainer attributes to Gizmodo only: generation 1 of each
    assert (by_url[PICKUP_A]["id"], "origin", cnn_id) in targets
    assert (by_url[PICKUP_A]["id"], "origin", giz_id) not in targets
    assert (by_url[EXPLAINER]["id"], "origin", giz_id) in targets
    assert (by_url[EXPLAINER]["id"], "origin", cnn_id) not in targets
    assert by_url[EXPLAINER]["generation"] == 1 and by_url[PICKUP_A]["generation"] == 1
    assert by_url[SECONDHAND]["generation"] == 2
    md = tracer.graph_markdown("multi")
    assert "**Gizmodo** | gen 0" in md and "**CNN** | gen 0" in md
    giz_block = md.split("**Gizmodo** | gen 0")[1]
    assert "explainer.test" in giz_block.split("## Edges")[0]


def test_discover_without_origin_text_reports_error(tracer):
    with pytest.raises(OriginRefused):
        tracer.new_case("b", "t", [BLOCKED])
    s = tracer.discover("b", providers=["local"], outlinks_depth=0)
    assert any("no origin has captured text" in e for e in s.errors)
    with pytest.raises(LookupError):
        tracer.analyse("nope")
    assert tracer.providers_status()[0][0] == "gdelt"


def test_a_browser_that_cannot_run_leaves_every_candidate_found(tracer, monkeypatch):
    from ttw_core.browser import BrowserUnavailable

    tracer.new_case("c", "t", [ORIGIN])
    tracer.add_candidate("c", GIZMODO)
    monkeypatch.setenv("TTW_BROWSER_DISABLED", "1")
    with pytest.raises(BrowserUnavailable):
        tracer.capture("c", browser=True)
    assert [k["status"] for k in tracer.candidates("c")] == ["found"]
