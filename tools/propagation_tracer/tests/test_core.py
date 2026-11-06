import csv

import httpx
import pytest
from ttw_trace.core import DISCLAIMER, OriginRefused, Tracer

from ttw_core.testing import html_response

from .conftest import (
    BLOCKED,
    LANGS,
    ORIGIN,
    PICKUP_A,
    PICKUP_B,
    PICKUP_C,
    PICKUP_D,
    PICKUP_E,
    PICKUP_HK,
    PICKUP_TW,
    TERMS,
    fx,
)


def test_new_case_captures_origin_and_extracts_claims(tracer, data_dir):
    case = tracer.new_case(ORIGIN, "ai-ship")
    assert case["slug"] == "ai-ship" and case["origin_lang"] == "en"
    assert case["origin_capture_id"] is not None
    claims = tracer.claims("ai-ship")
    assert len(claims) >= 10 and claims[0]["claim_id"] == 1
    # the origin went through the archiver: tracked, captured under the archiver tool
    cap = tracer.conn.execute(
        "SELECT * FROM captures WHERE id = ?", (case["origin_capture_id"],)
    ).fetchone()
    assert cap["tool"] == "archiver" and cap["status"] == 200
    assert (data_dir / cap["raw_path"]).read_bytes() == fx("origin_cnn.html")
    assert tracer.arch.resolve(ORIGIN)["label"] == "ai-ship"


def test_new_case_is_idempotent_on_slug(tracer):
    a = tracer.new_case(ORIGIN, "ai-ship")
    b = tracer.new_case(ORIGIN, "ai-ship")
    assert a["id"] == b["id"] and a["origin_capture_id"] == b["origin_capture_id"]
    assert tracer.conn.execute("SELECT COUNT(*) FROM trace_cases").fetchone()[0] == 1
    assert tracer.conn.execute("SELECT COUNT(*) FROM archiver_captures").fetchone()[0] == 1
    with pytest.raises(ValueError):
        tracer.new_case("https://other.test/x", "ai-ship")
    rows = tracer.cases()
    assert rows[0]["n_claims"] == len(tracer.claims("ai-ship")) and rows[0]["n_pickups"] == 0


def test_new_case_refused_then_imported(tracer, routes, tmp_path):
    routes[ORIGIN] = html_response(b"<h1>Access Denied</h1>", status=403)
    with pytest.raises(OriginRefused) as exc:
        tracer.new_case(ORIGIN, "ai-ship")
    assert "ttw-trace new" in exc.value.instruction and "--import" in exc.value.instruction
    assert tracer.case("ai-ship")["origin_capture_id"] is None
    saved = tmp_path / "saved.html"
    saved.write_bytes(fx("origin_cnn.html"))
    case = tracer.new_case(ORIGIN, "ai-ship", import_file=saved)
    assert case["origin_capture_id"] is not None and tracer.claims("ai-ship")
    with pytest.raises(LookupError):
        tracer.build_ledger("nope")


def test_new_case_reuses_existing_archiver_text_when_refetch_is_refused(tracer, routes):
    tracer.arch.add(ORIGIN, label="cnn-ai-ship")  # an earlier archiver capture with text
    routes[ORIGIN] = html_response(b"denied", status=403)
    case = tracer.new_case(ORIGIN, "ai-ship")
    assert case["origin_capture_id"] == 1
    assert tracer.arch.resolve(ORIGIN)["label"] == "cnn-ai-ship"  # the archiver's label is kept


def test_search_records_pickups_and_api_captures(tracer, case, data_dir):
    s = tracer.search("ai-ship", TERMS, LANGS, days=7)
    assert s.per_provider == {"gdelt": 7} and s.hits == 7 and s.errors == []
    assert s.new_pickups == 6  # the origin URL itself is not a pickup
    pickups = tracer.pickups("ai-ship")
    assert [p["url"] for p in pickups] == [
        PICKUP_B,
        PICKUP_A,
        PICKUP_C,
        BLOCKED,
        PICKUP_TW,
        PICKUP_HK,
    ]
    by_url = {p["url"]: p for p in pickups}
    assert by_url[PICKUP_TW]["lang"] == "zh-Hant"
    assert by_url[PICKUP_TW]["lang_rule"] == "traditional_chars_in_title"
    assert by_url[PICKUP_HK]["lang_rule"] == "country_tw_hk"
    assert by_url[PICKUP_C]["lang"] == "zh-Hans" and by_url[PICKUP_C]["country"] == "China"
    assert by_url[PICKUP_A]["source_provider"] == "gdelt" and by_url[PICKUP_A]["capture_id"] is None
    # GDELT responses are captures under this tool, raw JSON on disk
    api = tracer.conn.execute(
        "SELECT * FROM captures WHERE tool = 'propagation-tracer' ORDER BY id"
    ).fetchall()
    assert len(api) == 5
    assert all(c["raw_path"].startswith("raw/propagation-tracer/2026/09/23/") for c in api)
    assert (data_dir / api[0]["raw_path"]).read_bytes() == fx("gdelt_artlist.json")
    assert api[0]["note"].startswith("gdelt search:")
    searches = tracer.searches("ai-ship")
    assert len(searches) == 5 and searches[0]["capture_id"] == api[0]["id"]
    assert searches[0]["langs"] == "en,zh,zh-TW" and searches[0]["days"] == 7
    # running the same search again adds no pickups
    s2 = tracer.search("ai-ship", TERMS, LANGS, days=7)
    assert s2.new_pickups == 0 and len(tracer.pickups("ai-ship")) == 6


