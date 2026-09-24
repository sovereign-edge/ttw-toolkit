import re
from datetime import timedelta

import httpx
import pytest
from ttw_watch import core

from ttw_core.testing import html_response

from .conftest import EN, EN_INDEX, NOW, WH, ZH, ZH_INDEX, fx

ZH_0923 = f"{ZH}/fyrbt/jzhsl/202609/t20260923_12029529.shtml"


def test_run_captures_new_items_and_is_idempotent(watch, data_dir):
    s = watch.run(force=True)
    assert len(s.new_items) == 2 + 3 + 2
    assert sorted(s.sources_run) == ["mfa-en", "mfa-zh", "missing-index", "wh-briefings"]
    assert s.failures == [("missing-index", "HTTP 404")]
    zh = watch.items(source="mfa-zh")
    assert [r["published_at"] for r in zh] == ["2026-09-22T00:00:00Z", "2026-09-21T00:00:00Z"]
    assert all(
        r["status"] == "captured" and r["lang"] == "zh" and r["pair_key"] == "mfa" for r in zh
    )
    assert all(r["first_seen_at"] == "2026-09-24T06:00:00Z" for r in zh)
    cap = watch.conn.execute(
        "SELECT * FROM captures WHERE id = ?", (zh[0]["capture_id"],)
    ).fetchone()
    assert (
        cap["tool"] == "official-watch"
        and cap["status"] == 200
        and cap["captured_at"].endswith("Z")
    )
    assert cap["raw_path"].startswith("raw/official-watch/2026/09/24/") and len(cap["sha256"]) == 64
    assert (data_dir / cap["raw_path"]).read_bytes() == fx("mfa_zh_0922.html")
    assert "人工智能" not in (data_dir / cap["text_path"]).read_text()
    assert '"content-type"' in cap["headers_json"]
    wh = watch.items(source="wh-briefings")
    assert wh[0]["published_at"] == "2026-09-22T18:07:04Z"
    # verification flipped for sources that produced items, not for the 404
    src = {x.name: x for x in watch.sources()}
    assert (
        src["mfa-zh"].verified
        and src["wh-briefings"].verified
        and not src["missing-index"].verified
    )
    assert src["missing-index"].last_status == 404 and src["missing-index"].last_error == "HTTP 404"
    assert src["disabled-source"].last_run_at is None
    # second run: nothing new, no duplicate rows, same failure reported again
    s2 = watch.run(force=True)
    assert s2.new_items == [] and s2.alerts == [] and s2.failures == [("missing-index", "HTTP 404")]
    assert watch.conn.execute("SELECT COUNT(*) FROM watch_items").fetchone()[0] == 7
    # index captured once (content unchanged), each item once
    n_index = watch.conn.execute(
        "SELECT COUNT(*) FROM captures WHERE tool='official-watch' AND requested_url=?", (ZH_INDEX,)
    ).fetchone()[0]
    assert n_index == 1


def test_new_item_detected_after_index_changes(watch, routes):
    watch.run(force=True)
    routes[ZH_INDEX] = html_response(fx("mfa_zh_index_v2.html"))
    s = watch.run(force=True)
    urls = [r["url"] for r in s.new_items]
    assert ZH_0923 in urls and f"{ZH}/fyrbt/jzhsl/202609/t20260918_12025801.shtml" in urls
    assert len(s.new_items) == 2
    assert (
        watch.conn.execute("SELECT COUNT(*) FROM watch_items WHERE source='mfa-zh'").fetchone()[0]
        == 4
    )


def test_run_respects_interval_unless_forced(watch):
    s = watch.run()
    assert len(s.sources_run) == 4 and s.skipped_not_due == []
    s2 = watch.run()
    assert s2.sources_run == [] and sorted(s2.skipped_not_due) == [
        "mfa-en",
        "mfa-zh",
        "missing-index",
        "wh-briefings",
    ]
    watch._now = NOW + timedelta(minutes=31)
    s3 = watch.run()
    assert sorted(s3.sources_run) == [
        "mfa-en",
        "mfa-zh",
        "missing-index",
    ] and s3.skipped_not_due == ["wh-briefings"]
    with pytest.raises(LookupError):
        watch.run(["nope"])
    s4 = watch.run(["wh-briefings"], force=True)
    assert s4.sources_run == ["wh-briefings"]


