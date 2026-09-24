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
    assert by_url[PICKUP_TW]["lang"] == "zh-TW"
    assert by_url[PICKUP_TW]["lang_rule"] == "traditional_chars_in_title"
    assert by_url[PICKUP_HK]["lang_rule"] == "country_tw_hk"
    assert by_url[PICKUP_C]["lang"] == "zh" and by_url[PICKUP_C]["country"] == "China"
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
    assert s.pickups_compared == 4  # A, B, C, TW have text; blocked and HK do not
    assert s.manual_comparison_required == 2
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
    }
    c_id = next(p["id"] for p in tracer.pickups("ai-ship") if p["url"] == PICKUP_C)
    manual = tracer.ledger_rows("ai-ship", pickup_id=c_id)
    assert len(manual) == 1 and "zh differs from origin en" in manual[0]["detail"]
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
