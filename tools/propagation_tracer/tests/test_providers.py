import httpx
import pytest
from ttw_trace.providers import mediacloud, newsapi
from ttw_trace.providers.base import Hit, terms_for_lang
from ttw_trace.providers.gdelt import (
    GdeltProvider,
    build_query,
    build_url,
    hit_from_article,
    parse_artlist,
    parse_seendate,
    validate_query,
)

from ttw_core.fetch import FetchResult
from ttw_core.testing import FakeSleep, json_response, make_fetcher

from .conftest import NOW, PICKUP_A, PICKUP_B, PICKUP_HK, PICKUP_TW, TERMS, fx, gdelt_url


def test_parse_artlist_from_fixture():
    arts, err = parse_artlist(fx("gdelt_artlist.json"))
    assert err is None and len(arts) == 4
    hit = hit_from_article(arts[1], "q", ["en"])
    assert hit == Hit(
        url=PICKUP_A,
        title="AI hallucination almost started a war with China, report says",
        first_seen_utc="2026-09-18T20:15:00Z",
        outlet="pickup-a.test",
        lang="en",
        country="United Kingdom",
        provider="gdelt",
        lang_rule=None,
        query="q",
    )


def test_parse_artlist_error_body_and_empty():
    arts, err = parse_artlist(fx("gdelt_error.txt"))
    assert arts == [] and err == "Your search contained a keyword that was too short."
    assert parse_artlist(b"") == ([], None)
    assert parse_artlist(b"{}") == ([], None)


def test_parse_seendate():
    assert parse_seendate("20260918T201500Z") == "2026-09-18T20:15:00Z"
    assert parse_seendate("") is None


def test_validate_query_mirrors_gdelt_rules():
    assert validate_query("Chinese ship nuclear") == []
    assert validate_query('"almost started a war"') == []
    assert any("too short" in p and "'AI'" in p for p in validate_query("AI Chinese ship nuclear"))
    assert validate_query("人工智能 中国船 核") == []  # Chinese words are left to the API
    assert validate_query("AI 中國船 登船") == ["keyword too short for GDELT (min 3 chars): 'AI'"]
    assert validate_query('"unbalanced') == ["unbalanced double quotes"]
    assert validate_query("  ") == ["empty term"]


def test_build_url_and_query():
    url = build_url(build_query("Chinese ship nuclear", "english"), 7)
    assert url.startswith("https://api.gdeltproject.org/api/v2/doc/doc?")
    assert "query=Chinese+ship+nuclear+sourcelang%3Aenglish" in url
    assert "timespan=7d" in url and "maxrecords=250" in url and "format=json" in url


def test_terms_for_lang_sends_chinese_terms_only_to_chinese():
    assert terms_for_lang(TERMS, "en") == TERMS[:2]
    assert terms_for_lang(TERMS, "zh-TW") == TERMS


def test_chinese_script_rules():
    arts, _ = parse_artlist(fx("gdelt_artlist_zh.json"))
    both = [hit_from_article(a, "q", ["zh-Hans", "zh-Hant"]) for a in arts]
    assert [(h.lang, h.lang_rule) for h in both] == [
        ("zh-Hans", None),
        ("zh-Hant", "traditional_chars_in_title"),
        ("zh-Hant", "country_tw_hk"),
    ]
    # plain "zh" asks for both scripts; the old zh-TW alias means Traditional only
    assert [h.lang for h in (hit_from_article(a, "q", ["zh"]) for a in arts) if h] == [
        "zh-Hans",
        "zh-Hant",
        "zh-Hant",
    ]
    only_hant = [hit_from_article(a, "q", ["zh-TW"]) for a in arts]
    assert [h.url for h in only_hant if h] == [PICKUP_TW, PICKUP_HK]
    only_hans = [hit_from_article(a, "q", ["zh-Hans"]) for a in arts]
    assert [h.url for h in only_hans if h] == [arts[0]["url"]]


def test_gdelt_search_collects_and_dedupes(routes, sleep, fetcher):
    stored = []
    p = GdeltProvider(
        fetcher, sink=lambda r, note: stored.append((r.status, note)) or 1, sleep=sleep
    )
    out = p.search(TERMS, ["en", "zh", "zh-TW"], 7, NOW)
    assert out.requests == 5 and len(stored) == 5
    assert out.errors == []
    urls = [h.url for h in out.hits]
    assert len(urls) == len(set(urls)) == 7
    # sorted by first-seen time
    assert urls[:2] == [
        "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship",
        PICKUP_B,
    ]
    assert stored[0][1].startswith("gdelt search: Chinese ship nuclear sourcelang:english")


def test_gdelt_reports_api_errors_and_skips_short_terms(routes, sleep, fetcher):
    routes[gdelt_url("bad query", "english")] = httpx.Response(
        200, content=fx("gdelt_error.txt"), headers={"content-type": "text/html; charset=utf-8"}
    )
    p = GdeltProvider(fetcher, sleep=sleep)
    out = p.search(["bad query", "AI ship"], ["en"], 7, NOW)
    assert out.hits == [] and out.requests == 1
    assert any("keyword that was too short" in e for e in out.errors)
    assert any("skipped 'AI ship'" in e for e in out.errors)


