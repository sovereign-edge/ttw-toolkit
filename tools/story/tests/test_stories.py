from __future__ import annotations

import csv

import pytest

from .conftest import CNN, GIZMODO, POST_A, POST_B, POST_D, TG_POST


def test_new_get_list_and_validation(stories):
    row = stories.new("ai-ship", "AI ship", notes="Origin: CNN.")
    assert row["slug"] == "ai-ship" and row["created_at"] == "2026-09-24T12:00:00Z"
    assert stories.get("ai-ship")["notes"] == "Origin: CNN."
    assert stories.get("nope") is None
    with pytest.raises(ValueError):
        stories.new("ai-ship", "again")
    with pytest.raises(ValueError):
        stories.new("bad slug", "x")
    with pytest.raises(ValueError):
        stories.new("ok", "  ")
    stories.new("second", "Second")
    listed = stories.list()
    assert [r["slug"] for r in listed] == ["second", "ai-ship"]
    assert listed[1]["n_links"] == 0


def test_link_unlink_and_describe(stories):
    stories.new("ai-ship", "AI ship")
    link, created = stories.link("ai-ship", "tracked_url", "1", note="origin")
    assert created and link["title"] == "cnn-ai-ship" and link["link"] == "/archiver/1"
    _, created = stories.link("ai-ship", "tracked_url", 1)
    assert not created
    assert (
        stories.link("ai-ship", "capture", "3")[0]["link"]
        == "https://www.fmprc.gov.cn/fyrbt_673021/jzhsl_673025/202609/t20260922_12028748.shtml"
    )
    assert stories.link("ai-ship", "bsky_post", POST_A)[0]["title"].startswith("@alice.bsky.social")
    assert stories.link("ai-ship", "reddit_post", "1nkq7xa")[0]["link"] == "/reddit/1nkq7xa"
    tg = stories.link("ai-ship", "telegram_post", TG_POST)[0]
    assert tg["title"].startswith("@kanalprimer: Горячая линия") and tg["url"] == "https://t.me/kanalprimer/55"
    assert tg["link"] == "/telegram?channel=kanalprimer&ref=kanalprimer/55"
    with pytest.raises(LookupError):
        stories.link("ai-ship", "telegram_post", "kanalprimer/999")
    assert stories.link("ai-ship", "watch_item", "2")[0]["title"].startswith("[mfa-zh]")
    assert stories.link("ai-ship", "trace_case", "ai-ship")[0]["link"] == "/trace/ai-ship"
    assert stories.link("ai-ship", "trace_pickup", "1")[0]["url"] == GIZMODO
    rep = stories.link("ai-ship", "report", "official-watch/2026-09-24_digest.md")[0]
    assert rep["title"] == "Official sources digest" and rep["link"].startswith("/reports/")
    with pytest.raises(LookupError):
        stories.link("ai-ship", "watch_item", "999")
    with pytest.raises(LookupError):
        stories.link("ai-ship", "tracked_url", "abc")
    with pytest.raises(LookupError):
        stories.link("ai-ship", "report", "../ttw.db")
    with pytest.raises(LookupError):
        stories.link("ai-ship", "report", "missing/x.md")
    with pytest.raises(ValueError):
        stories.link("ai-ship", "unicorn", "1")
    with pytest.raises(LookupError):
        stories.link("missing-story", "tracked_url", "1")
    links = stories.links("ai-ship")
    assert len(links) == 9 and links[0]["kind"] == "bsky_post"
    assert [x["note"] for x in links if x["kind"] == "tracked_url"] == ["origin"]
    assert len(stories.links("ai-ship", kind="watch_item")) == 1
    assert stories.unlink("ai-ship", "watch_item", "2") is True
    assert stories.unlink("ai-ship", "watch_item", "2") is False
    assert len(stories.links("ai-ship")) == 8
    assert stories.list()[0]["n_links"] == 8


