"""Offline fixtures: Telegram preview pages built from the markup t.me/s serves, with
invented channels and posts, answered by an in-memory HTTP transport."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from ttw_telegram.core import TelegramCollector
from ttw_telegram.preview import channel_url, embed_url

from ttw_core import store
from ttw_core.testing import html_response, make_fetcher

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 4, 12, 0, 0, tzinfo=UTC)
CH = "examplenewsdesk"
RU = "kanalprimer"
PRIVATE = "privatechan"
CDN = "https://cdn.example.test/file"

# page builders ------------------------------------------------------------------------


def message_html(
    channel: str,
    post_id: int,
    text_html: str | None,
    when: str,
    views: str,
    *,
    title: str = "Example News Desk",
    author: str | None = None,
    forwarded: tuple[str, str] | None = None,
    reply: tuple[str, str] | None = None,
    photos: int = 0,
    video: str | None = None,
    link_preview: tuple[str, str, str, str] | None = None,
    document: str | None = None,
    service: bool = False,
) -> str:
    cls = "tgme_widget_message text_not_supported_wrap js-widget_message"
    if service:
        cls += " service_message"
    parts = [
        f'<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="{cls}" '
        f'data-post="{channel}/{post_id}" data-view="eyJ0IjoxfQ">',
        f'<div class="tgme_widget_message_user"><a href="https://t.me/{channel}">'
        f'<i class="tgme_widget_message_user_photo bgcolor4" data-content="E"><img src="{CDN}/u.jpg"></i></a></div>',
        '<div class="tgme_widget_message_bubble"><i class="tgme_widget_message_bubble_tail"><svg></svg></i>',
        f'<div class="tgme_widget_message_author accent_color"><a class="tgme_widget_message_owner_name" '
        f'href="https://t.me/{channel}"><span dir="auto">{title}</span></a>'
        + (f'<span class="tgme_widget_message_from_author" dir="auto">{author}</span>' if author else "")
        + "</div>",
    ]
    if forwarded:
        name, url = forwarded
        parts.append(
            '<div class="tgme_widget_message_forwarded_from accent_color">Forwarded from&nbsp;'
            f'<a class="tgme_widget_message_forwarded_from_name" href="{url}"><span dir="auto">{name}</span></a></div>'
        )
    if reply:
        ref, reply_text = reply
        parts.append(
            f'<a class="tgme_widget_message_reply" href="https://t.me/{ref}">'
            f'<div class="tgme_widget_message_author accent_color"><span class="tgme_widget_message_author_name" dir="auto">{title}</span></div>'
            f'<div class="tgme_widget_message_text js-message_reply_text" dir="auto">{reply_text}</div></a>'
        )
    for i in range(photos):
        parts.append(
            f'<a class="tgme_widget_message_photo_wrap 1 2" href="https://t.me/{channel}/{post_id}" '
            f"style=\"width:800px;background-image:url('{CDN}/p{post_id}_{i}.jpg')\">"
            '<div class="tgme_widget_message_photo" style="padding-top:100%"></div></a>'
        )
    if video:
        parts.append(
            f'<a class="tgme_widget_message_video_player js-message_video_player" href="https://t.me/{channel}/{post_id}">'
            f"<i class=\"tgme_widget_message_video_thumb\" style=\"background-image:url('{CDN}/t{post_id}.jpg')\"></i>"
            '<div class="tgme_widget_message_video_wrap" style="width:1920px;padding-top:100%">'
            f'<video src="{CDN}/v{post_id}.mp4" class="tgme_widget_message_video js-message_video"></video></div>'
            '<div class="message_video_play js-message_video_play"></div>'
            f'<time class="message_video_duration js-message_video_duration">{video}</time>'
            '<div class="message_media_not_supported_wrap"><div class="message_media_not_supported">'
            '<div class="message_media_not_supported_label">This media is not supported in your browser</div>'
            '<span class="message_media_view_in_telegram">VIEW IN TELEGRAM</span></div></div></a>'
        )
    if document:
        parts.append(
            f'<div class="media_supported_cont"><a class="tgme_widget_message_document_wrap" href="https://t.me/{channel}/{post_id}">'
            '<div class="tgme_widget_message_document_icon accent_bg audio"></div><div class="tgme_widget_message_document">'
            f'<div class="tgme_widget_message_document_title accent_color" dir="auto">{document}</div>'
            '<div class="tgme_widget_message_document_extra" dir="auto"></div></div></a></div>'
        )
    if text_html is not None:
        parts.append(f'<div class="tgme_widget_message_text js-message_text" dir="auto">{text_html}</div>')
    if link_preview:
        url, site, lp_title, desc = link_preview
        parts.append(
            f'<a class="tgme_widget_message_link_preview" href="{url}">'
            f'<div class="link_preview_site_name accent_color" dir="auto">{site}</div>'
            f"<i class=\"link_preview_image\" style=\"background-image:url('{CDN}/lp.jpg');padding-top:50%\"></i>"
            f'<div class="link_preview_title" dir="auto">{lp_title}</div>'
            f'<div class="link_preview_description" dir="auto">{desc}</div></a>'
        )
    parts.append(
        '<div class="tgme_widget_message_footer compact js-message_footer">'
        '<div class="tgme_widget_message_info short js-message_info">'
        f'<span class="tgme_widget_message_views">{views}</span><span class="copyonly"> views</span>'
        '<span class="tgme_widget_message_meta">'
        f'<a class="tgme_widget_message_date" href="https://t.me/{channel}/{post_id}">'
        f'<time datetime="{when}" class="time">{when[11:16]}</time></a></span></div></div>'
    )
    parts.append("</div></div></div>")
    return "\n".join(parts)


def page_html(
    channel: str,
    title: str,
    description: str,
    counters: dict[str, str],
    messages: list[str],
    *,
    before: int | None = None,
    after: int | None = None,
    verified: bool = False,
    query: str | None = None,
) -> str:
    counter_html = "".join(
        f'<div class="tgme_channel_info_counter"><span class="counter_value">{v}</span> '
        f'<span class="counter_type">{k}</span></div>'
        for k, v in counters.items()
    )
    more = ""
    q = f"q={query}&" if query else ""
    if before is not None:
        more += f'<a href="/s/{channel}?{q}before={before}" class="tme_messages_more js-messages_more" data-before="{before}"></a>'
    if after is not None:
        more += f'<a href="/s/{channel}?{q}after={after}" class="tme_messages_more js-messages_more" data-after="{after}"></a>'
    labels = '<i class="verified-icon"> ✔</i>' if verified else ""
    return f"""<!DOCTYPE html>
