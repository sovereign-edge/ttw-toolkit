from ttw_reddit.anonymise import build_mapping, scrub_mentions
from ttw_reddit.claims import analyse

from .conftest import CD, GEO, WN


def test_analyse_finds_urls_numbers_and_first_hand_phrases():
    s = analyse(
        "I was on a boarding team for 4 years. See https://example.org/a. and 12.5% of 1,200."
    )
    assert s.urls == ["https://example.org/a"]
    assert s.numbers == ["4", "12.5%", "1,200"]
    assert s.first_hand == ["I was"] and s.is_claim
    s = analyse("Source: I work on the Hill. I can confirm nothing.")
    assert s.first_hand == ["I can confirm", "I work", "Source:"] and not s.is_claim
    assert analyse("Nothing to see here.").first_hand == []
    assert not analyse("Nothing to see here.").is_claim
    # digits inside URLs do not count as numbers; "iwas" inside a word does not match
    assert analyse("https://web.archive.org/web/20260918172910/x iwasnt").numbers == []
    assert analyse("https://web.archive.org/web/20260918172910/x iwasnt").first_hand == []


def test_build_mapping_skips_exempt_names_and_is_order_stable():
    m = build_mapping(["alice", "AutoModerator", None, "[deleted]", "bob", "alice", "carol"])
    assert m == {"alice": "user_1", "bob": "user_2", "carol": "user_3"}
    assert scrub_mentions("thanks u/bob and /u/alice, not u/zed", m) == (
        "thanks u/user_2 and /u/user_1, not u/zed"
    )


def test_anonymisation_is_stable_across_runs_and_snapshots(rc, clock):
    rc.thread(CD)
    body1, _, _ = rc.report_markdown(CD, anonymise=True)
    body2, _, _ = rc.report_markdown(CD, anonymise=True)
    assert body1 == body2
    # post author is user_1, then comment authors by (created_utc, id); AutoModerator kept
    assert "- Author: user_1" in body1
    assert "hull_down_" not in body1 and "fires_and_effects" not in body1
    assert "AutoModerator" not in rc._mapping([rc.post(CD)], True)
    # a second snapshot changes scores and adds comments but the existing labels stay
    clock.advance(hours=14)
    rc.thread(CD)
    body3, _, _ = rc.report_markdown(CD, anonymise=True)
    mapping_before = rc._mapping([rc.post(CD)], True)
    assert mapping_before["hull_down_"] == "user_1"
    assert mapping_before["fires_and_effects"] == "user_2"
    assert mapping_before["late_to_thread"] == f"user_{len(mapping_before)}"
    assert "user_2 (score 215" in body3
    # "u/" mentions of mapped users inside bodies are scrubbed too
    named, _, _ = rc.report_markdown(CD, anonymise=False)
    assert "hull_down_" in named and "user_1" not in named