def test_search_with_no_terms(tracer, case):
    s = tracer.search("ai-ship", [])
    assert s.hits == 0 and s.errors == ["no search terms given"]


def test_capture_is_resumable_and_records_refusals(tracer, case, routes):
    tracer.search("ai-ship", TERMS, LANGS)
    first = tracer.capture("ai-ship", limit=2)
    assert (first.captured, first.refused, first.errors, first.skipped) == (2, 0, 0, 0)
    rest = tracer.capture("ai-ship")
    assert rest.skipped == 2 and rest.captured == 2 and rest.refused == 1 and rest.errors == 1
    assert len(rest.instructions) == 1
    assert "ttw-trace import ai-ship " + BLOCKED in rest.instructions[0]
    again = tracer.capture("ai-ship")
    assert again.skipped == 6 and again.captured == 0
    by_url = {p["url"]: p for p in tracer.pickups("ai-ship")}
    assert by_url[BLOCKED]["capture_status"] == 403 and by_url[BLOCKED]["capture_note"].startswith(
        "refused"
    )
    assert by_url[PICKUP_HK]["capture_note"].startswith("error")
    assert by_url[PICKUP_B]["is_wire"] == 1  # Reuters byline found in the text
    assert by_url[PICKUP_C]["is_wire"] == 1  # 新华社
    assert by_url[PICKUP_A]["is_wire"] == 0
    assert tracer.arch.resolve(PICKUP_A)["label"] == "ai-ship"


def test_import_pickup_for_blocked_site(tracer, case, tmp_path):
    tracer.search("ai-ship", TERMS, LANGS)
    tracer.capture("ai-ship")
    saved = tmp_path / "blocked.html"
    saved.write_bytes(fx("pickup_b.html"))
    p = tracer.import_pickup("ai-ship", BLOCKED, saved)
    assert p["capture_id"] is not None and p["is_wire"] == 1
    cap = tracer.conn.execute("SELECT * FROM captures WHERE id = ?", (p["capture_id"],)).fetchone()
    assert cap["note"] == "manual_import: blocked.html" and cap["text_path"]
    # importing an unknown URL registers it as a manual pickup
    q = tracer.import_pickup("ai-ship", "https://other.test/copy", saved)
    assert q["source_provider"] == "manual" and q["outlet"] == "other.test" and q["lang"] == "en"
    assert len(tracer.pickups("ai-ship")) == 7


def test_add_pickup_by_hand_is_captured_like_a_hit(tracer, case):
    p = tracer.add_pickup("ai-ship", PICKUP_A, first_seen_utc="2026-09-18T20:00:00Z", lang="en")
    assert p["source_provider"] == "manual" and p["outlet"] == "pickup-a.test"
    again = tracer.add_pickup("ai-ship", PICKUP_A, country="United Kingdom")
    assert again["id"] == p["id"] and again["country"] == "United Kingdom"
    assert again["first_seen_utc"] == "2026-09-18T20:00:00Z"
    with pytest.raises(ValueError):
        tracer.add_pickup("ai-ship", ORIGIN)
    s = tracer.capture("ai-ship")
    assert s.captured == 1
    # a later search hit for the same URL keeps the row and does not duplicate it
    tracer.search("ai-ship", TERMS, ["en"])
    rows = [r for r in tracer.pickups("ai-ship") if r["url"] == PICKUP_A]
    assert len(rows) == 1 and rows[0]["source_provider"] == "manual"


