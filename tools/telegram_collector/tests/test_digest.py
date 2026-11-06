from datetime import timedelta

from ttw_telegram.preview import channel_url

from ttw_core.testing import html_response

from .conftest import CH, NOW, RU, desk_page1, desk_page2, make_collector


def test_digest_sections_and_file(watched, data_dir):
    watched.pull("ship-story", since_seconds=86400)
    body, params, counts = watched.digest_markdown("ship-story", since_seconds=86400)
    assert body.startswith("## Set: ship-story")
    assert "11 posts between 2026-11-03T12:00:00Z and 2026-11-04T12:00:00Z; 2 channels, 3 terms" in body
    assert "### Channels" in body and f"| @{CH} | Example News Desk | 12400 |" in body
    assert f"| @{RU} | Канал Пример |  |" in body  # "2 345" is not a count the preview format uses
    assert "### Posts per hour" in body and "2026-11-03T12:00:00Z |" in body
    assert '#### `"AI hotline"` (3)' in body and '#### `"Chinese ship"` (2)' in body
    assert "#### `hotline navies` (1)" in body
    assert f"- **@{CH}** 2026-11-04T11:30:00Z: Latest: AI hotline and the Chinese ship, both in one post." in body
    assert f"views 2.3K. [link](https://t.me/{CH}/1016)" in body
    assert "### Top 10 by views" in body and body.index("1. **@examplenewsdesk** 2026-11-04T06:00:00Z") > 0
    assert "### Forwarded from" in body and "| Other Desk | 1 |" in body and "| Example News Desk | 1 |" in body
    assert "forwarded from Other Desk" in body and f"reply to {CH}/1007" in body
    assert "(no text, media only)" in body  # the video-only post
    assert "### Edited posts" in body and "(none seen in the window)" in body
    assert "### Posts no longer shown" in body and "(none noticed in the window)" in body
    assert "(no post has two readings yet; pull again later)" in body
    assert chr(0x2014) not in body
    assert params["set"] == "ship-story" and params["window"] == "1d"
    assert counts == {
        "sets": 1,
        "posts in window": 11,
        "posts matching a term": 4,
        "edited posts": 0,
        "posts no longer shown": 0,
        "movers": 0,
    }
    path = watched.write_digest("ship-story", since_seconds=86400)
    assert path == data_dir / "reports" / "telegram-collector" / "2026-11-04_digest-ship-story.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Telegram digest: ship-story\n\n- Tool: `telegram-collector`")
    assert "All times are UTC unless labelled local." in text


def test_digest_after_a_later_pull_lists_edits_missing_and_movers(data_dir, routes):
    col = make_collector(data_dir, routes)
    col.add_term('"AI hotline"', "s")
    col.add_channel(CH, "s")
    col.pull("s", since_seconds=86400)
    col.conn.close()
    later = NOW + timedelta(hours=2)
    routes[channel_url(CH)] = html_response(desk_page1(edited=True, later=True, deleted=True).encode())
    routes[channel_url(CH, before=1010)] = html_response(desk_page2(later=True).encode())
    col = make_collector(data_dir, routes, now=later)
    col.pull("s", since_seconds=86400)
    body, _, counts = col.digest_markdown("s", since_seconds=86400)
    assert counts["edited posts"] == 1 and counts["posts no longer shown"] == 1 and counts["movers"] >= 1
    assert f"| @{CH} | Example News Desk | 12900 | +500 since 2026-11-04T12:00:00Z | 7 |" in body
    assert f"- **@{CH}** {CH}/1014 edited (text) by 2026-11-04T14:00:00Z: was: Reports say the AI hotline between the two navies was tested" in body
    assert "now: Reports say the AI hotline between the two navies was never used" in body
    assert f"- **@{CH}** {CH}/1013 posted 2026-11-03T20:00:00Z, not shown since 2026-11-04T14:00:00Z: This post will be deleted later." in body
    assert "+1900 since 2026-11-04T12:00:00Z (was 7200, now 9100)" in body


def test_digest_all_sets_and_empty_watchlist(col, data_dir):
    body, params, counts = col.digest_markdown()
    assert body.startswith("No sets on the watchlist.") and counts["sets"] == 0
    col.add_term("x", "a")
    col.add_term("y", "b")
    body, params, counts = col.digest_markdown(since_seconds=3600)
    assert body.count("## Set: ") == 2 and params["set"] == "all sets" and params["window"] == "1h"
    assert col.write_digest().name == "2026-11-04_digest-all.md"
