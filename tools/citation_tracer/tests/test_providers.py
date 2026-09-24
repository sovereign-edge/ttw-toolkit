"""Provider parsing from fixture JSON through a mock fetcher. No network."""

from __future__ import annotations

import httpx
from ttw_cite.providers.brave import BraveProvider
from ttw_cite.providers.brave import build_url as brave_url
from ttw_cite.providers.gdelt import GdeltProvider, queries_for
from ttw_cite.providers.google_cse import GoogleCseProvider, redact
from ttw_cite.providers.google_cse import build_url as google_url
from ttw_cite.providers.outlinks import extract_outlinks
from ttw_cite.queries import web_queries
from ttw_trace.providers.gdelt import build_query
from ttw_trace.providers.gdelt import build_url as gdelt_url

from ttw_core.fetch import FetchResult
from ttw_core.testing import FakeSleep, json_response, make_fetcher

from .conftest import HEADLINE, NOW, ORIGIN, fx, origin_info


def _sink_log():
    log: list[tuple[str, int]] = []

    def sink(result: FetchResult, note: str) -> int:
        log.append((note, result.status))
        return len(log)

    return sink, log


def test_gdelt_two_queries_per_origin_and_search_records():
    o = origin_info()
    qs = queries_for(o)
    assert (
        qs[0]
        == '"military nearly boarded Chinese ship after" "chatbot produced false intelligence"'
    )
    assert qs[1] == 'CNN "Chinese ship" Pentagon'  # US military and AI carry words under 3 chars
    routes = {
        gdelt_url(build_query(qs[0], "english"), 14): json_response(fx("gdelt_artlist.json")),
        gdelt_url(build_query(qs[1], "english"), 14): json_response(
            b"Your search contained a keyword that was too short."
        ),
    }
    fetcher = make_fetcher(routes, now=lambda: NOW)
    sink, log = _sink_log()
    out = GdeltProvider(fetcher, sink=sink, sleep=FakeSleep()).discover([o], 14, ["en"], NOW)
    assert len(log) == 2
    assert [s.hits for s in out.searches] == [4, 0]
    assert out.searches[0].capture_id == 1 and out.searches[0].error is None
    assert out.searches[1].error and "too short" in out.searches[1].error
    assert len(out.errors) == 1
    urls = [c.url for c in out.candidates]
    assert ORIGIN in urls  # the core filters origins out, the provider reports what GDELT said
    a = next(c for c in out.candidates if c.url.startswith("https://pickup-a.test"))
    assert a.provider == "gdelt" and a.first_seen_utc == "2026-09-19T00:30:00Z"
    assert a.outlet == "pickup-a.test" and a.lang == "en" and a.country == "United States"
    assert a.query == build_query(qs[0], "english")


def test_gdelt_without_headline_or_entities_reports_an_error():
    o = origin_info(headline="")
    o.entities = []
    out = GdeltProvider(make_fetcher({}), sleep=FakeSleep()).discover([o], 14, ["en"], NOW)
    assert out.candidates == [] and "no query" in out.errors[0]


def test_brave_only_with_key_and_parses_results():
    o = origin_info()
    fetcher = make_fetcher({})
    p = BraveProvider(fetcher, key=None)
    assert p.available()[0] is False and "BRAVE_SEARCH_KEY" in p.available()[1]
    out = p.discover([o], 14, ["en"], NOW)
    assert out.candidates == [] and out.searches == [] and "not set" in out.errors[0]

    qs = web_queries(o.url, o.headline, o.outlet)
    seen_headers: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return json_response(fx("brave_web.json"))

    routes = {brave_url(q, 14, NOW, "en"): answer for q in qs}
    routes[brave_url(qs[2], 14, NOW, "en")] = httpx.Response(
        429, content=b'{"error": {"code": 429, "detail": "rate limited"}}'
    )
    sink, log = _sink_log()
    p = BraveProvider(make_fetcher(routes, now=lambda: NOW), sink=sink, key="secret")
    assert p.available() == (True, "BRAVE_SEARCH_KEY present")
    out = p.discover([o], 14, ["en"], NOW)
    assert all(h.get("x-subscription-token") == "secret" for h in seen_headers)
    assert "secret" not in brave_url(qs[0], 14, NOW)
    assert "freshness=2026-09-10to2026-09-24" in brave_url(qs[0], 14, NOW)
    assert [s.hits for s in out.searches] == [2, 2, 0] and out.searches[
        2
    ].error == "429: rate limited"
    assert len(log) == 3
    c = out.candidates[0]
    assert c.url.startswith("https://pickup-a.test/") and c.first_seen_utc == "2026-09-19T00:30:00Z"
    assert c.outlet == "pickup-a.test" and c.lang == "en" and c.provider == "brave"
    assert out.candidates[1].outlet == "secondhand.test"