<html class="" lang="en"><head><meta charset="utf-8"><title>Telegram: Contact @{channel}</title></head>
<body class="tgme_body_widget_feed">
<div class="tgme_header_wrap"><div class="tgme_header"><div class="tgme_header_title_wrap"><div class="tgme_header_title">{title}</div></div></div></div>
<div class="tgme_container"><main class="tgme_main"><section class="tgme_channel_history js-message_history">
{more}
{chr(10).join(messages)}
</section></main>
<div class="tgme_header_right_column"><section class="tgme_right_column"><div class="tgme_channel_info">
<div class="tgme_channel_info_header">
<i class="tgme_page_photo_image bgcolor4" data-content="E"><img src="{CDN}/u.jpg"></i>
<div class="tgme_channel_info_header_title_wrap"><div class="tgme_channel_info_header_title"><span dir="auto">{title}</span></div>
<div class="tgme_channel_info_header_labels">{labels}</div></div>
<div class="tgme_channel_info_header_username"><a href="https://t.me/{channel}">@{channel}</a></div></div>
<div class="tgme_channel_info_counters">{counter_html}</div>
<div class="tgme_channel_info_description">{description}</div>
</div></section></div></div></body></html>
"""


def embed_html(message: str) -> str:
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Telegram Widget</title>'
        '<meta name="robots" content="noindex, nofollow" /></head>'
        '<body class="widget_frame_base tgme_widget body_widget_post emoji_image nodark">'
        + message.replace('<div class="tgme_widget_message_wrap js-widget_message_wrap">', "", 1).rsplit(
            "</div>", 1
        )[0]
        + "</body></html>"
    )


def no_preview_html(channel: str) -> str:
    return (
        '<!DOCTYPE html><html><head><title>Telegram: Contact @' + channel + "</title></head>"
        '<body class="tgme_page_body"><div class="tgme_page"><div class="tgme_page_title">'
        f'<span dir="auto">{channel}</span></div><a class="tgme_action_button_new shine" '
        f'href="tg://resolve?domain={channel}">Preview channel</a></div></body></html>'
    )


# invented content -----------------------------------------------------------------------

DESK_COUNTERS = {"subscribers": "12.4K", "photos": "310", "videos": "42", "links": "1.2K"}
DESK_COUNTERS_LATER = {"subscribers": "12.9K", "photos": "311", "videos": "42", "links": "1.21K"}

SHIP_TEXT = (
    'Reports say the <b>AI hotline</b> between the two navies was tested after the '
    '<a href="https://example-news.test/ship-boarding" target="_blank" rel="noopener">ship boarding</a> scare.'
    "<br/><br/>More at the link."
)
SHIP_TEXT_EDITED = SHIP_TEXT.replace("was tested", "was never used")


def desk_messages(edited: bool = False, later: bool = False) -> dict[int, str]:
    """Posts 1004 to 1016 of the example desk. Those before 1007 are older than 24 h."""
    v = (lambda a, b: b) if later else (lambda a, b: a)
    return {
        1004: message_html(CH, 1004, "Old notice about the schedule.", "2026-11-02T08:00:00+00:00", v("900", "905")),
        1005: message_html(CH, 1005, "Another old post.", "2026-11-02T18:30:00+00:00", v("1.1K", "1.1K")),
        1006: message_html(
            CH, 1006, "Just outside the window.", "2026-11-03T11:59:00+00:00", v("2K", "2.1K")
        ),
        1007: message_html(
            CH,
            1007,
            "Inside the window: the first mention of an <b>AI hotline</b>.",
            "2026-11-03T12:30:00+00:00",
            v("3.4K", "3.6K"),
            photos=2,
        ),
        1008: message_html(CH, 1008, None, "2026-11-03T13:00:00+00:00", v("1K", "1K"), video="0:42"),
        1009: message_html(
            CH, 1009, "A pinned notice", "2026-11-03T13:05:00+00:00", v("10", "10"), service=True
        ),
        1010: message_html(
            CH,
            1010,
            "Forwarded analysis of the <b>Chinese ship</b> story.",
            "2026-11-03T15:00:00+00:00",
            v("5.5K", "6K"),
            forwarded=("Other Desk", "https://t.me/otherdesk/77"),
        ),
        1011: message_html(
            CH,
            1011,
            "Reply with context.",
            "2026-11-03T16:00:00+00:00",
            v("800", "820"),
            reply=(f"{CH}/1007", "Inside the window: the first mention of an AI hotline."),
        ),
        1012: message_html(
            CH,
            1012,
            "Podcast episode",
            "2026-11-03T18:00:00+00:00",
            v("600", "640"),
            document="Episode 12: the hotline",
        ),
        1013: message_html(
            CH,
            1013,
            "This post will be deleted later.",
            "2026-11-03T20:00:00+00:00",
            v("300", "300"),
        ),
        1014: message_html(
            CH,
            1014,
            SHIP_TEXT_EDITED if edited else SHIP_TEXT,
            "2026-11-04T06:00:00+00:00",
            v("7.2K", "9.1K"),
            link_preview=(
                "https://example-news.test/ship-boarding",
                "Example News",
                "Navy ship boarding scare explained",
                "What happened and what the hotline is for.",
            ),
        ),
        1015: message_html(
            CH, 1015, "Signed column.", "2026-11-04T09:00:00+00:00", v("1.5K", "1.6K"), author="Editor"
        ),
        1016: message_html(
            CH,
            1016,
            "Latest: <b>AI hotline</b> and the <b>Chinese ship</b>, both in one post.",
            "2026-11-04T11:30:00+00:00",
            v("2.3K", "4K"),
        ),
    }


def desk_page1(edited: bool = False, later: bool = False, deleted: bool = False) -> str:
    msgs = desk_messages(edited, later)
    ids = [i for i in range(1010, 1017) if not (deleted and i == 1013)]
    return page_html(
        CH,
        "Example News Desk",
        "An invented channel for the tests.<br/>Nothing here is real.",
        DESK_COUNTERS_LATER if later else DESK_COUNTERS,
        [msgs[i] for i in ids],
        before=1010,
        verified=True,
    )


def desk_page2(later: bool = False) -> str:
    msgs = desk_messages(later=later)
    return page_html(
        CH,
        "Example News Desk",
        "An invented channel for the tests.<br/>Nothing here is real.",
        DESK_COUNTERS_LATER if later else DESK_COUNTERS,
        [msgs[i] for i in range(1004, 1010)],
        before=1004,
        after=1009,
        verified=True,
    )


def desk_search_page() -> str:
    msgs = desk_messages()
    return page_html(
        CH,
        "Example News Desk",
        "An invented channel for the tests.",
        DESK_COUNTERS,
        [msgs[1007], msgs[1016], message_html(CH, 980, "An older <b>AI hotline</b> post found by search.", "2026-10-20T10:00:00+00:00", "15K")],
        query="AI+hotline",
    )


RU_TEXT = (
    "Новый выпуск: <b>горячая линия</b> между флотами и инцидент с кораблём.<br/>"
    '<a href="https://primer.test/статья" target="_blank" rel="noopener">Читать</a>'
)


def ru_page() -> str:
    return page_html(
        RU,
        "Канал Пример",
        "Выдуманный канал для тестов.",
        {"subscribers": "2 345", "links": "12"},
        [
            message_html(RU, 55, RU_TEXT, "2026-11-04T08:00:00+00:00", "4.1K", title="Канал Пример"),
            message_html(
                RU,
                56,
                "Фото дня",
                "2026-11-04T10:00:00+00:00",
                "3K",
                title="Канал Пример",
                photos=1,
                forwarded=("Example News Desk", f"https://t.me/{CH}/1014"),
            ),
        ],
    )


# fixtures -----------------------------------------------------------------------------------


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


def redirect_to(url: str) -> httpx.Response:
    return httpx.Response(302, headers={"location": url})


@pytest.fixture
def routes() -> dict:
    return {
        channel_url(CH): html_response(desk_page1().encode()),
        channel_url(CH, before=1010): html_response(desk_page2().encode()),
        channel_url(CH, q="AI hotline"): html_response(desk_search_page().encode()),
        embed_url(CH, 1016): html_response(embed_html(desk_messages()[1016]).encode()),
        embed_url(CH, 1014): html_response(embed_html(desk_messages(edited=True)[1014]).encode()),
        embed_url(CH, 999999): html_response(
            embed_html(
                '<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message_error">Post not found</div></div>'
            ).encode()
        ),
        channel_url(RU): html_response(ru_page().encode()),
        channel_url(PRIVATE): redirect_to(f"https://t.me/{PRIVATE}"),
        f"https://t.me/{PRIVATE}": html_response(no_preview_html(PRIVATE).encode()),
    }


def make_collector(data_dir: Path, routes: dict, now: datetime = NOW) -> TelegramCollector:
    conn = store.connect(data_dir / "ttw.db")
    return TelegramCollector(
        conn=conn, fetcher=make_fetcher(routes, now=lambda: now), data_dir=data_dir, now=now
    )


@pytest.fixture
def col(data_dir, routes) -> TelegramCollector:
    c = make_collector(data_dir, routes)
    yield c
    c.conn.close()


@pytest.fixture
def watched(col) -> TelegramCollector:
    col.add_term('"AI hotline"', "ship-story")
    col.add_term('"Chinese ship"', "ship-story")
    col.add_term("hotline navies", "ship-story")
    col.add_channel(CH, "ship-story")
    col.add_channel(RU, "ship-story")
    return col