def test_alerts_match_zh_and_en_with_lang_filter(watch, routes):
    watch.add_alert("人工智能", "zh")
    watch.add_alert("热线", "zh")
    watch.add_alert("not aware", "en")
    watch.add_alert("/hot\\s?line/", "en")
    watch.add_alert("vessel", "zh")  # wrong language on purpose: must not fire on the en text
    watch.add_alert("notification mechanism")  # any
    assert watch.add_alert("not aware", "en")["id"] == 3  # idempotent
    assert len(watch.alerts()) == 6
    routes[ZH_INDEX] = html_response(fx("mfa_zh_index_v2.html"))
    s = watch.run(force=True)
    hits = {(a["pattern"], a["url"]): a["sentence"] for a in s.alerts}
    assert (
        hits[("人工智能", ZH_0923)]
        == "郭嘉昆：我们注意到有关报道。中方敦促美方停止利用人工智能制造虚假情报，切实尊重中国船只的合法权益。"
        or "人工智能" in hits[("人工智能", ZH_0923)]
    )
    assert hits[("热线", ZH_0923)] == "双方已通过热线保持沟通。"
    en_url = f"{EN}/eng/xw/fyrbt/lxjzh/202609/t20260921_12027763.html"
    assert (
        hits[("not aware", en_url)]
        == "Guo Jiakun: We are not aware of the specifics you mentioned."
    )
    assert "hot line" in hits[("/hot\\s?line/", en_url)]
    assert ("vessel", en_url) not in hits
    wh_url = f"{WH}/briefings-statements/2026/09/fact-sheet-notification-mechanism/"
    assert hits[("notification mechanism", wh_url)].startswith(
        "Fact Sheet: President Trump Establishes"
    )
    assert "hotline" in hits[("/hot\\s?line/", wh_url)]  # the regex also matches the one-word form
    assert len(s.alerts) == 6
    # idempotent: a second run creates no duplicate alert rows
    assert watch.run(force=True).alerts == []
    assert watch.conn.execute("SELECT COUNT(*) FROM watch_alerts").fetchone()[0] == 6
    recent = watch.alert_hits(since_seconds=3600)
    assert len(recent) == 6 and recent[0]["title"] and recent[0]["pattern"]
    watch.remove_alert(1)
    assert watch.conn.execute("SELECT COUNT(*) FROM watch_alerts").fetchone()[0] == 5
    with pytest.raises(re.error):
        watch.add_alert("/(unclosed/", "en")


def test_pair_check_reports_edition_gaps(watch, routes):
    watch.run(force=True)
    pr = watch.pair_check("mfa")
    assert pr.langs == ["en", "zh"] and pr.gaps == [] and pr.pending == []
    assert pr.matched == 4 and pr.skipped_outside_overlap == 1  # en 09-17 is older than any zh item
    assert pr.overlap_start == "2026-09-21"
    routes[ZH_INDEX] = html_response(fx("mfa_zh_index_v2.html"))
    watch.run(force=True)
    pr = watch.pair_check("mfa")
    assert pr.overlap_start == "2026-09-18"
    assert [(g.item["url"], g.missing_in_lang) for g in pr.gaps] == [
        (f"{ZH}/fyrbt/jzhsl/202609/t20260918_12025801.shtml", "en")
    ]
    assert "no en item of type 'regular' dated 2026-09-18" in pr.gaps[0].reason
    assert [g.item["url"] for g in pr.pending] == [ZH_0923]
    assert "24h window still open" in pr.pending[0].reason
    # 25 hours later the pending item becomes a confirmed gap
    watch._now = NOW + timedelta(hours=25)
    pr = watch.pair_check("mfa")
    assert {g.item["url"] for g in pr.gaps} == {
        ZH_0923,
        f"{ZH}/fyrbt/jzhsl/202609/t20260918_12025801.shtml",
    }
    assert pr.pending == []
    assert watch.pairs() == ["mfa"]
    assert watch.pair_check("nope").langs == []


