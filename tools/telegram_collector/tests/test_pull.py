import json

import httpx
from ttw_telegram.core import NO_PREVIEW
from ttw_telegram.preview import channel_url

from ttw_core.testing import html_response

from .conftest import (
    CH,
    PRIVATE,
    RU,
    SHIP_TEXT,
    desk_page1,
    desk_page2,
    make_collector,
    no_preview_html,
)


def _count(col, table, where="1=1"):
    return col.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]


def test_add_channel_reads_the_preview_once(col, data_dir):
    row = col.add_channel("@ExampleNewsDesk", "ship-story")
    assert row["username"] == CH and row["title"] == "Example News Desk" and row["last_error"] is None
    # the posts on that first page are stored, the channel block and counters too
    assert _count(col, "telegram_posts") == 7 and _count(col, "telegram_views") == 7
    stats = col.channel_stats(CH)
    assert len(stats) == 1 and stats[0]["subscribers"] == 12_400 and stats[0]["subscribers_raw"] == "12.4K"
    caps = col.conn.execute("SELECT * FROM captures WHERE tool = 'telegram-collector'").fetchall()
    assert len(caps) == 1 and caps[0]["note"] == f"channel {CH} on add"
    assert caps[0]["raw_path"].startswith("raw/telegram-collector/2026/11/04/")
    assert caps[0]["raw_path"].endswith(".html") and caps[0]["status"] == 200
    assert (data_dir / caps[0]["raw_path"]).read_bytes() == desk_page1().encode()
    assert "channel @examplenewsdesk: Example News Desk" in (data_dir / caps[0]["text_path"]).read_text()
    # adding again is a no-op for the watchlist and reads the page once more (evidence)
    again = col.add_channel(CH, "ship-story")
    assert again["id"] == row["id"] and _count(col, "telegram_watch_channels") == 1


def test_add_channel_without_preview_keeps_the_error(col):
    row = col.add_channel(PRIVATE, "s")
    assert row["last_error"] == NO_PREVIEW and row["title"] is None
    cap = col.conn.execute("SELECT * FROM captures ORDER BY id DESC LIMIT 1").fetchone()
    assert cap["final_url"] == f"https://t.me/{PRIVATE}" and cap["status"] == 200
    assert cap["text_path"] is None
    s = col.pull("s")
    assert s.errors == [f"{PRIVATE}: {NO_PREVIEW}"] and s.channels_pulled == 0
    assert "error" in " ".join(str(c["last_error"]) for c in col.watchlist()["s"]["channels"]) or (
        col.watchlist()["s"]["channels"][0]["last_error"] == NO_PREVIEW
    )


