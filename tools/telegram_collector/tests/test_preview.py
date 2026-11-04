import pytest
from ttw_telegram import preview

from .conftest import CH, desk_messages, desk_page1, embed_html, message_html, page_html


def test_counts_and_references():
    assert preview.parse_count("3.1M") == 3_100_000
    assert preview.parse_count("16.2K") == 16_200
    assert preview.parse_count("1,234") == 1234
    assert preview.parse_count("2 345") is None and preview.parse_count(None) is None
    assert preview.normalise_username("@Example_Desk") == "example_desk"
    assert preview.normalise_username("https://t.me/s/ExampleDesk/12?before=3") == "exampledesk"
    assert preview.normalise_username("t.me/exampledesk") == "exampledesk"
    with pytest.raises(ValueError):
        preview.normalise_username("no spaces allowed")
    with pytest.raises(ValueError):
        preview.normalise_username("ab")
    assert preview.parse_post_ref("ExampleDesk/12") == ("exampledesk", 12)
    assert preview.parse_post_ref("https://t.me/exampledesk/12?embed=1") == ("exampledesk", 12)
    assert preview.parse_post_ref("t.me/s/exampledesk/12") == ("exampledesk", 12)
    with pytest.raises(ValueError):
        preview.parse_post_ref("exampledesk")
    assert preview.channel_url("x") == "https://t.me/s/x"
    assert preview.channel_url("x", before=3) == "https://t.me/s/x?before=3"
    assert preview.channel_url("x", q="AI hotline", before=3) == "https://t.me/s/x?q=AI+hotline&before=3"
    assert preview.embed_url("x", 5) == "https://t.me/x/5?embed=1"
    assert preview.is_preview_url("https://t.me/s/x?before=3")
    assert not preview.is_preview_url("https://t.me/x")


def test_matches_query():
    assert preview.query_tokens('"AI hotline" navy') == ["ai hotline", "navy"]
    assert preview.matches_query("The AI Hotline and the navy", '"AI hotline" navy')
    assert not preview.matches_query("The AI and the hotline", '"AI hotline"')
    assert not preview.matches_query("anything", "")


def test_parse_channel_page():
    page = preview.parse_page(desk_page1().encode())
    c = page.channel
    assert c.username == CH and c.title == "Example News Desk" and c.verified
    assert c.description == "An invented channel for the tests.\nNothing here is real."
    assert c.counters == {"subscribers": 12_400, "photos": 310, "videos": 42, "links": 1_200}
    assert c.counters_raw["subscribers"] == "12.4K"
    assert page.before == 1010 and page.after is None
    refs = [m.ref for m in page.messages]
    assert refs == [f"{CH}/{i}" for i in range(1010, 1017)]
    fwd = page.messages[0]
    assert fwd.forwarded_from == "Other Desk" and fwd.forwarded_from_url == "https://t.me/otherdesk/77"
    assert fwd.text == "Forwarded analysis of the Chinese ship story."
    assert fwd.views == 5500 and fwd.views_raw == "5.5K" and fwd.posted_at == "2026-11-03T15:00:00Z"
    reply = page.messages[1]
    assert reply.reply_to == f"{CH}/1007" and reply.text == "Reply with context."
    doc = page.messages[2]
    assert doc.media["documents"][0]["title"] == "Episode 12: the hotline"
    ship = page.messages[4]
    assert ship.text.startswith("Reports say the AI hotline between the two navies was tested")
    assert ship.text.endswith("scare.\n\nMore at the link.")
    assert "<b>AI hotline</b>" in ship.text_html
    assert ship.links == [{"url": "https://example-news.test/ship-boarding", "text": "ship boarding"}]
    lp = ship.media["link_preview"]
    assert lp["url"] == "https://example-news.test/ship-boarding" and lp["site_name"] == "Example News"
    assert lp["title"] == "Navy ship boarding scare explained"
    signed = page.messages[5]
    assert signed.author == "Editor"


def test_parse_media_and_service_messages():
    msgs = desk_messages()
    page = preview.parse_page(page_html(CH, "t", "d", {}, [msgs[1007], msgs[1008], msgs[1009]]))
    photo, video, service = page.messages
    assert len(photo.media["photos"]) == 2
    assert photo.media["photos"][0]["image"].endswith("/p1007_0.jpg")
    assert video.text == "" and video.text_html is None
    assert video.media["videos"][0]["duration"] == "0:42"
    assert video.media["videos"][0]["src"].endswith("/v1008.mp4")
    assert video.media["notes"] == ["This media is not supported in your browser"]
    assert service.service and service.text == "A pinned notice"
    assert preview.media_summary(photo.media) == ["photo x2"]
    assert preview.media_summary(video.media)[0] == "video 0:42"


def test_parse_embed_and_empty_pages():
    page = preview.parse_page(embed_html(desk_messages()[1016]))
    assert page.channel is None and page.username == CH
    assert [m.ref for m in page.messages] == [f"{CH}/1016"]
    assert preview.parse_page(b"").messages == []
    assert preview.parse_page("<html><body>nothing</body></html>").messages == []


def test_plain_text_rendering():
    page = preview.parse_page(desk_page1().encode())
    text = preview.plain_text(page)
    assert text.startswith(f"channel @{CH}: Example News Desk  subscribers=12.4K photos=310")
    assert f"{CH}/1010  2026-11-03T15:00:00Z  views=5.5K  forwarded from Other Desk" in text
    assert f"{CH}/1011  2026-11-03T16:00:00Z  views=800  reply to {CH}/1007" in text
    assert "[link preview: Navy ship boarding scare explained <https://example-news.test/ship-boarding>]" in text
    assert f"{CH}/1015  2026-11-04T09:00:00Z  views=1.5K  signed Editor" in text


def test_unicode_text_keeps_breaks():
    html = message_html("kanal", 1, "Первая строка<br/>Вторая&nbsp;строка", "2026-11-04T08:00:00+00:00", "4.1K")
    m = preview.parse_page(page_html("kanal", "t", "d", {}, [html])).messages[0]
    assert m.text == "Первая строка\nВторая строка"