def test_build_ledger_counts_and_recurring_additions(tracer, case):
    tracer.search("ai-ship", TERMS, LANGS)
    tracer.capture("ai-ship")
    s = tracer.build_ledger("ai-ship")
    # A, B, C, TW have text; blocked and HK do not. TW serves the same bytes as C, so
    # it is grouped as a duplicate and only C is compared.
    assert s.pickups_compared == 3
    assert s.manual_comparison_required == 1
    assert (s.duplicate_groups, s.duplicates, s.representatives, s.not_relevant) == (1, 1, 3, 0)
    assert s.additions >= 6 and s.omissions >= 4 and s.attribution_changes >= 2
    assert s.quotes_not_in_origin == 1
    assert ("iran", 2) in s.recurring_additions
    assert ("us special operations command pacific", 2) in s.recurring_additions
    rows = tracer.ledger_rows("ai-ship")
    kinds = {r["kind"] for r in rows}
    assert kinds == {
        "addition",
        "omission",
        "attribution_change",
        "quote_not_in_origin",
        "manual_comparison_required",
        "duplicate_of",
    }
    c_id = next(p["id"] for p in tracer.pickups("ai-ship") if p["url"] == PICKUP_C)
    manual = tracer.ledger_rows("ai-ship", pickup_id=c_id)
    assert len(manual) == 1 and "zh-Hans differs from origin en" in manual[0]["detail"]
    # rebuilding replaces rather than appends
    n = len(rows)
    tracer.build_ledger("ai-ship")
    assert len(tracer.ledger_rows("ai-ship")) == n
    assert len(tracer.build_ledger("ai-ship", min_shared_entities=1).recurring_additions) >= 2


def test_timeline_rows_and_files(tracer, case, data_dir):
    tracer.search("ai-ship", TERMS, LANGS)
    tracer.capture("ai-ship")
    rows = tracer.timeline_rows("ai-ship")
    assert [r["first_seen_utc"] for r in rows] == sorted(r["first_seen_utc"] for r in rows)
    assert rows[0]["url"] == PICKUP_B and rows[0]["hour_utc"] == "2026-09-18T18:00Z"
    assert rows[0]["is_wire"] == "yes" and rows[0]["captured"] == "yes"
    state = {r["url"]: r["captured"] for r in rows}
    assert state[BLOCKED] == "refused" and state[PICKUP_HK] == "error"
    md, csv_path = tracer.write_timeline("ai-ship")
    assert (
        md.name == "2026-09-23_ai-ship-timeline.md"
        and csv_path.name == "2026-09-23_ai-ship-timeline.csv"
    )
    assert md.parent == data_dir / "reports" / "propagation-tracer"
    with csv_path.open(encoding="utf-8", newline="") as fh:
        got = list(csv.DictReader(fh))
    assert list(got[0].keys()) == [
        "first_seen_utc",
        "hour_utc",
        "lang",
        "country",
        "outlet",
        "url",
        "is_wire",
        "captured",
        "relevant",
        "dup_group",
        "dup_of",
    ]
    assert [g["url"] for g in got] == [r["url"] for r in rows]
    text = md.read_text(encoding="utf-8")
    assert "## Pickups per hour (UTC)" in text and "| 2026-09-18T18:00Z | 1 |" in text


def test_report_contains_disclaimer_and_sections(tracer, case, data_dir):
    tracer.search("ai-ship", TERMS, LANGS)
    tracer.capture("ai-ship")
    tracer.build_ledger("ai-ship")
    body, params, counts = tracer.report_markdown("ai-ship")
    assert params["note"] == DISCLAIMER and body.startswith(f"**{DISCLAIMER}**")
    assert counts["pickups"] == 6 and counts["captured"] == 4 and counts["refused"] == 1
    assert counts["errors"] == 1 and counts["recurring additions"] >= 2
    for section in (
        "## Origin",
        "## Providers",
        "## Search log",
        "## Mutation ledger",
        "### Recurring additions across pickups",
        "## Refusals and manual imports needed",
        "## Origin claims",
    ):
        assert section in body
    assert "ttw-trace import ai-ship " + BLOCKED in body
    assert "| iran | 2 |" in body
    path = tracer.write_report("ai-ship")
    assert path == data_dir / "reports" / "propagation-tracer" / "2026-09-23_ai-ship.md"
    text = path.read_text(encoding="utf-8")
    assert DISCLAIMER in text.split("\n")[8] or DISCLAIMER in text[:1200]
    assert "—" not in text  # no em dashes in generated output