def test_google_cse_needs_both_settings_redacts_key_and_parses():
    o = origin_info()
    p = GoogleCseProvider(make_fetcher({}), key="k", cx=None)
    assert p.available() == (False, "GOOGLE_CSE_CX not set")
    assert "not set" in p.discover([o], 14, ["en"], NOW).errors[0]
    qs = web_queries(o.url, o.headline, o.outlet)
    routes = {google_url(q, "k", "cx1", 14, "en"): json_response(fx("google_cse.json")) for q in qs}
    routes[google_url(qs[1], "k", "cx1", 14, "en")] = json_response(
        fx("google_cse_error.json"), status=429
    )
    stored: list[FetchResult] = []

    def sink(result: FetchResult, note: str) -> int:
        stored.append(result)
        return len(stored)

    p = GoogleCseProvider(make_fetcher(routes, now=lambda: NOW), sink=sink, key="k", cx="cx1")
    out = p.discover([o], 14, ["en"], NOW)
    assert all("key=REDACTED" in r.requested_url and "k&" not in r.requested_url for r in stored)
    assert [s.hits for s in out.searches] == [2, 0, 2]
    assert out.searches[1].error.startswith("429: Quota exceeded")
    b = out.candidates[0]
    assert b.url == "https://pickup-b.test/us-nearly-boarded-chinese-ship-report"
    assert b.first_seen_utc == "2026-09-19T08:15:00Z" and b.outlet == "pickup-b.test"
    assert (
        out.candidates[1].first_seen_utc is None
        and out.candidates[1].outlet == "www.newsletter.test"
    )


def test_redact_handles_history():
    r = FetchResult(
        "https://g/?key=abc&q=x",
        "https://g/?q=x&key=abc",
        200,
        [],
        b"",
        "0",
        "2026-09-24T00:00:00Z",
        history=[(301, "https://g/?key=abc")],
    )
    r2 = redact(r)
    assert r2.requested_url == "https://g/?key=REDACTED&q=x" and r2.final_url.endswith(
        "key=REDACTED"
    )
    assert r2.history == [(301, "https://g/?key=REDACTED")]


def test_outlinks_keep_story_links_only():
    o = origin_info()
    html = f"""
    <html><body><article>
    <p>As <a href="{ORIGIN}?utm_source=x">CNN reported</a>, the ship was Chinese.</p>
    <p><a href="https://gizmodo.com/almost-started-a-war-us-military-nearly-boarded-a-chinese-ship-2000814290">Gizmodo's write-up of the Chinese ship story</a></p>
    <p><a href="/politics/other-story">Our other story about the military</a></p>
    <p><a href="https://twitter.com/intent/tweet?url=x">Tweet</a> <a href="https://facebook.com/sharer/sharer.php?u=x">Share</a></p>
    <p><a href="https://other.test/tag/military">military tag</a> <a href="https://other.test/">home</a></p>
    <p><a href="https://weather.test/forecast">Weather</a> <a href="mailto:a@b">mail</a> <a href="#top">top</a></p>
    <p><a href="https://second.test/2026/09/20/pentagon-chatbot-ship">read more</a></p>
    <p><a href="https://third.test/x">the military boarded the ship</a></p>
    </article></body></html>"""
    links = extract_outlinks(html, "https://pickup-a.test/story", [o])
    urls = [x.url for x in links]
    assert ORIGIN not in " ".join(urls)
    assert urls == [
        "https://gizmodo.com/almost-started-a-war-us-military-nearly-boarded-a-chinese-ship-2000814290",
        "https://second.test/2026/09/20/pentagon-chatbot-ship",
        "https://third.test/x",
    ]
    assert "chinese" in links[0].shared and "ship" in links[0].shared
    assert links[1].shared == ["chatbot", "pentagon", "ship"]
    assert extract_outlinks(b"", "https://x.test/", [o]) == []
    assert extract_outlinks(b"<html><body>no links</body></html>", "https://x.test/", [o]) == []


def test_outlinks_chinese_anchor():
    o = origin_info(headline="美军差点登上中国船只")
    html = '<a href="https://zh.test/news/1">美军差点登上中国船只，情报有误</a><a href="https://zh.test/news/2">天气</a>'
    links = extract_outlinks(html, "https://x.test/a", [o])
    assert [x.url for x in links] == ["https://zh.test/news/1"]


def test_headline_constant_used_by_fixtures():
    assert HEADLINE.startswith("US military")