def test_404_and_refusal_are_reported_not_silent(watch, routes):
    routes[f"{EN}/robots.txt"] = httpx.Response(200, content=b"User-agent: *\nDisallow: /\n")
    routes[ZH_INDEX] = html_response(b"<h1>Access Denied</h1>", status=403)
    s = watch.run(force=True)
    f = dict(s.failures)
    assert f["missing-index"] == "HTTP 404"
    assert f["mfa-zh"].startswith("HTTP 403")
    assert f["mfa-en"].startswith("refused: robots.txt")
    assert len(s.new_items) == 2  # only the feed worked
    src = {x.name: x for x in watch.sources()}
    assert src["mfa-zh"].last_status == 403 and not src["mfa-zh"].verified
    assert src["mfa-en"].last_status is None and "robots" in src["mfa-en"].last_error
    # the 403 response is kept as evidence; the robots refusal made no request so has none
    caps = watch.conn.execute(
        "SELECT requested_url, status, note FROM captures WHERE tool='official-watch'"
    ).fetchall()
    assert any(c["requested_url"] == ZH_INDEX and c["status"] == 403 for c in caps)
    assert not any(c["requested_url"] == EN_INDEX for c in caps)
    rows = watch.failures(since_seconds=3600)
    assert {(r["source"], r["error"]) for r in rows} == {
        ("missing-index", "HTTP 404"),
        ("mfa-zh", "HTTP 403: site returned 403 Forbidden to automated fetch"),
        ("mfa-en", "refused: robots.txt disallows automated fetch of this URL"),
    }
    run = watch.conn.execute("SELECT * FROM watch_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["finished_at"] and run["new_items"] == 2 and "missing-index" in run["failures_json"]


def test_selector_matching_nothing_is_a_failure(watch, routes):
    routes[ZH_INDEX] = html_response(
        b"<html><body><ul class='other'><li><a href='/x'>x</a></li></ul></body></html>"
    )
    s = watch.run(["mfa-zh"], force=True)
    assert s.new_items == [] and "no items matched" in s.failures[0][1]
    assert not watch.source("mfa-zh").verified


def test_item_fetch_error_is_recorded_and_retried(watch, routes):
    routes[ZH_0923] = httpx.Response(500, content=b"boom")
    routes[ZH_INDEX] = html_response(fx("mfa_zh_index_v2.html"))
    s = watch.run(["mfa-zh"], force=True)
    row = next(r for r in s.new_items if r["url"] == ZH_0923)
    assert row["status"] == "error" and row["capture_id"]
    routes[ZH_0923] = html_response(fx("mfa_zh_0923.html"))
    s2 = watch.run(["mfa-zh"], force=True)
    assert s2.new_items == []  # not new, but recovered
    row = watch.conn.execute("SELECT * FROM watch_items WHERE url = ?", (ZH_0923,)).fetchone()
    assert row["status"] == "captured" and row["title"].startswith("2026年9月23日")
    # a refused item is not retried
    en_url = f"{EN}/eng/xw/fyrbt/lxjzh/202609/t20260921_12027763.html"
    hits = []
    routes[en_url] = lambda req: (hits.append(1), html_response(b"denied", status=403))[1]
    watch.run(["mfa-en"], force=True)
    watch.run(["mfa-en"], force=True)
    assert hits == [1]
    assert (
        watch.conn.execute("SELECT status FROM watch_items WHERE url=?", (en_url,)).fetchone()[0]
        == "refused"
    )


def test_items_are_archived_through_archiver_api_without_refetch(watch, routes):
    hits = []
    routes[ZH_0923] = lambda req: (hits.append(1), html_response(fx("mfa_zh_0923.html")))[1]
    routes[ZH_INDEX] = html_response(fx("mfa_zh_index_v2.html"))
    s = watch.run(["mfa-zh"], force=True)
    assert s.archiver_available and s.archived == 4 and hits == [1]
    tracked = watch.conn.execute("SELECT * FROM tracked_urls WHERE url = ?", (ZH_0923,)).fetchone()
    assert (
        tracked is not None and tracked["label"] == "mfa-zh" and tracked["interval_seconds"] is None
    )
    n = watch.conn.execute(
        "SELECT COUNT(*) FROM captures WHERE tool='archiver' AND requested_url=?", (ZH_0923,)
    ).fetchone()[0]
    assert n == 1


def test_run_works_without_archiver(watch, monkeypatch):
    monkeypatch.setattr(core, "Archiver", None)
    s = watch.run(["wh-briefings"], force=True)
    assert not s.archiver_available and s.archived == 0 and len(s.new_items) == 2
    assert (
        watch.conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='tracked_urls'"
        ).fetchone()[0]
        == 0
    )


