"""Each confirmation kind on fixture HTML, and generation computation. No network."""

from __future__ import annotations

from ttw_cite.analyse import (
    Target,
    compute_generations,
    find_attributions,
    find_headlines,
    find_links,
    find_retell,
    find_urls_in_text,
    page_title,
    parse_html,
    signature,
)
from ttw_cite.core import extract_headline, extract_published
from ttw_cite.outlets import aliases_for

from ttw_core import extract

from .conftest import GIZMODO, HEADLINE, ORIGIN, fx

PICKUP_A = "https://pickup-a.test/ai-hallucination-almost-started-a-war"


def _origin_target(oid: int = 1) -> Target:
    text = extract.extract(fx("origin_cnn.html"), url=ORIGIN).text
    return Target("origin", oid, ORIGIN, aliases_for(ORIGIN), HEADLINE, text)


def _text(name: str, url: str) -> str:
    return extract.extract(fx(name), url=url).text


def test_link_with_tracking_parameters_and_http_scheme():
    edges = find_links(fx("link_page.html"), PICKUP_A, [_origin_target()])
    assert len(edges) == 1
    e = edges[0]
    assert (e.target_kind, e.target_id, e.kind, e.confidence) == ("origin", 1, "link", 1.0)
    assert "utm_source=pickup" in e.evidence and "anchor: CNN reported on Thursday" in e.evidence
    # a target the page does not link to gets no edge
    assert find_links(fx("link_page.html"), PICKUP_A, [Target("candidate", 9, GIZMODO)]) == []


def test_link_to_archive_wrapper_and_url_in_text():
    html = b'<a href="https://web.archive.org/web/20260919/' + ORIGIN.encode() + b'">archived</a>'
    edges = find_links(html, "https://x.test/p", [_origin_target()])
    assert len(edges) == 1 and edges[0].kind == "link"
    edges = find_urls_in_text(
        "Source: " + ORIGIN + " (accessed today)", "https://x.test/p", [_origin_target()]
    )
    assert len(edges) == 1 and edges[0].evidence.startswith("URL in text: Source:")
    assert find_urls_in_text("nothing", "https://x.test/p", [_origin_target()]) == []
    # a page does not link to itself
    assert (
        find_links(b'<a href="' + ORIGIN.encode() + b'">me</a>', ORIGIN, [_origin_target()]) == []
    )


def test_headline_quoted_and_in_title():
    text = _text("headline_page.html", "https://brief.test/morning")
    edges = find_headlines(text, "Morning briefing", [_origin_target()])
    assert len(edges) == 1 and edges[0].kind == "headline" and edges[0].confidence == 0.9
    assert edges[0].evidence.startswith("verbatim:")
    # headline only in the <title>
    edges = find_headlines("Body without it.", HEADLINE + " | Site", [_origin_target()])
    assert len(edges) == 1
    assert find_headlines("Body without it.", None, [_origin_target()]) == []
    t = _origin_target()
    t.headline = None
    assert find_headlines(text, None, [t]) == []


def test_attribution_english_and_chinese():
    text = _text("attribution_en.html", "https://pickup-b.test/x")
    edges = find_attributions(text, [_origin_target()], "https://pickup-b.test/x")
    assert len(edges) == 1 and edges[0].kind == "attribution" and edges[0].confidence == 0.8
    assert edges[0].evidence.startswith("according to CNN: ")
    text = _text("attribution_zh.html", "https://zh.test/x")
    edges = find_attributions(text, [_origin_target()], "https://zh.test/x")
    assert len(edges) == 1 and "据美国有线电视新闻网" in edges[0].evidence
    # a CNN page saying "CNN reported" is not citing itself
    assert (
        find_attributions("CNN reported it.", [_origin_target()], "https://edition.cnn.com/y") == []
    )


def test_attribution_to_another_candidate_and_shared_names():
    origin = _origin_target()
    giz = Target("candidate", 5, GIZMODO, aliases_for(GIZMODO), None, "")
    text = _text("cites_gizmodo.html", "https://explainer.test/x")
    edges = find_attributions(text, [origin, giz], "https://explainer.test/x")
    assert [(e.target_kind, e.target_id) for e in edges] == [("candidate", 5)]
    # two candidates from the same outlet: only the first listed gets the edge
    giz2 = Target("candidate", 6, GIZMODO + "-2", aliases_for(GIZMODO), None, "")
    edges = find_attributions(text, [origin, giz, giz2], "https://explainer.test/x")
    assert [e.target_id for e in edges] == [5]


def test_retell_similarity_and_verbatim_runs():
    origin = _origin_target()
    text = _text("retell.html", "https://retell.test/x")
    r = find_retell(text, signature(text), [(origin, signature(origin.text))])
    assert r.target is origin and r.runs >= 3 and "shared verbatim 6-word runs" in r.detail
    other = _text("coincidence.html", "https://coincidence.test/x")
    r = find_retell(other, signature(other), [(origin, signature(origin.text))])
    assert r.target is None and r.similarity < 0.3 and r.runs < 3
    assert find_retell("", None, []).target is None


def test_generations_single_and_multi_origin():
    edges = {
        10: [("origin", 1)],
        11: [("candidate", 10)],
        12: [("candidate", 11), ("origin", 1)],
        13: [("candidate", 99)],
        14: [],
        15: [("candidate", 15)],
    }
    gens, orphans = compute_generations(edges, {1})
    assert gens == {10: 1, 11: 2, 12: 1, 13: None, 14: None, 15: None}
    assert orphans == {13, 15}
    # two origins; a page citing only the second is generation 1 of that origin
    edges = {20: [("origin", 1)], 21: [("origin", 2)], 22: [("candidate", 21)]}
    gens, orphans = compute_generations(edges, {1, 2})
    assert gens == {20: 1, 21: 1, 22: 2} and orphans == set()


def test_headline_and_published_extraction():
    raw = fx("origin_cnn.html")
    assert extract_headline(raw, "") == HEADLINE
    assert extract_published(raw) == "2026-09-18T16:55:50Z"
    raw = fx("origin_gizmodo.html")
    assert (
        extract_headline(raw, "")
        == "'Almost Started a War': US Military Nearly Boarded a Chinese Ship Based on Bad Intel From AI"
    )
    assert extract_published(raw) == "2026-09-19T00:07:39Z"
    assert extract_headline(b"<html><body>x</body></html>", "First line\nsecond") == "First line"
    og = b'<html><head><meta property="og:title" content="Exclusive: close call, sources say | CNN Politics"></head></html>'
    assert extract_headline(og, "") == "Exclusive: close call, sources say"
    assert extract_headline(None, "") is None and extract_published(None) is None
    assert (
        extract_published(b'<html><script>{"datePublished":"2026-09-20T01:02:03Z"}</script></html>')
        == "2026-09-20T01:02:03Z"
    )
    assert (
        page_title(parse_html(fx("link_page.html")))
        == "AI hallucination almost started a war, CNN reports"
    )
    assert page_title(None) is None and parse_html(b"   ") is None