def test_report_sections_and_counts(rc, clock, data_dir):
    rc.track(CD, every="12h")
    clock.advance(hours=14)
    rc.run()
    body, params, counts = rc.report_markdown(CD)
    assert body.startswith("## Post\n")
    assert "- Title: CNN: US military nearly boarded a Chinese ship" in body
    assert "- Links to: <https://www.cnn.com/2026/09/18/politics/" in body
    assert "score 468, upvote ratio 0.95, 28 comments reported by the API, 28 stored" in body
    assert "## Score history" in body
    assert "| 2026-09-23T12:00:00Z | 412 | 0.96 | 23 | 23 |" in body
    assert "| 2026-09-24T02:00:00Z | 468 | 0.95 | 28 | 28 |" in body
    assert "## Comments over time" in body and "| 2026-09-18T19:00Z | 6 | 7 |" in body
    assert "## Top 10 comments by latest score" in body
    assert "### 1. fires_and_effects (score 215, depth 0, 2026-09-18T19:05:30Z)" in body
    assert "### 2. abyssal_plain (score 121" in body
    assert "> Worth reading the actual article rather than the headline." in body
    assert "## Claims to check (comments with a URL or a number)" in body
    assert "- URLs: https://www.marinetraffic.com/en/ais/home/centerx:130/centery:15/zoom:5" in body
    assert "- numbers: 4" in body  # "4 sources at CNN"
    assert "## Possible first-hand claims (flagged for manual review)" in body
    assert "not that it is true" in body
    assert "matched: I can confirm, I was" in body  # throwaway_pacom22
    assert "matched: I work, Source:" in body  # beltway_bystander
    assert params["post id"] == CD and params["tracked"] == "every 43200s"
    assert params["anonymised"] == "no"
    assert counts["snapshots"] == 2 and counts["comments stored"] == 28
    assert counts["top comments shown"] == 10
    assert counts["claims to check"] >= 10 and counts["first-hand flags"] >= 5
    assert counts["distinct authors"] == 20
    assert chr(0x2014) not in body
    path = rc.write_report(CD)
    assert path == data_dir / "reports" / "reddit-collector" / (
        "2026-09-24_1nkq7xa-cnn-us-military-nearly-boarded-a-chinese.md"
    )
    text = path.read_text()
    assert text.startswith("# Reddit thread: CNN: US military nearly boarded")
    assert (
        "- Tool: `reddit-collector`" in text and "All times are UTC unless labelled local." in text
    )
    anon = rc.write_report(CD, anonymise=True)
    assert anon.name.endswith("-anon.md") and "user_1" in anon.read_text()


def test_report_for_search_only_post_has_no_comments(rc):
    rc.search('"AI" "Chinese ship" CNN', ["worldnews"])
    body, _, counts = rc.report_markdown(WN)
    assert "No comments stored." in body and counts["comments stored"] == 0
    assert "## Top 0 comments" in body and "None." in body


def test_digest_defaults_to_anonymised_and_reports_window_changes(rc, clock, data_dir):
    for pid in (CD, WN, GEO):
        rc.track(pid, every="12h")
    clock.advance(hours=14)
    rc.run()
    body, params, counts = rc.digest_markdown(since_seconds=86400)
    assert "## Summary" in body
    assert (
        "| r/worldnews | CNN: US military nearly boarded Chinese ship on false AI intelligence | 3712 | +312 | 7 |"
        in body
    )
    assert "| r/CredibleDefense |" in body and "| 468 | +56 | 28 |" in body
    assert "| r/geopolitics |" in body and "| 231 | 0 | 23 |" in body
    assert "## r/worldnews: CNN" in body
    assert "- Score 468 (+56 since 2026-09-23T12:00:00Z)" in body
    assert (
        "Top 3 new comments by score" not in body
    )  # nothing created in the last 24h of fixture time
    assert params["anonymised"] == "yes" and params["window"].startswith(
        "since 2026-09-23T02:00:00Z"
    )
    assert counts["tracked threads"] == 3 and counts["snapshots in window"] == 6
    assert "hull_down_" not in body and "user_1" in body
    # a wider window picks up comments created since the story broke
    wide, _, wcounts = rc.digest_markdown(since_seconds=6 * 86400)
    assert wcounts["new comments in window"] == 28 + 7 + 23
    assert "Top 3 new comments by score:" in wide
    assert "flagged as possible first-hand claims" in wide
    assert "..." in wide  # long bodies are snipped in the digest
    named, _, _ = rc.digest_markdown(since_seconds=6 * 86400, anonymise=False)
    assert "hull_down_" in named
    assert chr(0x2014) not in wide
    path = rc.write_digest()
    assert path == data_dir / "reports" / "reddit-collector" / "2026-09-24_digest.md"
    assert rc.write_digest(anonymise=False).name == "2026-09-24_digest-named.md"


def test_digest_mapping_is_shared_across_threads(rc):
    rc.track(CD)
    rc.track(GEO)
    mapping = rc._mapping([rc.post(CD), rc.post(GEO)], True)
    # strait_talker comments in the CredibleDefense thread (earlier post) and authors the
    # geopolitics post; one label for both
    body, _, _ = rc.digest_markdown(since_seconds=6 * 86400)
    label = mapping["strait_talker"]
    assert body.count(f"- Author: {label}, posted 2026-09-19T07:15:40Z") == 1
    assert "strait_talker" not in body