def test_providers_status_without_keys(tracer):
    assert tracer.providers_status() == [("gdelt", True, "no key needed")]
    default = Tracer(
        conn=tracer.conn, fetcher=tracer.fetcher, data_dir=tracer.data_dir, now=tracer.now()
    )
    names = [(n, ok) for n, ok, _ in default.providers_status()]
    assert names == [("gdelt", True), ("newsapi", False), ("mediacloud", False)]


def test_search_errors_surface_and_do_not_abort(tracer, case, routes):
    from .conftest import gdelt_url

    routes[gdelt_url(TERMS[0], "english")] = httpx.Response(
        200, content=fx("gdelt_error.txt"), headers={"content-type": "text/html"}
    )
    s = tracer.search("ai-ship", TERMS, ["en"])
    assert s.hits == 4 and any("too short" in e for e in s.errors)


def _with_extra_pickups(tracer):
    """Search hits plus the near-duplicate of A and the irrelevant digest, all captured."""
    tracer.search("ai-ship", TERMS, LANGS)
    tracer.add_pickup("ai-ship", PICKUP_D, first_seen_utc="2026-09-19T01:00:00Z", lang="en")
    tracer.add_pickup("ai-ship", PICKUP_E, first_seen_utc="2026-09-22T18:00:00Z", lang="en")
    tracer.capture("ai-ship")
    return {p["url"]: p["id"] for p in tracer.pickups("ai-ship")}


def test_duplicate_grouping_keeps_the_earliest_as_representative(tracer, case):
    ids = _with_extra_pickups(tracer)
    s = tracer.build_ledger("ai-ship")
    # groups: {A, D} (near-copy, a few words changed) and {C, TW} (identical bytes)
    assert s.duplicate_groups == 2 and s.duplicates == 2 and s.representatives == 4
    by_id = {p["id"]: p for p in tracer.pickups("ai-ship")}
    a, d = by_id[ids[PICKUP_A]], by_id[ids[PICKUP_D]]
    assert a["dup_group"] == d["dup_group"] and a["dup_group"] is not None
    assert a["dup_of"] is None and d["dup_of"] == a["id"]  # A was seen first
    assert by_id[ids[PICKUP_TW]]["dup_of"] == ids[PICKUP_C]
    assert by_id[ids[PICKUP_B]]["dup_group"] is None and by_id[ids[PICKUP_B]]["dup_of"] is None
    assert len(a["minhash"]) == 128 * 16 and d["minhash"] != a["minhash"]
    rows = tracer.ledger_rows("ai-ship", pickup_id=d["id"])
    assert len(rows) == 1 and rows[0]["kind"] == "duplicate_of"
    assert f"duplicate of pickup {a['id']} (pickup-a.test)" in rows[0]["detail"]
    sim = float(rows[0]["detail"].split("estimated Jaccard ")[1].split(";")[0])
    assert 0.6 <= sim < 1.0
    # the representative is compared as before
    kinds = {r["kind"] for r in tracer.ledger_rows("ai-ship", pickup_id=a["id"])}
    assert "addition" in kinds and "duplicate_of" not in kinds
    groups = tracer.duplicate_groups("ai-ship")
    assert [g.member_ids for g in groups] == [[a["id"], d["id"]], [ids[PICKUP_C], ids[PICKUP_TW]]]
    assert groups[0].label == "same text carried by 2 outlets" and groups[0].is_wire is False
    assert groups[1].is_wire is True and groups[1].agency == "新华"
    assert groups[1].label == "新华 copy carried by 2 outlets"
    # a stricter threshold splits the near-copy pair but not the identical one
    s2 = tracer.build_ledger("ai-ship", dup_threshold=0.99)
    assert s2.duplicate_groups == 1 and s2.duplicates == 1