def test_gdelt_retries_429_with_long_waits():
    calls = []

    def limited(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, content=b"Please limit requests to one every 5 seconds")
        return json_response(fx("gdelt_artlist.json"))

    url = gdelt_url("Chinese ship nuclear", "english")
    sleep = FakeSleep()
    fetcher = make_fetcher({url: limited}, sleep=sleep, now=lambda: NOW)
    p = GdeltProvider(fetcher, sleep=sleep, retry_waits=(15.0, 30.0))
    out = p.search(["Chinese ship nuclear"], ["en"], 7, NOW)
    assert len(calls) == 3 and len(out.hits) == 4
    assert 15.0 in sleep.calls and 30.0 in sleep.calls  # plus the limiter's own waits


def test_gdelt_gives_up_after_retry_waits():
    url = gdelt_url("Chinese ship nuclear", "english")
    sleep = FakeSleep()
    fetcher = make_fetcher(
        {url: httpx.Response(429, content=b"slow down")}, sleep=sleep, now=lambda: NOW
    )
    p = GdeltProvider(fetcher, sleep=sleep, retry_waits=(1.0,))
    out = p.search(["Chinese ship nuclear"], ["en"], 7, NOW)
    assert out.hits == [] and any("429" in e for e in out.errors)


def test_gdelt_unsupported_language():
    p = GdeltProvider(make_fetcher({}), sleep=FakeSleep())
    out = p.search(["Chinese ship nuclear"], ["xx"], 7, NOW)
    assert out.requests == 0 and out.errors == ["gdelt: unsupported language 'xx'"]


# NewsAPI -----------------------------------------------------------------------------


def test_newsapi_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("NEWSAPI_KEY", raising=False)
    p = newsapi.NewsApiProvider(make_fetcher({}))
    assert p.available() == (False, "NEWSAPI_KEY not set")
    assert p.search(["x"], ["en"], 7, NOW).errors == ["newsapi: NEWSAPI_KEY not set"]


def test_newsapi_search_from_fixture_keeps_key_out_of_url():
    url = newsapi.build_url("Chinese ship nuclear", "en", 7, NOW)
    seen_headers = []

    def handler(request):
        seen_headers.append(request.headers.get("x-api-key"))
        return json_response(fx("newsapi_everything.json"))

    fetcher = make_fetcher({url: handler}, sleep=FakeSleep(), now=lambda: NOW)
    stored = []
    p = newsapi.NewsApiProvider(
        fetcher, sink=lambda r, n: stored.append(r.requested_url) or 1, key="secret"
    )
    assert p.available()[0] is True
    out = p.search(["Chinese ship nuclear", "人工智能"], ["en"], 7, NOW)
    assert seen_headers == ["secret"] and "secret" not in stored[0]
    assert "from=2026-09-16T12%3A00%3A00" in url
    assert [(h.url, h.first_seen_utc, h.outlet, h.lang, h.provider) for h in out.hits] == [
        (PICKUP_A, "2026-09-18T20:10:00Z", "pickup-a.test", "en", "newsapi")
    ]


def test_newsapi_error_body_is_reported():
    url = newsapi.build_url("x", "en", 7, NOW)
    fetcher = make_fetcher(
        {url: json_response(fx("newsapi_error.json"), status=401)}, sleep=FakeSleep()
    )
    p = newsapi.NewsApiProvider(fetcher, key="bad")
    out = p.search(["x"], ["en", "zh-TW"], 7, NOW)
    assert out.hits == [] and any("apiKeyInvalid" in e for e in out.errors)


# Media Cloud ---------------------------------------------------------------------------


def test_mediacloud_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("MEDIACLOUD_KEY", raising=False)
    p = mediacloud.MediaCloudProvider(make_fetcher({}))
    assert p.available() == (False, "MEDIACLOUD_KEY not set")


def test_mediacloud_search_from_fixture():
    url = mediacloud.build_url("Chinese ship nuclear", "en", 7, NOW)
    assert "q=Chinese+ship+nuclear+AND+language%3Aen" in url and "start=2026-09-16" in url
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return json_response(fx("mediacloud_story_list.json"))

    fetcher = make_fetcher({url: handler}, sleep=FakeSleep(), now=lambda: NOW)
    p = mediacloud.MediaCloudProvider(fetcher, key="tok")
    out = p.search(["Chinese ship nuclear"], ["en"], 7, NOW)
    assert seen == ["Token tok"]
    assert [(h.url, h.first_seen_utc, h.outlet, h.provider) for h in out.hits] == [
        (PICKUP_B, "2026-09-18T18:40:12Z", "pickup-b.test", "mediacloud")
    ]


def test_mediacloud_parse_shapes():
    assert mediacloud.parse_story_list(b'{"detail": "Invalid token."}') == ([], "Invalid token.")
    assert mediacloud.parse_story_list(b"not json")[1] == "response is not JSON"
    stories, err = mediacloud.parse_story_list(b'[{"url": "https://x.test/a"}]')
    assert err is None and stories[0]["url"] == "https://x.test/a"


@pytest.mark.parametrize("status", [None, 500])
def test_fetch_result_without_body_is_an_error(status):
    url = newsapi.build_url("x", "en", 7, NOW)
    fetcher = make_fetcher({url: httpx.ConnectError("down")}, sleep=FakeSleep())
    p = newsapi.NewsApiProvider(fetcher, key="k")
    out = p.search(["x"], ["en"], 7, NOW)
    assert out.hits == [] and out.errors
    assert isinstance(fetcher.get(url, check_robots=False, retries=0), FetchResult)
