"""Removals, edits that keep the words, pages that are not the channel, and set membership."""

from datetime import timedelta

import pytest
from ttw_telegram import digest, preview
from ttw_telegram.preview import channel_url

from ttw_core.testing import html_response

from .conftest import (
    CH,
    DESK_COUNTERS,
    NOW,
    desk_messages,
    desk_page1,
    make_collector,
    message_html,
    page_html,
)


def page(ids, messages=None, before=1010) -> bytes:
    msgs = messages or desk_messages()
    return page_html(CH, "Example News Desk", "x", DESK_COUNTERS, [msgs[i] for i in ids], before=before, verified=True).encode()


def test_the_newest_posts_being_deleted_is_noticed(data_dir, routes):
    col = make_collector(data_dir, routes)
    col.add_channel(CH, "s")
    col.pull("s")
    # the channel retracts its two latest posts; nothing newer is published
    routes[channel_url(CH)] = html_response(page(range(1010, 1015)))
    later = make_collector(data_dir, routes, now=NOW + timedelta(hours=1))
    s = later.pull("s")
    assert s.missing_posts == 2 and s.errors == []
    assert [m["ref"] for m in later.missing()] == [f"{CH}/1016", f"{CH}/1015"]


def test_a_post_that_is_shown_again_loses_its_mark_even_outside_the_window(data_dir, routes):
    col = make_collector(data_dir, routes)
    col.add_channel(CH, "s")
    col.pull("s")
    routes[channel_url(CH)] = html_response(desk_page1(deleted=True).encode())
    gone = make_collector(data_dir, routes, now=NOW + timedelta(hours=2))
    assert gone.pull("s").missing_posts == 1 and gone.missing()[0]["ref"] == f"{CH}/1013"
    # 1013 is back on the page, but by now it is older than the 24 h window
    routes[channel_url(CH)] = html_response(desk_page1().encode())
    back = make_collector(data_dir, routes, now=NOW + timedelta(hours=14))
    back.pull("s")
    row = back.conn.execute("SELECT missing_since, last_seen_at FROM telegram_posts WHERE ref = ?", (f"{CH}/1013",)).fetchone()
    assert row["missing_since"] is None and row["last_seen_at"] == "2026-11-05T02:00:00Z"
    assert back.missing() == []


def linked(target: str, photos: int = 0, preview_card=None) -> dict:
    msgs = desk_messages()
    msgs[1015] = message_html(
        CH, 1015, f'Full statement <a href="{target}">here</a>.', "2026-11-04T09:00:00+00:00", "1.5K",
        photos=photos, link_preview=preview_card,
    )
    return msgs


def test_an_edit_that_keeps_the_words_but_changes_the_link_is_an_edit(data_dir, routes):
    routes[channel_url(CH)] = html_response(page(range(1010, 1017), linked("https://example-news.test/statement", photos=2)))
    col = make_collector(data_dir, routes)
    col.add_channel(CH, "s")
    col.pull("s")
    # a link preview arriving later is Telegram's doing, not an edit
    card = ("https://example-news.test/statement", "Example News", "Statement", "Text")
    routes[channel_url(CH)] = html_response(page(range(1010, 1017), linked("https://example-news.test/statement", photos=2, preview_card=card)))
    same = make_collector(data_dir, routes, now=NOW + timedelta(minutes=30))
    assert same.pull("s").edited_posts == 0
    # same words, another address behind them, one photo fewer
    routes[channel_url(CH)] = html_response(page(range(1010, 1017), linked("https://other-site.test/different", photos=1, preview_card=card)))
    later = make_collector(data_dir, routes, now=NOW + timedelta(hours=1))
    assert later.pull("s").edited_posts == 1
    edit = later.edits()[0]
    assert edit["ref"] == f"{CH}/1015" and edit["what"] == "links, media" and edit["old_text"] == edit["new_text"]
    what, was, now = digest.edit_sides(edit)
    assert what == "links, media"
    assert was == "links: https://example-news.test/statement; carries: photos x2"
    assert now == "links: https://other-site.test/different; carries: photos x1"
    body = later.digest_markdown("s")[0]
    assert f"{CH}/1015 edited (links, media) by 2026-11-04T13:00:00Z: was: links: https://example-news.test/statement" in body
    # a row from before the detail columns existed reads as a text edit
    assert digest.edit_sides({"old_text": "a", "new_text": "b"}) == ("text", "a", "b")


def test_a_channel_in_two_sets_is_read_once_and_counted_once(data_dir, routes):
    col = make_collector(data_dir, routes)
    col.add_term('"AI hotline"', "one")
    col.add_term('"AI hotline"', "two")
    col.add_channel(CH, "one")
    col.add_channel(CH, "two")
    s = col.pull(None)
    assert s.channels_pulled == 1 and s.requests == 2  # two pages, once
    rows = col.posts(None, since_seconds=86400)
    assert {r["terms"] for r in rows if r["terms"]} == {'"AI hotline"'}  # not repeated per set
    body, _, counts = col.digest_markdown(None)
    assert counts["sets"] == 2 and counts["posts in window"] == len(rows) == 9
    assert counts["posts matching a term"] == 3