def test_auto_link_by_url_and_term(stories):
    stories.new("ai-ship", "AI ship")
    stories.link("ai-ship", "watch_item", "2")
    s = stories.auto_link(
        "ai-ship",
        urls=[CNN, GIZMODO],
        terms=["almost started a war", "notification mechanism", "ab"],
    )
    linked = {(x["kind"], x["ref"]) for x in s.linked}
    # Bluesky posts by term (A, D) and by URL (B); the unrelated post C is not linked
    assert ("bsky_post", POST_A) in linked and ("bsky_post", POST_B) in linked
    assert ("bsky_post", POST_D) in linked  # a false positive the operator can unlink
    assert not any(ref.endswith("3mwc1") for kind, ref in linked)
    # the Reddit post is linked through its comment
    assert ("reddit_post", "1nkq7xa") in linked
    # the pickup by URL and term
    assert ("trace_pickup", "1") in linked
    # archiver captures are promoted to their tracked URL; the API capture is skipped, and
    # so is the gizmodo tracked URL because its capture is the evidence behind pickup 1
    assert ("tracked_url", "1") in linked and ("tracked_url", "2") not in linked
    assert not any(kind == "capture" for kind, _ in linked)
    # the watch item was already linked and its capture (3) is covered by it
    assert ("watch_item", "2") not in linked and s.already == 1
    assert s.skipped >= 2
    assert any("'ab' skipped" in n for n in s.notes)
    assert len(s.queries) == 6
    by_ref = {x["ref"]: x for x in s.linked}
    assert by_ref[POST_B]["matched"] == [
        f"url {GIZMODO}",
        f"domain+slug gizmodo.com {GIZMODO.rsplit('/', 1)[-1]}",
    ]
    assert by_ref[POST_A]["source"] == "auto" and by_ref[POST_A]["note"].startswith("auto: term")
    again = stories.auto_link("ai-ship", urls=[CNN], terms=["almost started a war"])
    assert again.linked == [] and again.already > 0
    # with the case linked, its pickups are covered and no longer linked one by one
    stories.unlink("ai-ship", "trace_pickup", "1")
    stories.link("ai-ship", "trace_case", "ai-ship")
    third = stories.auto_link("ai-ship", urls=[GIZMODO])
    assert third.linked == [] and third.skipped >= 1
    assert ("trace_pickup", "1") not in {(x["kind"], x["ref"]) for x in stories.links("ai-ship")}
    with pytest.raises(LookupError):
        stories.auto_link("missing", terms=["xyz"])


def test_timeline_rows_and_files(stories, data_dir):
    stories.new("ai-ship", "AI ship")
    stories.link("ai-ship", "tracked_url", "1")
    stories.link("ai-ship", "trace_case", "ai-ship")
    stories.link("ai-ship", "watch_item", "2")
    stories.link("ai-ship", "reddit_post", "1nkq7xa")
    for uri in (POST_A, POST_B, POST_D):
        stories.link("ai-ship", "bsky_post", uri)
    stories.link("ai-ship", "report", "official-watch/2026-09-24_digest.md")
    rows = stories.timeline_rows("ai-ship")
    whens = [r["when_utc"] for r in rows]
    assert whens == sorted(whens)
    kinds = [r["kind"] for r in rows]
    assert kinds.count("capture") == 2  # origin capture counted once, second capture of the URL
    assert "wayback" in kinds and "official" in kinds and "reddit" in kinds
    assert kinds.count("pickup") == 2 and kinds.count("bluesky") == 2
    changed = next(
        r
        for r in rows
        if r["kind"] == "capture"
        and r["title"].endswith("of cnn-ai-ship")
        and "capture 2" in r["title"]
    )
    assert "TEXT CHANGED since capture 1 (+8 / -0 chars)" in changed["detail"]
    bucket = next(
        r for r in rows if r["kind"] == "bluesky" and r["when_utc"] == "2026-09-18T18:00Z"
    )
    assert bucket["title"] == "2 Bluesky posts in this hour"
    assert bucket["detail"].startswith("@alice.bsky.social (50 likes, 10 reposts)")
    assert bucket["url"].startswith("https://bsky.app/profile/alice.bsky.social/")
    official = next(r for r in rows if r["kind"] == "official")
    assert official["when_utc"] == "2026-09-22T00:00:00Z" and "alert 通报机制" in official["detail"]
    pickup = next(r for r in rows if r["kind"] == "pickup" and "dw.com" in r["title"])
    assert "not captured" in pickup["detail"] and pickup["link"] == "/trace/ai-ship"
    assert all(r["link"] for r in rows)

    md, csv_path = stories.write_timeline("ai-ship")
    assert md == data_dir / "reports/story/2026-09-24_ai-ship-timeline.md"
    text = md.read_text(encoding="utf-8")
    assert text.startswith("# Story timeline: AI ship") and "| when_utc |" in text
    assert "Run at: 2026-09-24T12:00:00Z" in text and chr(0x2014) not in text
    with csv_path.open(encoding="utf-8") as fh:
        csv_rows = list(csv.DictReader(fh))
    assert len(csv_rows) == len(rows) and csv_rows[0]["when_utc"] == rows[0]["when_utc"]


