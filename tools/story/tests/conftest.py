"""Offline fixtures: a data directory with every tool's tables and a few rows."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import ttw_archiver
import ttw_bsky
import ttw_reddit
import ttw_telegram
import ttw_trace
import ttw_watch
from ttw_story.search import Search
from ttw_story.stories import Stories

from ttw_core import store

NOW = datetime(2026, 9, 24, 12, 0, 0, tzinfo=UTC)
CNN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
GIZMODO = (
    "https://gizmodo.com/almost-started-a-war-us-military-nearly-boarded-a-chinese-ship-"
    "based-on-bad-intel-from-ai-2000814290"
)
MFA = "https://www.fmprc.gov.cn/fyrbt_673021/jzhsl_673025/202609/t20260922_12028748.shtml"
POST_A = "at://did:plc:aaaa/app.bsky.feed.post/3mwa1"
POST_B = "at://did:plc:bbbb/app.bsky.feed.post/3mwb1"
POST_C = "at://did:plc:cccc/app.bsky.feed.post/3mwc1"
POST_D = "at://did:plc:dddd/app.bsky.feed.post/3mwd1"
TG_POST = "kanalprimer/55"

CNN_TEXT = (
    "US military had close call after using AI for false intelligence report, sources say\n"
    "The report, according to one of the sources, was entirely false. But it also "
    "almost started a war with China.\n"
    "Armed members of the US military were preparing to board the ship.\n"
)
MFA_TEXT = (
    "2026年9月22日外交部发言人郭嘉昆主持例行记者会\n"
    "另据报道称，双方可能建立一个通报机制。中美元首会晤是否会公布具体措施？\n"
    "美国财长称美方提出了一个 notification mechanism 的设想。\n"
)
GIZMODO_TEXT = (
    "'Almost Started a War': US Military Nearly Boarded a Chinese Ship Based on Bad Intel From AI\n"
    f"The U.S. military planned to board a Chinese vessel, CNN reports: {CNN}\n"
)
BSKY_API_TEXT = "someone.bsky.social  2026-09-18T18:00:00Z  at://x\nAI almost started a war\n"

MIGRATION_DIRS = [
    Path(pkg.__file__).parent / "migrations"
    for pkg in (ttw_archiver, ttw_bsky, ttw_telegram, ttw_watch, ttw_reddit, ttw_trace)
]


def _write(data: Path, rel: str, text: str) -> str:
    path = data / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return rel


def seed(data: Path) -> None:
    conn = store.connect(data / "ttw.db")
    store.migrate(conn, MIGRATION_DIRS)
    caps = [
        ("archiver", CNN, "2026-09-18T17:29:10Z", "text/archiver/c1.txt", CNN_TEXT),
        ("archiver", CNN, "2026-09-19T09:00:00Z", "text/archiver/c2.txt", CNN_TEXT + "Update.\n"),
        ("official-watch", MFA, "2026-09-24T05:21:54Z", "text/official-watch/c3.txt", MFA_TEXT),
        ("archiver", GIZMODO, "2026-09-24T06:53:30Z", "text/archiver/c4.txt", GIZMODO_TEXT),
        (
            "bsky-monitor",
            "https://api.bsky.app/x",
            "2026-09-24T06:48:05Z",
            "text/bsky/c5.txt",
            BSKY_API_TEXT,
        ),
        ("archiver", "https://example.test/empty", "2026-09-24T07:00:00Z", None, ""),
    ]
    for i, (tool, url, when, rel, text) in enumerate(caps, start=1):
        if rel:
            _write(data, rel, text)
        conn.execute(
            "INSERT INTO captures(id, tool, requested_url, final_url, status, captured_at, sha256, "
            "raw_path, text_path) VALUES (?,?,?,?,?,?,?,?,?)",
            (i, tool, url, url, 200, when, f"{i:064x}", f"raw/{tool}/{i}.html", rel),
        )
    conn.execute(
        "INSERT INTO tracked_urls(id, url, label, created_at, last_capture_at) VALUES (1,?,?,?,?)",
        (CNN, "cnn-ai-ship", "2026-09-18T17:29:10Z", "2026-09-19T09:00:00Z"),
    )
    conn.execute(
        "INSERT INTO tracked_urls(id, url, label, created_at) VALUES (2,?,?,?)",
        (GIZMODO, "gizmodo-ai-ship", "2026-09-24T06:53:30Z"),
    )
    conn.executemany(
        "INSERT INTO archiver_captures(capture_id, tracked_id, kind) VALUES (?,?,?)",
        [(1, 1, "manual_import"), (2, 1, "fetch"), (4, 2, "fetch")],
    )
    conn.execute(
        "INSERT INTO text_diffs(tracked_id, from_capture, to_capture, changed, added_chars, "
        "removed_chars, unified_diff, created_at) VALUES (1,1,2,1,8,0,'+Update.','2026-09-19T09:00:01Z')"
    )
    conn.execute(
        "INSERT INTO wayback_snapshots(tracked_id, capture_id, archive_url, archived_at, kind, "
        "created_at) VALUES (1,1,?,?,?,?)",
        (
            "http://web.archive.org/web/20260918172910/" + CNN,
            "2026-09-18T17:29:10Z",
            "earliest",
            "2026-09-24T06:53:21Z",
        ),
    )
    posts = [
        (
            POST_A,
            "alice.bsky.social",
            "2026-09-18T18:05:00Z",
            "AI almost started a war with China, CNN reports",
        ),
        (POST_B, "bob.bsky.social", "2026-09-18T18:40:00Z", f"Gizmodo has it too {GIZMODO}"),
        (
            POST_C,
            "cara.bsky.social",
            "2026-09-18T19:10:00Z",
            "The report was entirely false, sources say",
        ),
        (
            POST_D,
            "dave.bsky.social",
            "2026-09-17T20:00:00Z",
            "Fun lore fact: in the game an AI almost started a war between the elf cities",
        ),
    ]
    for uri, handle, created, text in posts:
        conn.execute(
            "INSERT INTO bsky_posts(uri, cid, author_did, author_handle, created_at, indexed_at, "
            "text, first_seen_at, raw_json) VALUES (?,?,?,?,?,?,?,?,?)",
            (uri, "cid", uri.split("/")[2], handle, created, created, text, created, "{}"),
        )
    conn.executemany(
        "INSERT INTO bsky_engagement(uri, snapshot_at, likes, reposts, replies, quotes) VALUES (?,?,?,?,?,?)",
        [
            (POST_A, "2026-09-18T20:00:00Z", 5, 1, 0, 0),
            (POST_A, "2026-09-19T20:00:00Z", 50, 10, 2, 1),
            (POST_B, "2026-09-19T20:00:00Z", 7, 0, 0, 0),
            (POST_C, "2026-09-19T20:00:00Z", 1, 0, 0, 0),
        ],
    )
    conn.execute(
        "INSERT INTO telegram_posts(ref, channel, post_id, posted_at, text, lang, links_json, "
        "first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            TG_POST,
            "kanalprimer",
            55,
            "2026-09-19T07:00:00Z",
            "Горячая линия между флотами: что известно о звонке",
            "ru",
            json.dumps([{"url": "https://primer.test/hotline", "text": "Читать"}]),
            "2026-09-24T07:00:00Z",
            "2026-09-24T07:00:00Z",
        ),
    )
    conn.execute(
        "INSERT INTO telegram_views(ref, snapshot_at, views, views_raw) VALUES (?,?,?,?)",
        (TG_POST, "2026-09-24T07:00:00Z", 4100, "4.1K"),
    )
    conn.execute(
        "INSERT INTO reddit_posts(id, subreddit, title, author, created_utc, url, permalink, "
        "selftext, is_self, first_seen_at, raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "1nkq7xa",
            "CredibleDefense",
            "CNN: US military nearly boarded a Chinese ship after an AI tool produced false intelligence",
            "u1",
            "2026-09-18T18:42:11Z",
            CNN,
            "/r/CredibleDefense/comments/1nkq7xa/cnn/",
            "Discussion thread.",
            1,
            "2026-09-24T06:51:17Z",
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO reddit_post_stats(post_id, snapshot_at, score, upvote_ratio, num_comments) "
        "VALUES ('1nkq7xa','2026-09-24T06:51:17Z',412,0.97,23)"
    )
    conn.execute(
        "INSERT INTO reddit_comments(id, post_id, parent_id, author, created_utc, body, depth, "
        "first_seen_at, raw_json) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            "cm1",
            "1nkq7xa",
            "t3_1nkq7xa",
            "u2",
            "2026-09-18T19:00:00Z",
            "A notification mechanism between the two militaries would help.",
            0,
            "2026-09-24T06:51:17Z",
            "{}",
        ),
    )
    conn.execute(
        "INSERT INTO watch_items(id, source, url, title, lang, pair_key, published_at, "
        "first_seen_at, capture_id, status) VALUES (2,'mfa-zh',?,?,'zh','mfa','2026-09-22T00:00:00Z',"
        "'2026-09-24T05:21:54Z',3,'captured')",
        (MFA, "2026年9月22日外交部发言人郭嘉昆主持例行记者会（2026-09-22）"),
    )
    conn.execute(
        "INSERT INTO watch_items(id, source, url, title, lang, published_at, first_seen_at, status) "
        "VALUES (3,'whitehouse',?,?,'en','2026-09-20T00:00:00Z','2026-09-24T05:22:00Z','refused')",
        (
            "https://www.whitehouse.gov/briefings-statements/2026/09/unrelated/",
            "Unrelated statement",
        ),
    )
    conn.execute(
        "INSERT INTO watch_alert_rules(id, pattern, lang, created_at) VALUES (2,'通报机制','zh','2026-09-24T05:21:00Z')"
    )
    conn.execute(
        "INSERT INTO watch_alerts(item_id, rule_id, sentence, created_at) VALUES (2,2,?,'2026-09-24T05:21:54Z')",
        ("另据报道称，双方可能建立一个通报机制。",),
    )
    conn.execute(
        "INSERT INTO trace_cases(id, slug, origin_url, origin_capture_id, origin_lang, created_at) "
        "VALUES (1,'ai-ship',?,1,'en','2026-09-24T06:53:21Z')",
        (CNN,),
    )
    conn.execute(
        "INSERT INTO trace_claims(case_id, claim_id, text, entities_json) VALUES (1,1,?,?)",
        ("The report almost started a war with China.", json.dumps([])),
    )
    conn.execute(
        "INSERT INTO trace_pickups(id, case_id, url, title, outlet, lang, country, first_seen_utc, "
        "source_provider, capture_id, is_wire, created_at) VALUES (1,1,?,?,?,?,?,?,?,?,?,?)",
        (
            GIZMODO,
            None,
            "gizmodo.com",
            "en",
            "United States",
            "2026-09-19T00:36:58Z",
            "manual",
            4,
            0,
            "2026-09-24T06:53:30Z",
        ),
    )
    conn.execute(
        "INSERT INTO trace_pickups(id, case_id, url, title, outlet, lang, country, first_seen_utc, "
        "source_provider, is_wire, created_at) VALUES (2,1,?,?,?,?,?,?,?,?,?)",
        (
            "https://www.dw.com/en/unga-live-79366211",
            "UN General Assembly live",
            "dw.com",
            "en",
            "Germany",
            "2026-09-23T01:30:00Z",
            "gdelt",
            0,
            "2026-09-24T06:53:31Z",
        ),
    )
    conn.commit()
    conn.close()
    _write(
        data,
        "reports/official-watch/2026-09-24_digest.md",
        "# Official sources digest\n\n- Run at: 2026-09-24T06:47:33Z, which is local\n\n"
        "- `通报机制` (zh) in mfa-zh: 2\n- `notification mechanism` (en) in mfa-en: 1\n",
    )
    _write(data, "reports/archiver/notes.csv", "a,b\n1,2\n")


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(data))
    seed(data)
    return data


@pytest.fixture
def search(data_dir) -> Search:
    s = Search(data_dir=data_dir, now=NOW)
    yield s
    s.conn.close()


@pytest.fixture
def stories(data_dir) -> Stories:
    st = Stories(data_dir=data_dir, now=NOW)
    st.search.index()
    yield st
    st.conn.close()