def test_pull_pages_back_to_the_window_and_stores_everything(watched, data_dir):
    s = watched.pull("ship-story", since_seconds=86400)
    # the add already stored page 1 of the desk and the ru page; the pull reads page 1
    # again, then page 2 (which ends before the window start), then the ru page
    assert s.errors == [] and s.channels_pulled == 2 and s.requests == 3
    # new from page 2 inside the window: 1007 and 1008 (1009 is a service message)
    assert s.new_posts == 2 and s.seen_again == 7 + 2 and s.edited_posts == 0
    assert s.missing_posts == 0
    refs = {r[0] for r in watched.conn.execute("SELECT ref FROM telegram_posts")}
    assert f"{CH}/1006" not in refs and f"{CH}/1007" in refs and f"{CH}/1009" not in refs
    assert f"{RU}/55" in refs and f"{RU}/56" in refs
    row = watched.conn.execute("SELECT * FROM telegram_posts WHERE ref = ?", (f"{CH}/1014",)).fetchone()
    assert row["posted_at"] == "2026-11-04T06:00:00Z" and row["lang"] == "en"
    assert row["text"].startswith("Reports say the AI hotline")
    assert json.loads(row["links_json"])[0]["url"] == "https://example-news.test/ship-boarding"
    assert json.loads(row["media_json"])["link_preview"]["site_name"] == "Example News"
    assert row["first_seen_at"] == "2026-11-04T12:00:00Z" and row["capture_id"] is not None
    ru = watched.conn.execute("SELECT * FROM telegram_posts WHERE ref = ?", (f"{RU}/55",)).fetchone()
    assert ru["lang"] == "ru" and "горячая линия" in ru["text"]
    fwd = watched.conn.execute("SELECT * FROM telegram_posts WHERE ref = ?", (f"{RU}/56",)).fetchone()
    assert fwd["forwarded_from"] == "Example News Desk" and fwd["forwarded_from_url"] == f"https://t.me/{CH}/1014"
    # views: one row per post per read time (the add and the pull share the clock)
    assert _count(watched, "telegram_views") == _count(watched, "telegram_posts")
    v = watched.conn.execute("SELECT * FROM telegram_views WHERE ref = ?", (f"{CH}/1014",)).fetchone()
    assert v["views"] == 7200 and v["views_raw"] == "7.2K" and v["capture_id"] is not None
    # term matches: "AI hotline" on 1007, 1014, 1016; "Chinese ship" on 1010, 1016;
    # "hotline navies" on 1014
    pairs = {
        (r["ref"], r["query"])
        for r in watched.conn.execute(
            "SELECT m.ref, t.query FROM telegram_matches m JOIN telegram_watch_terms t ON t.id = m.term_id"
        )
    }
    assert pairs == {
        (f"{CH}/1007", '"AI hotline"'),
        (f"{CH}/1014", '"AI hotline"'),
        (f"{CH}/1016", '"AI hotline"'),
        (f"{CH}/1010", '"Chinese ship"'),
        (f"{CH}/1016", '"Chinese ship"'),
        (f"{CH}/1014", "hotline navies"),
    }
    assert s.matches == 1  # 1007 is the only match not already recorded on add
    notes = [r[0] for r in watched.conn.execute("SELECT note FROM captures ORDER BY id")]
    assert notes == [
        f"channel {CH} on add",
        f"channel {RU} on add",
        f"channel {CH} page 1",
        f"channel {CH} page 2",
        f"channel {RU} page 1",
    ]
    page2 = watched.conn.execute("SELECT * FROM captures WHERE note = ?", (f"channel {CH} page 2",)).fetchone()
    assert page2["requested_url"] == channel_url(CH, before=1010)
    assert (data_dir / page2["raw_path"]).read_bytes() == desk_page2().encode()


def test_wide_window_follows_every_page(watched, routes):
    routes[channel_url(CH, before=1004)] = html_response(b"<html><body></body></html>")
    s = watched.pull("ship-story", since_seconds=7 * 86400)
    # page 1, page 2, page 3 (empty, stops), ru
    assert s.requests == 4 and s.errors == []
    assert s.new_posts == 2 + 3  # 1007, 1008 and the three older posts
    assert _count(watched, "telegram_posts", f"channel = '{CH}'") == 12


def test_repeated_pull_is_idempotent_and_views_series_grows_with_time(watched):
    watched.pull("ship-story", since_seconds=86400)
    n_posts = _count(watched, "telegram_posts")
    s2 = watched.pull("ship-story", since_seconds=86400)
    assert s2.new_posts == 0 and s2.seen_again == 11 and s2.matches == 0
    assert _count(watched, "telegram_posts") == n_posts
    assert _count(watched, "telegram_views") == n_posts  # same clock, same snapshot time
    assert _count(watched, "telegram_channel_stats") == 2


def test_later_pull_records_edit_missing_and_counter_changes(data_dir, routes):
    from datetime import timedelta

    from .conftest import NOW

    col = make_collector(data_dir, routes)
    col.add_term('"AI hotline"', "s")
    col.add_channel(CH, "s")
    col.pull("s", since_seconds=86400)
    col.conn.close()
    # two hours later the desk edited 1014, deleted 1013, and the counters moved
    later = NOW + timedelta(hours=2)
    routes[channel_url(CH)] = html_response(desk_page1(edited=True, later=True, deleted=True).encode())
    routes[channel_url(CH, before=1010)] = html_response(desk_page2(later=True).encode())
    col = make_collector(data_dir, routes, now=later)
    s = col.pull("s", since_seconds=86400)
    assert s.errors == [] and s.edited_posts == 1 and s.missing_posts == 1 and s.new_posts == 0
    edit = col.edits()[0]
    assert edit["ref"] == f"{CH}/1014" and edit["seen_at"] == "2026-11-04T14:00:00Z"
    assert "was tested" in edit["old_text"] and "was never used" in edit["new_text"]
    post = col.conn.execute("SELECT * FROM telegram_posts WHERE ref = ?", (f"{CH}/1014",)).fetchone()
    assert "was never used" in post["text"] and post["last_seen_at"] == "2026-11-04T14:00:00Z"
    gone = col.missing()
    assert [g["ref"] for g in gone] == [f"{CH}/1013"] and gone[0]["missing_since"] == "2026-11-04T14:00:00Z"
    # views series: two rows for 1014 now, and the mover list reports the rise
    rows = col.posts("s", since_seconds=86400)
    movers = col.movers(rows)
    assert movers[0]["ref"] == f"{CH}/1014" and movers[0]["delta"] == 9100 - 7200
    assert movers[0]["previous_at"] == "2026-11-04T12:00:00Z"
    change = col.subscriber_change(CH)
    assert change["subscribers"] == 12_900 and change["delta"] == 500
    # the post row's stored text comes back: a third read with the original wording is
    # recorded as another edit, and the deleted post reappearing clears its mark
    routes[channel_url(CH)] = html_response(desk_page1(later=True).encode())
    col = make_collector(data_dir, routes, now=later + timedelta(hours=1))
    s = col.pull("s", since_seconds=86400)
    assert s.edited_posts == 1 and s.missing_posts == 0
    assert col.missing() == [] and len(col.edits()) == 2
    assert SHIP_TEXT.startswith("Reports say") and "was tested" in col.conn.execute(
        "SELECT text FROM telegram_posts WHERE ref = ?", (f"{CH}/1014",)
    ).fetchone()[0]


