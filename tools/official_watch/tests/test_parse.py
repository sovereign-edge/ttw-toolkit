from datetime import date

import pytest
from ttw_watch import parse as P

from .conftest import EN_INDEX, ZH_INDEX, fx


def test_html_index_css_resolves_relative_links_and_dates():
    items = P.parse_html_index(fx("mfa_zh_index_v1.html"), ZH_INDEX, "ul.list1 li a")
    assert [i.url for i in items] == [
        "https://zh.test/fyrbt/jzhsl/202609/t20260922_12028748.shtml",
        "https://zh.test/fyrbt/jzhsl/202609/t20260921_12027748.shtml",
    ]
    assert items[0].title.startswith("2026年9月22日外交部发言人郭嘉昆主持例行记者会")
    assert items[0].published_at == "2026-09-22T00:00:00Z"


def test_html_index_xpath_and_container_elements():
    items = P.parse_html_index(
        fx("mnd_index.html"),
        "http://mnd.test/gfbw/xwfyr/",
        "//ul[@class='rich-news-list']/li[not(@class='more')]",
    )
    assert len(items) == 2
    assert items[0].url == "http://mnd.test/gfbw/xwfyr/yzxwfb/16486372.html"
    assert items[0].title == "2026年9月中旬国防部例行新闻发布"
    assert items[0].published_at == "2026-09-14T00:00:00Z"
    css = P.parse_html_index(
        fx("mnd_index.html"), "http://mnd.test/gfbw/xwfyr/", "ul.rich-news-list li:not(.more)"
    )
    assert [i.url for i in css] == [i.url for i in items]


def test_html_index_skips_javascript_and_self_links():
    items = P.parse_html_index(fx("mfa_zh_index_v1.html"), ZH_INDEX, "a")
    urls = [i.url for i in items]
    assert not any(u.startswith("javascript") for u in urls)
    assert "https://zh.test/zyxw/" in urls


def test_feed_items_carry_pubdate():
    items = P.parse_feed(fx("wh_feed.xml"), "https://wh.test/briefings-statements/feed/")
    assert len(items) == 2
    assert (
        items[0].url
        == "https://wh.test/briefings-statements/2026/09/fact-sheet-notification-mechanism/"
    )
    assert items[0].published_at == "2026-09-22T18:07:04Z"
    assert items[0].title.startswith("Fact Sheet")


def test_sitemap_items():
    items = P.parse_sitemap(fx("sitemap.xml"), "https://sm.test/sitemap.xml")
    assert [(i.url, i.published_at, i.title) for i in items] == [
        ("https://sm.test/news/first-item", "2026-09-20T10:00:00Z", "first-item"),
        ("https://sm.test/news/second-item", "2026-09-21T00:00:00Z", "second-item"),
    ]


def test_parse_index_dispatch_and_errors():
    assert P.parse_index("html-index", fx("mfa_en_index_v1.html"), EN_INDEX, "div.list_box div a")
    with pytest.raises(ValueError):
        P.parse_index("html-index", b"<html></html>", EN_INDEX, None)
    with pytest.raises(ValueError):
        P.parse_index("atom", b"", EN_INDEX, None)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026年9月21日外交部发言人郭嘉昆主持例行记者会", date(2026, 9, 21)),
        ("Regular Press Conference on September 21, 2026", date(2026, 9, 21)),
        ("Contracts for Sept. 23, 2026", date(2026, 9, 23)),
        ("posted 21 September 2026 by staff", date(2026, 9, 21)),
        ("<span class=time>2026-09-14 17:45</span>", date(2026, 9, 14)),
        ("no date here", None),
        ("2026年13月40日", None),
    ],
)
def test_date_in_text(text, expected):
    assert P.date_only_in_text(text) == expected


@pytest.mark.parametrize(
    "url,expected",
    [
        (
            "https://www.fmprc.gov.cn/eng/xw/fyrbt/jzhsl/202609/t20260921_12027763.html",
            date(2026, 9, 21),
        ),
        ("https://www.whitehouse.gov/briefings-statements/2026/09/x/", None),
        ("https://english.news.cn/20260924/6bd3d595/c.html", date(2026, 9, 24)),
        ("https://x.test/2026-09-22/story", date(2026, 9, 22)),
        ("https://x.test/news/4609970/contracts/", None),
    ],
)
def test_date_in_url(url, expected):
    assert P.date_only_in_url(url) == expected


def test_date_in_page_meta():
    assert P.date_in_page(fx("wh_item_1.html").decode()) == "2026-09-22T18:07:04Z"
    assert P.date_in_page(fx("mfa_en_0921.html").decode()) == "2026-09-21T00:00:00Z"
    assert P.date_in_page("<html><body>nothing</body></html>") is None


def test_presser_key_both_languages():
    zh = P.presser_key(
        "2026年9月21日外交部发言人郭嘉昆主持例行记者会（2026-09-21）",
        "https://zh.test/t20260921_1.shtml",
        "zh",
    )
    en = P.presser_key(
        "Foreign Ministry Spokesperson Guo Jiakun’s Regular Press Conference on September 21, 2026",
        "https://en.test/t20260921_2.html",
        "en",
    )
    assert zh == en == P.PresserKey(date(2026, 9, 21), "regular")
    assert zh.complete
    zh_r = P.presser_key(
        "外交部发言人就美方涉台言论答记者问", "https://zh.test/202609/t20260922_3.shtml", "zh"
    )
    en_r = P.presser_key(
        "Foreign Ministry Spokesperson’s Remarks on US Comments on Taiwan",
        "https://en.test/202609/t20260922_4.html",
        "en",
    )
    assert zh_r == en_r == P.PresserKey(date(2026, 9, 22), "remarks")
    assert P.presser_key("外交部声明", "https://zh.test/x.shtml", "zh") == P.PresserKey(
        None, "statement"
    )
    assert not P.presser_key("Something else", "https://en.test/t20260922_4.html", "en").complete


def test_rules_plain_and_regex():
    assert P.compile_rule("Not Aware").search("we are NOT AWARE of it")
    assert P.compile_rule("a.b").search("axb") is None  # plain keyword is escaped
    assert P.compile_rule("/hot\\s?line/").search("via the hot line")
    assert (
        P.rule_applies("any", "zh")
        and P.rule_applies("zh", "zh")
        and not P.rule_applies("en", "zh")
    )


def test_find_match_quotes_sentence_in_both_scripts():
    zh_text = "路透社记者：据报道，美军近日险些登船。郭嘉昆：中方敦促美方停止利用人工智能制造虚假情报。双方已通过热线保持沟通。"
    assert (
        P.find_match("人工智能", None, zh_text)
        == "郭嘉昆：中方敦促美方停止利用人工智能制造虚假情报。"
    )
    assert P.find_match("热线", None, zh_text) == "双方已通过热线保持沟通。"
    en_text = "Reuters: What is China's comment? Guo Jiakun: We are not aware of the specifics. Thank you."
    assert (
        P.find_match("not aware", None, en_text) == "Guo Jiakun: We are not aware of the specifics."
    )
    assert P.find_match("vessel", "A vessel was boarded", "nothing here") == "A vessel was boarded"
    assert P.find_match("boarding", None, en_text) is None
    assert P.split_sentences("One. Two!\nThree") == ["One.", "Two!", "Three"]
