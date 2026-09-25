from __future__ import annotations

import pytest
from ttw_cite.outlets import aliases_for, outlet_name
from ttw_cite.urls import (
    bare_key,
    domain_of,
    is_social,
    normalise,
    registered_domain,
    same_page,
    same_site,
    unwrap_archive,
    urls_in_text,
    variants,
)

CNN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
CNN_N = "https://cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"


@pytest.mark.parametrize(
    "url",
    [
        CNN,
        CNN + "/",
        "http://cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship",
        "HTTPS://WWW.CNN.COM/2026/09/18/politics/us-military-ai-false-intelligence-china-ship#top",
        CNN + "?utm_source=twitter&utm_medium=social&fbclid=abc&ref=home",
        CNN + "?s=09",
        "https://amp.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship",
        CNN + "/amp",
        CNN + "/amp/",
        "https://m.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship?",
        "https://edition.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship",
        "https://lite.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship",
        "https://web.archive.org/web/20260919000000/" + CNN,
        "https://web.archive.org/web/20260919000000id_/" + CNN,
        "https://web.archive.org/web/*/" + CNN,
        "https://archive.ph/" + CNN,
        "https://archive.ph/2026.09.19/" + CNN,
        "https://archive.today/" + CNN + "?utm_campaign=x",
        "<" + CNN + ">.",
    ],
)
def test_normalise_forms(url):
    assert normalise(url) == CNN_N


def test_normalise_keeps_meaningful_query_and_sorts_it():
    assert normalise("https://x.test/a?b=2&a=1&utm_source=z") == "https://x.test/a?a=1&b=2"
    assert normalise("https://x.test/a?page=2") == "https://x.test/a?page=2"
    assert normalise("https://x.test/") == "https://x.test"
    assert normalise("https://x.test/index.html") == "https://x.test"
    assert normalise("x.test/path") == "https://x.test/path"
    assert normalise("") == ""
    assert normalise("https://news.bbc.co.uk/2/hi/1.stm") == "https://news.bbc.co.uk/2/hi/1.stm"
    assert normalise("https://www.example.co.uk:443/x/") == "https://example.co.uk/x"


def test_unwrap_archive_leaves_other_urls_alone():
    assert unwrap_archive("https://x.test/a") == "https://x.test/a"
    assert unwrap_archive("https://archive.ph/abc12") == "https://archive.ph/abc12"
    assert unwrap_archive("https://web.archive.org/web/2026/cnn.com/x") == "https://cnn.com/x"


def test_bare_key_domain_and_social():
    assert (
        bare_key(CNN) == "cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
    )
    assert domain_of(CNN) == "cnn.com"
    assert domain_of("https://edition.cnn.com/x") == "cnn.com"
    assert registered_domain("https://edition.cnn.com/x") == "cnn.com"
    assert registered_domain("https://news.bbc.co.uk/x") == "bbc.co.uk"
    assert registered_domain("https://abcnews.go.com/x") == "abcnews.go.com"
    assert same_site("https://edition.cnn.com/a", "https://www.cnn.com/b")
    assert not same_site("https://cnn.com/a", "https://gizmodo.com/b")
    assert is_social("https://twitter.com/cnn/status/1")
    assert is_social("https://x.com/cnn/status/1")
    assert is_social("https://www.facebook.com/sharer/sharer.php?u=x")
    assert is_social("https://bsky.app/profile/a/post/b")
    assert not is_social("https://cnn.com/2026")


def test_same_page_across_subdomains_and_query_strings():
    assert same_page(
        CNN,
        "https://edition.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship?cid=ios_app",
    )
    assert same_page(
        CNN, "https://lite.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
    )
    assert not same_page(CNN, "https://cnn.com/2026/09/19/politics/other")
    assert not same_page(
        CNN, "https://gizmodo.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"
    )
    assert same_page("https://x.test/", "https://x.test") and not same_page(
        "https://x.test/", "https://x.test/a"
    )


def test_variants_cover_scheme_www_slash_amp_and_archives():
    v = variants(CNN)
    assert CNN in v and CNN_N in v
    assert "http://cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship" in v
    assert CNN + "/" in v and CNN_N + "/amp" in v
    assert (
        "https://amp.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship" in v
    )
    assert "https://web.archive.org/web/" + CNN_N in v
    assert "https://archive.ph/" + CNN_N in v
    assert "cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship" in v
    assert all(normalise(x) == CNN_N for x in v)
    assert variants("") == set()
    assert "https://x.test/" in variants("https://x.test")


def test_variants_with_query():
    v = variants("https://x.test/a?id=5&utm_source=z")
    assert "https://x.test/a?id=5" in v and "http://www.x.test/a/?id=5" in v
    assert all("utm_source" not in x for x in v)


def test_urls_in_text():
    text = (
        "See https://www.cnn.com/a/b, and (https://gizmodo.com/c). Not ftp://x. <https://y.test/z>"
    )
    assert urls_in_text(text) == [
        "https://www.cnn.com/a/b",
        "https://gizmodo.com/c",
        "https://y.test/z",
    ]
    assert urls_in_text(None) == []
    assert urls_in_text("dup https://a.test/1 https://a.test/1") == ["https://a.test/1"]


def test_outlet_aliases():
    assert outlet_name(CNN) == "CNN"
    assert "美国有线电视新闻网" in aliases_for(CNN)
    assert aliases_for("https://edition.cnn.com/x")[0] == "CNN"
    assert outlet_name("https://www.gizmodo.com/x") == "Gizmodo"
    assert aliases_for("https://pickup-a.test/x") == ["pickup-a"]
    assert outlet_name("https://pickup-a.test/x") == "pickup-a.test"
    assert aliases_for("https://ab.test/x") == []  # too short to be a safe attribution match
    assert outlet_name("https://ab.test/x") == "ab.test"
    assert aliases_for("https://ab.test/x", extra=["AB Daily", " "]) == ["AB Daily"]
    assert aliases_for("https://news.bbc.co.uk/x")[0] == "BBC"
