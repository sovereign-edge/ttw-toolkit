import pytest
from ttw_telegram.preview import channel_url, embed_url

from ttw_core.testing import html_response

from .conftest import CH, desk_messages, embed_html


def test_search_stores_hits_and_links_the_exact_term(watched):
    s = watched.search("@ExampleNewsDesk", "AI hotline")
    assert s.channel == CH and s.errors == [] and s.requests == 1
    # the search page shows 1007 (new), 1016 (seen on add) and the old 980 (new)
    assert s.posts_seen == 3 and s.new_posts == 2
    old = watched.conn.execute("SELECT * FROM telegram_posts WHERE ref = ?", (f"{CH}/980",)).fetchone()
    assert old["posted_at"] == "2026-10-20T10:00:00Z" and old["text"].startswith("An older AI hotline")
    cap = watched.conn.execute("SELECT * FROM captures ORDER BY id DESC LIMIT 1").fetchone()
    assert cap["requested_url"] == channel_url(CH, q="AI hotline")
    assert cap["note"] == f"search {CH} 'AI hotline' page 1"
    # "AI hotline" is not a watch term verbatim (the term is quoted), so no match row
    assert watched.conn.execute("SELECT COUNT(*) FROM telegram_matches WHERE ref = ?", (f"{CH}/980",)).fetchone()[0] == 0
    watched.add_term("AI hotline", "ship-story")
    s = watched.search(CH, "AI hotline")
    assert s.new_posts == 0 and s.posts_seen == 3
    assert watched.conn.execute("SELECT COUNT(*) FROM telegram_matches WHERE ref = ?", (f"{CH}/980",)).fetchone()[0] == 1


def test_search_follows_pages_and_reports_errors(watched, routes):
    from .conftest import DESK_COUNTERS, desk_search_page, message_html, page_html

    first = desk_search_page().replace(
        '<section class="tgme_channel_history js-message_history">',
        '<section class="tgme_channel_history js-message_history">'
        f'<a href="/s/{CH}?q=AI+hotline&before=980" class="tme_messages_more js-messages_more" data-before="980"></a>',
    )
    routes[channel_url(CH, q="AI hotline")] = html_response(first.encode())
    routes[channel_url(CH, q="AI hotline", before=980)] = html_response(
        page_html(CH, "t", "d", DESK_COUNTERS, [message_html(CH, 700, "Very old AI hotline note", "2026-08-01T00:00:00+00:00", "1")]).encode()
    )
    s = watched.search(CH, "AI hotline", pages=3)
    assert s.requests == 2 and s.posts_seen == 4 and s.new_posts == 3
    with pytest.raises(ValueError):
        watched.search(CH, "   ")
    from .conftest import redirect_to

    routes[channel_url("privatechan", q="x")] = redirect_to("https://t.me/privatechan")
    s = watched.search("privatechan", "x")
    assert s.requests == 1 and len(s.errors) == 1 and "no public web preview" in s.errors[0]


def test_post_capture_new_seen_and_edited(watched, routes):
    p = watched.post(f"https://t.me/{CH}/1016")
    assert p.ref == f"{CH}/1016" and not p.new and not p.edited and p.capture_id is not None
    cap = watched.conn.execute("SELECT * FROM captures WHERE id = ?", (p.capture_id,)).fetchone()
    assert cap["requested_url"] == embed_url(CH, 1016) and cap["note"] == f"post {CH}/1016"
    assert "examplenewsdesk/1016" in open(watched.data_dir / cap["text_path"], encoding="utf-8").read()
    # the embed route for 1014 carries the edited wording
    p = watched.post(f"{CH}/1014")
    assert p.edited and not p.new
    assert len(watched.edits()) == 1
    # a post from a channel never watched
    routes[embed_url("someoneelse", 3)] = html_response(
        embed_html(desk_messages()[1016].replace(f"{CH}/1016", "someoneelse/3")).encode()
    )
    p = watched.post("someoneelse/3")
    assert p.new and p.ref == "someoneelse/3"
    assert watched.conn.execute("SELECT title FROM telegram_channels WHERE username = 'someoneelse'").fetchone()[0] is None


def test_post_not_found_raises(watched):
    with pytest.raises(LookupError) as exc:
        watched.post(f"{CH}/999999")
    assert "not shown by the preview" in str(exc.value)
    with pytest.raises(ValueError):
        watched.post("nonsense")
    with pytest.raises(LookupError):
        watched.post("unknownchan/5")  # 404 from the mock transport
    cap = watched.conn.execute("SELECT * FROM captures ORDER BY id DESC LIMIT 1").fetchone()
    assert cap["status"] == 404 and cap["note"] == "post unknownchan/5"