def test_digest_renders_all_sections(watch, routes, data_dir):
    watch.add_alert("人工智能", "zh")
    watch.add_alert("not aware", "en")
    routes[ZH_INDEX] = html_response(fx("mfa_zh_index_v2.html"))
    watch.run(force=True)
    body, params, counts = watch.digest_markdown(86400)
    assert "## New items by source" in body and "### mfa-zh (zh): 4 new" in body
    assert "## Alert hits" in body and "> 双方已通过" not in body and "人工智能" in body
    assert "> Guo Jiakun: We are not aware of the specifics you mentioned." in body
    assert (
        "## Edition gaps" in body
        and "GAP missing in en" in body
        and "pending, not yet in en" in body
    )
    assert "## Sources that failed to fetch" in body and "missing-index: HTTP 404" in body
    assert "## Source status" in body and "| disabled-source | en | no | no |" in body
    assert counts == {
        "new items": 9,
        "alert hits": 2,
        "edition gaps": 1,
        "pending pairs": 1,
        "fetch failures": 1,
        "sources": 5,
    }
    assert params["window"].startswith("last 86400s")
    path = watch.write_digest(86400)
    assert path == data_dir / "reports" / "official-watch" / "2026-09-24_digest.md"
    text = path.read_text()
    assert (
        text.startswith("# Official watch digest")
        and "2026-09-24T06:00:00Z" in text
        and "(local)" in text
    )
    assert "\u2014" not in text
    # an empty window is explicit, never blank
    watch._now = NOW + timedelta(days=3)
    body, _, counts = watch.digest_markdown(3600)
    assert "No new items in the window." in body and "No fetch failures in the window." in body
    assert counts["new items"] == 0


def test_cli_smoke(watch, data_dir, monkeypatch):
    from click.testing import CliRunner
    from ttw_watch import cli

    monkeypatch.setattr(cli, "OfficialWatch", lambda: watch)
    r = CliRunner().invoke(cli.main, ["sources", "list"])
    assert r.exit_code == 0 and "mfa-zh" in r.output and "unverified" in r.output
    r = CliRunner().invoke(cli.main, ["alerts", "add", "人工智能", "--lang", "zh"])
    assert r.exit_code == 0 and "rule #1" in r.output
    r = CliRunner().invoke(cli.main, ["alerts", "show"])
    assert "`人工智能` lang=zh" in r.output
    r = CliRunner().invoke(cli.main, ["run", "--force"])
    assert r.exit_code == 0, r.output
    assert (
        "NEW  mfa-zh" in r.output
        and "FAIL missing-index: HTTP 404" in r.output
        and "run 1:" in r.output
    )
    r = CliRunner().invoke(cli.main, ["run", "--force"])
    assert r.exit_code == 0 and "FAIL missing-index" in r.output and "NEW" not in r.output
    r = CliRunner().invoke(cli.main, ["sources", "disable", "missing-index"])
    assert r.exit_code == 0
    r = CliRunner().invoke(cli.main, ["run", "--force"])
    assert r.exit_code == 0 and r.output == ""  # quiet when nothing happened
    r = CliRunner().invoke(cli.main, ["pair-check", "--pair", "mfa"])
    assert r.exit_code == 0 and "pair mfa:" in r.output
    r = CliRunner().invoke(cli.main, ["digest", "--since", "24h"])
    assert r.exit_code == 0 and "wrote" in r.output
    r = CliRunner().invoke(cli.main, ["digest", "--since", "bogus"])
    assert r.exit_code != 0
    r = CliRunner().invoke(
        cli.main, ["sources", "add", "x", "https://x.test/feed", "--type", "rss", "--lang", "en"]
    )
    assert r.exit_code == 0 and "added x" in r.output
    r = CliRunner().invoke(cli.main, ["sources", "enable", "missing-index"])
    assert r.exit_code == 0
    r = CliRunner().invoke(cli.main, ["alerts", "remove", "1"])
    assert r.exit_code == 0