def test_relevance_gate_excludes_keyword_coincidences(tracer, case):
    ids = _with_extra_pickups(tracer)
    s = tracer.build_ledger("ai-ship")
    assert s.not_relevant == 1
    rel = {r["url"]: r for r in tracer.relevance("ai-ship")}
    e = rel[PICKUP_E]
    assert e["relevant"] == 0 and e["relevance_shared"] == 2
    assert e["relevance_detail"].startswith("not relevant: fewer than 3 shared entities")
    assert (
        "no anchor" in e["relevance_detail"]
        and "origin outlet cnn not named" in e["relevance_detail"]
    )
    assert "named: artificial intelligence, united states" in e["relevance_detail"]
    a = rel[PICKUP_A]
    assert a["relevant"] == 1 and a["relevance_shared"] >= 6 and a["relevance_score"] >= 0.5
    assert "origin outlet cnn named" in a["relevance_detail"]
    assert rel[PICKUP_B]["relevant"] == 1 and "entirely false" in rel[PICKUP_B]["relevance_detail"]
    # cross-language pickups get numbers for information but are not gated
    assert rel[PICKUP_C]["relevant"] is None and rel[PICKUP_C]["relevance_shared"] >= 3
    assert rel[BLOCKED]["relevant"] is None and rel[BLOCKED]["relevance_shared"] is None
    rows = tracer.ledger_rows("ai-ship", pickup_id=ids[PICKUP_E])
    assert len(rows) == 1 and rows[0]["kind"] == "not_relevant"
    assert rows[0]["detail"] == e["relevance_detail"]
    # excluded pickups contribute nothing to recurring additions
    assert not any(norm in ("brightwater capital", "ohio") for norm, _ in s.recurring_additions)
    # loosening the gate lets the digest through
    s2 = tracer.build_ledger("ai-ship", min_relevance=2, require_anchor=False)
    assert s2.not_relevant == 0
    assert {r["url"]: r["relevant"] for r in tracer.relevance("ai-ship")}[PICKUP_E] == 1
    assert any(
        norm == "ohio"
        for norm, _ in [
            (r["entity_norm"], 1) for r in tracer.ledger_rows("ai-ship", pickup_id=ids[PICKUP_E])
        ]
    )


def test_report_and_timeline_show_exclusions(tracer, case):
    ids = _with_extra_pickups(tracer)
    tracer.build_ledger("ai-ship")
    body, _, counts = tracer.report_markdown("ai-ship")
    assert counts["not relevant"] == 1 and counts["duplicate groups"] == 2
    assert counts["duplicates"] == 2
    excluded = body.index("## Excluded from the ledger")
    assert excluded < body.index("## Mutation ledger") < body.index("### Per-pickup counts")
    section = body[excluded : body.index("## Mutation ledger")]
    assert "### Not relevant" in section and "### Duplicate groups" in section
    assert (
        "| pickup-e.test |" in section and "not relevant: fewer than 3 shared entities" in section
    )
    assert "- Group 1: same text carried by 2 outlets" in section
    assert f"pickup {ids[PICKUP_D]} pickup-d.test (duplicate of {ids[PICKUP_A]}" in section
    assert "- Group 2: 新华 copy carried by 2 outlets" in section
    # excluded pickups have no per-pickup table
    assert f"### Pickup {ids[PICKUP_E]}:" not in body and f"### Pickup {ids[PICKUP_D]}:" not in body
    assert f"### Pickup {ids[PICKUP_A]}:" in body
    assert "| iran | 2 |" in body  # recurring additions still count A and B
    assert "—" not in body
    rows = {r["url"]: r for r in tracer.timeline_rows("ai-ship")}
    assert rows[PICKUP_E]["relevant"] == "no" and rows[PICKUP_A]["relevant"] == "yes"
    assert rows[BLOCKED]["relevant"] == "" and rows[PICKUP_C]["relevant"] == ""
    assert rows[PICKUP_D]["dup_group"] == "1" and rows[PICKUP_D]["dup_of"] == str(ids[PICKUP_A])
    assert rows[PICKUP_A]["dup_group"] == "1" and rows[PICKUP_A]["dup_of"] == ""
    assert rows[PICKUP_B]["dup_group"] == ""
    md, csv_path = tracer.write_timeline("ai-ship")
    with csv_path.open(encoding="utf-8", newline="") as fh:
        got = {g["url"]: g for g in csv.DictReader(fh)}
    assert got[PICKUP_E]["relevant"] == "no" and got[PICKUP_D]["dup_group"] == "1"
    text = md.read_text(encoding="utf-8")
    assert "- not relevant: 1" in text and "- duplicates: 2" in text


def test_a_browser_that_cannot_run_leaves_every_pickup_pending(tracer, case, monkeypatch):
    from ttw_core.browser import BrowserUnavailable

    tracer.search("ai-ship", TERMS, LANGS)
    monkeypatch.setenv("TTW_BROWSER_DISABLED", "1")
    with pytest.raises(BrowserUnavailable, match="TTW_BROWSER_DISABLED"):
        tracer.capture("ai-ship", browser=True)
    # nothing was recorded as a failed capture, so a later run still has all of them to do
    assert all(p["capture_id"] is None for p in tracer.pickups("ai-ship"))
    monkeypatch.delenv("TTW_BROWSER_DISABLED")
    assert tracer.capture("ai-ship", limit=2).captured == 2
