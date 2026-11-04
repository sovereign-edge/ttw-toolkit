"""The local provider against a temp database seeded through the tools' own schemas."""

from __future__ import annotations

import json
from pathlib import Path

from ttw_cite.providers.local import LocalProvider, embed_urls, mentions, telegram_urls
from ttw_story import MIGRATIONS as STORY_MIGRATIONS
from ttw_story.search import Search
from ttw_trace.core import MIGRATIONS as TRACE_MIGRATIONS

from ttw_core import store

from .conftest import GIZMODO, NOW, ORIGIN, origin_info

BSKY_MIGRATIONS = Path(__import__("ttw_bsky.core", fromlist=["MIGRATIONS"]).MIGRATIONS)
REDDIT_MIGRATIONS = Path(__import__("ttw_reddit.core", fromlist=["MIGRATIONS"]).MIGRATIONS)
WATCH_MIGRATIONS = Path(__import__("ttw_watch.core", fromlist=["MIGRATIONS"]).MIGRATIONS)
TELEGRAM_MIGRATIONS = Path(__import__("ttw_telegram.core", fromlist=["MIGRATIONS"]).MIGRATIONS)


def _seed(data_dir: Path):
    conn = store.connect(data_dir / "ttw.db")
    store.migrate(
        conn,
        [BSKY_MIGRATIONS, REDDIT_MIGRATIONS, WATCH_MIGRATIONS, TRACE_MIGRATIONS, STORY_MIGRATIONS],
    )
    embed = json.dumps(
        {
            "$type": "app.bsky.embed.external#view",
            "external": {
                "uri": "https://pickup-a.test/ai-hallucination-almost-started-a-war",
                "title": "x",
            },
        }
    )
    conn.executemany(
        """INSERT INTO bsky_posts(uri, cid, author_did, author_handle, created_at, indexed_at, text,
                                  lang, embed_json, first_seen_at, raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        [
            (
                "at://did:plc:a/app.bsky.feed.post/1",
                "c1",
                "did:plc:a",
                "a.bsky.social",
                "2026-09-19T01:00:00Z",
                None,
                "This is wild "
                + ORIGIN
                + "?utm_source=bsky and the pickup https://pickup-b.test/us-nearly-boarded-chinese-ship-report/",
                "en",
                embed,
                "2026-09-19T01:00:00Z",
                "{}",
            ),
            (
                "at://did:plc:b/app.bsky.feed.post/2",
                "c2",
                "did:plc:b",
                "b.bsky.social",
                "2026-09-19T02:00:00Z",
                None,
                "According to CNN the ship was Chinese https://retell.test/story https://bsky.app/profile/x/post/y",
                "en",
                None,
                "2026-09-19T02:00:00Z",
                "{}",
            ),
            (
                "at://did:plc:c/app.bsky.feed.post/3",
                "c3",
                "did:plc:c",
                "c.bsky.social",
                "2026-09-19T03:00:00Z",
                None,
                "Unrelated post about weather https://weather.test/today",
                "en",
                None,
                "2026-09-19T03:00:00Z",
                "{}",
            ),
        ],
    )
    conn.executemany(
        """INSERT INTO reddit_posts(id, subreddit, title, author, created_utc, url, permalink, selftext,
                                    is_self, first_seen_at, raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        [
            (
                "r1",
                "worldnews",
                "US military nearly boarded Chinese ship after AI chatbot produced false intelligence",
                "u",
                "2026-09-18T20:00:00Z",
                ORIGIN,
                "/r/worldnews/comments/r1/x/",
                "",
                0,
                "2026-09-19T00:00:00Z",
                "{}",
            ),
            (
                "r2",
                "geopolitics",
                "Discussion of the CNN report",
                "u",
                "2026-09-19T05:00:00Z",
                "https://www.reddit.com/r/geopolitics/comments/r2/x/",
                "/r/geopolitics/comments/r2/x/",
                "CNN reported it; see also https://gizmodo.com/almost-started-a-war-us-military-nearly-boarded-a-chinese-ship-based-on-bad-intel-from-ai-2000814290",
                1,
                "2026-09-19T05:00:00Z",
                "{}",
            ),
            (
                "r3",
                "cats",
                "Cats",
                "u",
                "2026-09-19T05:00:00Z",
                "https://cats.test/1",
                "/r/cats/comments/r3/x/",
                "",
                0,
                "2026-09-19T05:00:00Z",
                "{}",
            ),
        ],
    )
    conn.execute(
        "INSERT INTO trace_cases(slug, origin_url, created_at) VALUES (?,?,?)",
        (
            "ai-ship",
            "http://cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship/",
            "2026-09-24T00:00:00Z",
        ),
    )
    conn.execute(
        """INSERT INTO trace_pickups(case_id, url, title, outlet, lang, country, first_seen_utc,
                                     source_provider, created_at) VALUES (1,?,?,?,?,?,?,?,?)""",
        (
            "https://truthout.test/report",
            "Report: AI intel",
            "truthout.test",
            "en",
            "United States",
            "2026-09-21T19:30:00Z",
            "gdelt",
            "2026-09-24T00:00:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO trace_cases(slug, origin_url, created_at) VALUES (?,?,?)",
        ("other", "https://other.test/story", "2026-09-24T00:00:00Z"),
    )
    conn.execute(
        """INSERT INTO trace_pickups(case_id, url, outlet, source_provider, created_at)
           VALUES (2, 'https://unrelated.test/p', 'unrelated.test', 'gdelt', '2026-09-24T00:00:00Z')"""
    )
    # tracked URLs: one whose text names CNN in an attribution, one that does not
    from ttw_archiver.core import Archiver

    arch = Archiver(conn=conn, data_dir=data_dir, now=NOW)
    saved = data_dir / "s.html"
    saved.write_bytes(
        b"<html><body><article><p>"
        + b"The US military nearly boarded a ship, according to CNN. " * 6
        + b"</p></article></body></html>"
    )
    arch.import_file(saved, "https://tracked.test/citing-page", captured_at="2026-09-20T00:00:00Z")
    saved.write_bytes(
        b"<html><body><article><p>"
        + b"A page about football and nothing else at all. " * 6
        + b"</p></article></body></html>"
    )
    arch.import_file(saved, "https://tracked.test/football", captured_at="2026-09-20T00:00:00Z")
    arch.track(GIZMODO)  # tracked, no capture: cannot be scanned, but is not an error
    conn.execute(
        """INSERT INTO watch_items(source, url, title, lang, published_at, first_seen_at, status)
           VALUES ('mfa_en', 'https://mfa.test/press/1', 'Spokesperson responds to report by CNN', 'en',
                   '2026-09-19T09:00:00Z', '2026-09-19T10:00:00Z', 'new')"""
    )
    conn.execute(
        """INSERT INTO watch_items(source, url, title, lang, published_at, first_seen_at, status)
           VALUES ('mfa_en', 'https://mfa.test/press/2', 'Weather notice', 'en',
                   '2026-09-19T09:00:00Z', '2026-09-19T10:00:00Z', 'new')"""
    )
    conn.commit()
    return conn


def test_mentions_and_embed_urls():
    o = origin_info()
    assert mentions("see " + ORIGIN, [o]) == "url"
    assert mentions("see https://web.archive.org/web/2026/" + ORIGIN, [o]) == "url"
    assert (
        mentions(
            "US military nearly boarded Chinese ship after AI chatbot produced false intelligence",
            [o],
        )
        == "headline"
    )
    assert mentions("CNN reported the thing.", [o]) == "attribution"
    assert mentions("nothing here", [o]) is None and mentions(None, [o]) is None
    assert embed_urls(None) == [] and embed_urls("not json") == []
    assert embed_urls(
        '{"external": {"uri": "https://a.test/x"}, "media": [{"uri": "https://b.test/y"}], "cid": "bafy"}'
    ) == ["https://a.test/x", "https://b.test/y"]


def test_local_provider_finds_candidates_from_every_source(data_dir):
    conn = _seed(data_dir)
    o = origin_info()
    out = LocalProvider(conn, data_dir).discover([o], 14, ["en"], NOW)
    assert out.errors == []
    by_url = {c.url: c for c in out.candidates}
    # Bluesky: the pickup linked in text and the embed's external link; not the origin, not bsky.app
    assert "https://pickup-b.test/us-nearly-boarded-chinese-ship-report/" in by_url
    assert "https://pickup-a.test/ai-hallucination-almost-started-a-war" in by_url
    assert (
        by_url["https://retell.test/story"].query.startswith("bsky_post at://did:plc:b/")
        and "(attribution)" in by_url["https://retell.test/story"].query
    )
    assert (
        by_url["https://pickup-a.test/ai-hallucination-almost-started-a-war"].first_seen_utc
        == "2026-09-19T01:00:00Z"
    )
    assert not any("weather.test" in u or "bsky.app" in u or "cnn.com" in u for u in by_url)
    # Reddit: the linked article of a post whose title is the headline is the origin (dropped);
    # the self post's selftext link to Gizmodo is kept
    assert GIZMODO in by_url and by_url[GIZMODO].query == "reddit_post r2 (attribution)"
    assert not any("cats.test" in u for u in by_url)
    # propagation pickups of the case whose origin matches, not of other cases
    assert by_url["https://truthout.test/report"].query == "trace_pickup 1 (case ai-ship)"
    assert by_url["https://truthout.test/report"].outlet == "truthout.test"
    assert "https://unrelated.test/p" not in by_url
    # tracked URLs whose captured text mentions the origin
    assert by_url["https://tracked.test/citing-page"].query == "tracked_url 1 (attribution)"
    assert "https://tracked.test/football" not in by_url
    # official items
    assert by_url["https://mfa.test/press/1"].query == "watch_item 1 (attribution)"
    assert "https://mfa.test/press/2" not in by_url
    scans = {s.query: s.hits for s in out.searches}
    assert scans["scan bsky_posts"] == 3 and scans["scan reddit_posts"] == 1
    assert scans["scan trace_pickups"] == 1 and scans["scan tracked_urls"] == 1
    assert scans["scan watch_items"] == 1
    # the search index is empty, so the search queries report zero hits, not errors
    assert scans["search 'according to CNN'"] == 0

    # index, then the full-text search adds the capture URL of the citing page as a hit
    Search(conn=conn, data_dir=data_dir, now=NOW).index()
    out2 = LocalProvider(conn, data_dir).discover([o], 14, ["en"], NOW)
    scans2 = {s.query: s.hits for s in out2.searches}
    assert scans2["search 'according to CNN'"] >= 1
    hits = [c for c in out2.candidates if c.query.startswith("search 'according to CNN'")]
    assert any(c.url == "https://tracked.test/citing-page" for c in hits)
    conn.close()


def test_local_provider_on_empty_database(data_dir):
    conn = store.connect(data_dir / "ttw.db")
    store.migrate(conn)
    out = LocalProvider(conn, data_dir).discover([origin_info()], 14, ["en"], NOW)
    assert out.candidates == [] and out.errors == [] and out.searches == []
    conn.close()


def test_local_provider_scans_telegram_posts(data_dir):
    conn = _seed(data_dir)
    store.migrate(conn, [TELEGRAM_MIGRATIONS])
    links = json.dumps([{"url": "https://pickup-c.test/hotline-explainer", "text": "explainer"}])
    media = json.dumps({"link_preview": {"url": "https://pickup-d.test/preview", "title": "x"}})
    conn.executemany(
        "INSERT INTO telegram_posts(ref, channel, post_id, posted_at, text, links_json, media_json, "
        "first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (
                "kanal/1",
                "kanal",
                1,
                "2026-09-19T04:00:00Z",
                "Read the CNN piece " + ORIGIN + " and the pickup https://pickup-e.test/in-text",
                links,
                media,
                "2026-09-19T04:00:00Z",
                "2026-09-19T04:00:00Z",
            ),
            (
                "kanal/2",
                "kanal",
                2,
                "2026-09-19T05:00:00Z",
                "Weather today https://weather.test/kanal",
                None,
                None,
                "2026-09-19T05:00:00Z",
                "2026-09-19T05:00:00Z",
            ),
        ],
    )
    conn.commit()
    o = origin_info()
    out = LocalProvider(conn, data_dir).discover([o], 14, ["en"], NOW)
    by_url = {c.url: c for c in out.candidates}
    for url in (
        "https://pickup-c.test/hotline-explainer",
        "https://pickup-d.test/preview",
        "https://pickup-e.test/in-text",
    ):
        assert by_url[url].query == "telegram_post kanal/1 (url)", url
        assert by_url[url].first_seen_utc == "2026-09-19T04:00:00Z"
    assert not any("weather.test/kanal" in u for u in by_url)
    scans = {s.query: s.hits for s in out.searches}
    assert scans["scan telegram_posts"] == 3
    assert telegram_urls("see https://a.test/x", links, media) == [
        "https://a.test/x",
        "https://pickup-c.test/hotline-explainer",
        "https://pickup-d.test/preview",
    ]
    assert telegram_urls(None, "not json", None) == []
