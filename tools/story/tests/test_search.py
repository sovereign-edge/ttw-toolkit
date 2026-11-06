from __future__ import annotations

import pytest
from ttw_story.search import QueryError, Search, make_snippet, prepare_query, url_keys

from .conftest import CNN, GIZMODO, NOW, POST_A, TG_POST


def test_index_counts_per_kind_and_is_incremental(search, data_dir):
    s = search.index()
    assert s.added == 18 and s.updated == 0 and s.skipped == 0
    added = {k: v["added"] for k, v in s.by_kind.items()}
    assert added == {
        "capture": 5,  # the capture without text is not a document
        "bsky_post": 4,
        "telegram_post": 1,
        "reddit_post": 1,
        "reddit_comment": 1,
        "watch_item": 2,
        "trace_claim": 1,
        "trace_pickup": 2,
        "report": 1,  # the CSV is not indexed
    }
    again = search.index()
    assert again.added == 0 and again.updated == 0 and again.skipped == 18
    # change one source document: only that one is rewritten
    (data_dir / "text/archiver/c2.txt").write_text("Rewritten text.\n", encoding="utf-8")
    third = search.index()
    assert third.updated == 1 and third.added == 0 and third.skipped == 17
    assert search.query("Rewritten")[0].ref == "2"
    assert search.counts()["capture"] == 5
    full = search.index(full=True)
    assert full.added == 18 and search.counts()["capture"] == 5


def test_telegram_posts_are_documents_with_their_links(search):
    search.index()
    hits = search.query("горячая линия")
    assert [(h.kind, h.ref) for h in hits] == [("telegram_post", TG_POST)]
    hit = hits[0]
    assert hit.title == "@kanalprimer: Горячая линия между флотами: что известно о звонке"
    assert hit.url == "https://t.me/kanalprimer/55" and hit.link == "/telegram?channel=kanalprimer&ref=kanalprimer/55"
    assert "**Горячая линия**" in hit.snippet
    assert [h.ref for h in search.query("primer.test/hotline")] == [TG_POST]


def test_a_document_that_is_no_longer_produced_leaves_the_index(search):
    search.index()
    assert search.query("горячая линия")
    # the post is edited down to nothing: no words, no links, no media
    search.conn.execute("UPDATE telegram_posts SET text = '', links_json = NULL, media_json = NULL WHERE ref = ?", (TG_POST,))
    search.conn.commit()
    summary = search.index()
    assert summary.removed == 1 and summary.added == 0
    assert search.query("горячая линия") == [] and "telegram_post" not in search.counts()
    assert search.index().removed == 0


def test_query_chinese_english_and_short(search):
    search.index()
    hits = search.query("通报机制")
    kinds = {(h.kind, h.ref) for h in hits}
    assert ("watch_item", "2") in kinds and ("capture", "3") in kinds
    assert ("report", "official-watch/2026-09-24_digest.md") in kinds
    hit = next(h for h in hits if h.kind == "watch_item")
    assert "**通报机制**" in hit.snippet and hit.link == "/watch"
    hits = search.query("almost started a war")
    assert {h.kind for h in hits} >= {"capture", "bsky_post", "trace_claim", "trace_pickup"}
    with pytest.raises(QueryError):
        search.query("ab")
    with pytest.raises(QueryError):
        search.query("")
    assert search.query("nothing matches this text") == []


def test_query_filters_and_links(search):
    search.index()
    only = search.query("almost started a war", kind="bsky_post")
    assert {h.kind for h in only} == {"bsky_post"}
    assert any(h.ref == POST_A for h in only)
    assert only[0].link.startswith("https://bsky.app/profile/")
    only = search.query("almost started a war", tool="archiver")
    assert {h.tool for h in only} == {"archiver"}
    capture_hit = next(
        h for h in search.query("almost started a war", kind="capture") if h.ref == "1"
    )
    assert capture_hit.link == "/archiver/1" and capture_hit.url == CNN
    # the API response capture belongs to no tracked URL, so its link is its URL
    api_hit = next(h for h in search.query("almost started a war", kind="capture") if h.ref == "5")
    assert api_hit.link == "https://api.bsky.app/x"
    comment = search.query("notification mechanism", kind="reddit_comment")
    assert comment and comment[0].link == "/reddit/1nkq7xa"
    pickup = search.query("Almost Started a War", kind="trace_pickup")
    assert pickup and pickup[0].link == "/trace/ai-ship" and pickup[0].url == GIZMODO
    claim = search.query("almost started a war", kind="trace_claim")
    assert claim[0].link == "/trace/ai-ship" and claim[0].ref == "ai-ship/1"
    rep = search.query("notification mechanism", kind="report")
    assert rep[0].link == "/reports/official-watch/2026-09-24_digest.md"
    assert rep[0].when_utc == "2026-09-24T06:47:33Z"
    # since: 2 days before NOW excludes the posts of 18 September
    recent = search.query("almost started a war", since_seconds=2 * 86400)
    assert all(h.when_utc >= "2026-09-22" for h in recent) and recent
    assert search.query("almost started a war", limit=2).__len__() == 2


def test_fts_syntax_passthrough_and_errors(search):
    search.index()
    hits = search.query('"entirely false" AND "sources say"')
    assert {h.kind for h in hits} >= {"capture", "bsky_post"}
    hits = search.query('"almost started" NOT "lore"')
    assert all("lore" not in h.snippet for h in hits) and hits
    with pytest.raises(QueryError):
        search.query('"ab" OR "cd"')
    with pytest.raises(QueryError):
        search.query('"unbalanced AND (')


def test_prepare_query_and_url_keys():
    assert prepare_query("plain text") == '"plain text"'
    assert prepare_query("https://x.test/a:b") == '"https://x.test/a:b"'
    assert prepare_query('say "hi there"') == 'say "hi there"'
    assert prepare_query("ship AND nuclear") == "ship AND nuclear"
    assert prepare_query("the sandwich") == '"the sandwich"'  # lowercase and is not an operator
    with pytest.raises(QueryError):
        prepare_query("ab")
    assert url_keys("https://www.CNN.com/2026/09/18/story-slug/") == (
        "cnn.com/2026/09/18/story-slug",
        "cnn.com",
        "story-slug",
    )
    assert url_keys("https://example.test") == ("example.test", "example.test", "")


def test_make_snippet_windows_around_first_match():
    mark = chr(0xE000)
    body = "x" * 300 + f" {mark}hit{mark} " + "y" * 300
    snip = make_snippet(body, "", context=20)
    assert snip.startswith("... ") and snip.endswith(" ...") and "**hit**" in snip
    assert len(snip) < 80
    assert make_snippet("no match here", f"{mark}Title{mark}") == "**Title**"
    assert make_snippet("plain body", "plain title") == "plain body"


def test_search_on_empty_database(tmp_path, monkeypatch):
    data = tmp_path / "empty"
    data.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(data))
    s = Search(data_dir=data, now=NOW)
    summary = s.index()
    assert summary.total == 0 and s.query("anything") == []
    s.conn.close()