def test_report_markdown_and_write(stories, data_dir):
    stories.new("ai-ship", "AI ship", notes="Working notes.")
    body, params, counts = stories.report_markdown("ai-ship")
    assert "Nothing linked yet" in body and counts["links"] == 0
    stories.link("ai-ship", "tracked_url", "1")
    stories.link("ai-ship", "capture", "3")
    stories.link("ai-ship", "trace_case", "ai-ship")
    stories.link("ai-ship", "trace_pickup", "2")
    stories.link("ai-ship", "watch_item", "2")
    stories.link("ai-ship", "reddit_post", "1nkq7xa")
    stories.link("ai-ship", "bsky_post", POST_A)
    stories.link("ai-ship", "telegram_post", TG_POST)
    stories.link("ai-ship", "report", "official-watch/2026-09-24_digest.md")
    body, params, counts = stories.report_markdown("ai-ship")
    assert params["slug"] == "ai-ship" and params["title"] == "AI ship"
    assert counts["links"] == 9 and counts["bsky_post"] == 1 and counts["timeline rows"] > 0
    assert "## Telegram" in body and "| 2026-09-19T07:00:00Z | @kanalprimer: Горячая линия" in body
    assert "views 4.1K | https://t.me/kanalprimer/55 |" in body
    assert any(r["kind"] == "telegram" for r in stories.timeline_rows("ai-ship"))
    for heading in (
        "## Notes",
        "## Linked",
        "## Timeline (UTC)",
        "## Archiver",
        "## Bluesky",
        "## Official sources",
        "## Reddit",
        "## Propagation",
        "## Reports linked",
    ):
        assert heading in body
    assert "Working notes." in body
    assert "| 1 | cnn-ai-ship |" in body and "| 2 | 1 | 1 | manual |" in body
    assert "Captures linked directly:" in body and "capture 3:" in body
    assert "### Case ai-ship" in body and "Pickups linked directly:" in body
    assert "@alice.bsky.social" in body and "score 412" in body
    assert "Official sources digest (`official-watch/2026-09-24_digest.md`" in body
    path = stories.write_report("ai-ship")
    assert path == data_dir / "reports/story/2026-09-24_ai-ship.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Story report: AI ship") and "- Tool: `story`" in text
    assert chr(0x2014) not in text
    with pytest.raises(LookupError):
        stories.write_report("missing")


def test_links_survive_a_deleted_source_row(stories):
    stories.new("s", "S")
    stories.link("s", "bsky_post", POST_A)
    stories.conn.execute("DELETE FROM bsky_engagement WHERE uri = ?", (POST_A,))
    stories.conn.execute("DELETE FROM bsky_posts WHERE uri = ?", (POST_A,))
    stories.conn.commit()
    links = stories.links("s")
    assert links[0]["title"].startswith("(missing bsky_post")
    assert stories.timeline_rows("s") == []