def test_refusal_and_network_error_are_recorded_not_raised(watched, routes, data_dir):
    routes[channel_url(CH)] = httpx.Response(403, content=b"<html>blocked</html>", headers={"content-type": "text/html"})
    routes[channel_url(RU)] = httpx.ConnectError("no route")
    s = watched.pull("ship-story", since_seconds=86400)
    assert s.channels_pulled == 0 and len(s.errors) == 2
    assert s.errors[0].startswith(f"{CH}: refused: site returned 403")
    assert "ConnectError" in s.errors[1]
    caps = watched.conn.execute("SELECT * FROM captures WHERE note LIKE 'channel % page 1' ORDER BY id").fetchall()
    assert [c["status"] for c in caps] == [403, None]
    assert (data_dir / caps[0]["raw_path"]).read_bytes() == b"<html>blocked</html>"
    assert caps[0]["text_path"] is None
    wl = watched.watchlist()["ship-story"]["channels"]
    assert wl[0]["last_error"].startswith("refused") and "ConnectError" in wl[1]["last_error"]
    # a later good read clears the error
    routes[channel_url(CH)] = html_response(desk_page1().encode())
    watched.pull("ship-story", since_seconds=86400)
    assert watched.watchlist()["ship-story"]["channels"][0]["last_error"] is None


def test_no_preview_page_on_pull(col, routes):
    col.add_channel(CH, "s")
    routes[channel_url(CH)] = httpx.Response(302, headers={"location": f"https://t.me/{CH}"})
    routes[f"https://t.me/{CH}"] = html_response(no_preview_html(CH).encode())
    s = col.pull("s")
    assert s.errors == [f"{CH}: {NO_PREVIEW}"]
    assert _count(col, "telegram_posts") == 7  # what the add stored stays


def test_posts_by_set_window_and_channel(watched):
    watched.pull("ship-story", since_seconds=86400)
    rows = watched.posts("ship-story", since_seconds=86400)
    assert [r["ref"] for r in rows][:3] == [f"{CH}/1016", f"{RU}/56", f"{CH}/1015"]
    assert len(rows) == 11
    top = rows[0]
    assert top["views"] == 2300 and top["channel_title"] == "Example News Desk"
    assert top["terms"] == '"AI hotline"\n"Chinese ship"' and top["edits"] == 0
    assert [r["ref"] for r in watched.posts(channel="@ExampleNewsDesk", since_seconds=3600)] == [f"{CH}/1016"]
    assert watched.posts("nope") == []
    # a set with only a term still owns the posts that term matched, once a pull of
    # any set has read them (every post is matched against every term)
    watched.add_term('"Chinese ship"', "second")
    assert watched.posts("second") == []  # matches are recorded per term id on pull
    assert watched.pull("second", since_seconds=86400).requests == 0  # no channels in it
    watched.pull("ship-story", since_seconds=86400)
    assert {r["ref"] for r in watched.posts("second")} == {f"{CH}/1010", f"{CH}/1016"}
    chans = watched.channels()
    assert [c["username"] for c in chans] == [CH, RU]
    assert chans[0]["posts"] == 9 and chans[0]["subscribers_raw"] == "12.4K" and chans[0]["sets"] == "ship-story"