def test_a_page_that_is_not_the_channel_is_an_error_not_an_empty_pull(data_dir, routes):
    col = make_collector(data_dir, routes)
    col.add_channel(CH, "s")
    col.pull("s")
    routes[channel_url(CH)] = html_response(b"<html><body>Too many requests</body></html>")
    blocked = make_collector(data_dir, routes, now=NOW + timedelta(hours=1))
    s = blocked.pull("s")
    assert s.channels_pulled == 0 and len(s.errors) == 1 and "not a channel preview" in s.errors[0]
    assert blocked.missing() == []  # nothing is marked removed on the strength of a block page
    assert "not a channel preview" in blocked.channels()[0]["last_error"]
    # every response is still evidence
    assert blocked.conn.execute("SELECT COUNT(*) FROM captures WHERE note LIKE 'channel % page 1'").fetchone()[0] == 2
    # an alias serves another channel's posts under its own address
    other = page_html("realdesk", "Real Desk", "x", DESK_COUNTERS, [message_html("realdesk", 5, "Hello", "2026-11-04T09:00:00+00:00", "10")])
    routes[channel_url("aliasdesk")] = html_response(other.encode())
    row = blocked.add_channel("aliasdesk", "s")
    assert "the preview is for @realdesk, not @aliasdesk" in row["last_error"]
    assert blocked.conn.execute("SELECT COUNT(*) FROM telegram_posts WHERE channel = 'realdesk'").fetchone()[0] == 0
    # a body the parser cannot read at all is captured and reported, not raised
    routes[channel_url(CH)] = html_response(b"")
    odd = make_collector(data_dir, routes, now=NOW + timedelta(hours=2)).pull("s")
    assert any(CH in e for e in odd.errors)


def test_only_telegram_links_and_real_handles_are_accepted():
    ok = {
        "@ExampleNewsDesk": "examplenewsdesk",
        "https://t.me/s/ExampleNewsDesk": "examplenewsdesk",
        "t.me/examplenewsdesk/12": "examplenewsdesk",
        "https://telegram.me/examplenewsdesk": "examplenewsdesk",
    }
    for text, handle in ok.items():
        assert preview.normalise_username(text) == handle
    for bad in (
        "https://twitter.com/someuser",
        "https://example.com/chan_name/7",
        "foo/barbaz",
        "https://t.me/joinchat/AAAAAExample",
        "https://t.me/addstickers/PackName",
        "https://t.me/share/url?url=x",
        "https://t.me/c/1234567/89",
        "joinchat",
        "https://t.me/",
    ):
        with pytest.raises(ValueError):
            preview.normalise_username(bad)
    assert preview.parse_post_ref("https://t.me/s/ExampleNewsDesk/1014?x=1") == ("examplenewsdesk", 1014)
    assert preview.parse_post_ref("@examplenewsdesk/7") == ("examplenewsdesk", 7)
    for bad in ("https://example.com/chan_name/7", "https://t.me/c/1234567/89", "examplenewsdesk", "t.me/addstickers/7"):
        with pytest.raises(ValueError):
            preview.parse_post_ref(bad)


def test_a_set_that_only_holds_terms_sees_the_edits_and_removals_of_its_posts(data_dir, routes):
    col = make_collector(data_dir, routes)
    col.add_term('"AI hotline"', "termsonly")
    col.add_channel(CH, "desk")
    col.pull(None)
    msgs = desk_messages(edited=True)
    routes[channel_url(CH)] = html_response(page([1010, 1011, 1012, 1013, 1014, 1015], msgs))  # 1016 removed, 1014 edited
    later = make_collector(data_dir, routes, now=NOW + timedelta(hours=2))
    s = later.pull(None)
    assert (s.edited_posts, s.missing_posts) == (1, 1)
    assert [e["ref"] for e in later.edits(set_name="termsonly")] == [f"{CH}/1014"]
    assert [m["ref"] for m in later.missing(set_name="termsonly")] == [f"{CH}/1016"]
    counts = later.digest_markdown("termsonly")[2]
    assert counts["edited posts"] == 1 and counts["posts no longer shown"] == 1
    assert later.edits(set_name="nobody") == [] and later.missing(set_name="nobody") == []


def test_search_reads_at_most_ten_pages_and_never_fetches_with_a_write_open(data_dir, routes):
    col = make_collector(data_dir, routes)
    col.add_channel(CH, "s")
    fetch = col.fetcher.get
    open_writes = []

    def get(url, *args, **kwargs):
        open_writes.append(col.conn.in_transaction)
        return fetch(url, *args, **kwargs)

    col.fetcher.get = get
    col.pull("s")
    s = col.search(CH, '"AI hotline"', pages=500)
    assert s.requests <= 10
    assert len(open_writes) >= 3 and not any(open_writes)
