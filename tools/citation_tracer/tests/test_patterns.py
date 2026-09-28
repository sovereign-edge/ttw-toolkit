from __future__ import annotations

from ttw_cite.patterns import (
    attribution_phrases,
    content_words,
    find_attribution,
    headline_in,
    sentences,
)
from ttw_cite.queries import entity_query, headline_fragment, headline_query, web_queries

from .conftest import GIZMODO_HEADLINE, HEADLINE


def test_sentences_latin_and_chinese():
    assert sentences("One thing. Another thing! A third? Yes.\nNew line") == [
        "One thing.",
        "Another thing!",
        "A third?",
        "Yes.",
        "New line",
    ]
    assert sentences("美军差点登船。据CNN报道，情报有误！结束") == [
        "美军差点登船。",
        "据CNN报道，情报有误！",
        "结束",
    ]
    assert sentences("") == []


def test_headline_verbatim_and_in_order_share():
    text = "Intro. The US military nearly boarded a Chinese ship after an AI chatbot produced false intelligence, CNN said. End."
    m = headline_in(HEADLINE, text)
    assert m is not None and m.share == 1.0 and not m.verbatim and m.sentence.startswith("The US")
    m = headline_in(HEADLINE, "Headline: " + HEADLINE + ". Body follows.")
    assert m is not None and m.verbatim and HEADLINE in m.sentence
    m = headline_in(
        HEADLINE,
        "headline:   us MILITARY nearly   boarded chinese ship after ai chatbot produced false intelligence",
    )
    assert m is not None and m.verbatim
    # 7 of 8 content words in order is enough; 5 of 8 is not
    partial = (
        "The military nearly boarded a Chinese ship after a chatbot produced false intelligence."
    )
    assert headline_in(HEADLINE, partial) is not None
    assert headline_in(HEADLINE, "The military boarded the ship; the chatbot was false.") is None
    assert (
        headline_in(
            HEADLINE,
            "false intelligence produced chatbot ai after ship chinese boarded nearly military",
        )
        is None
    )
    assert headline_in("short", "short text") is None
    assert headline_in("美军差点登上中国船只", "报道称，美军差点登上中国船只。") is not None
    assert headline_in("美军差点登上中国船只", "美军 登船") is None


def test_content_words_drop_stopwords_and_short_words():
    assert content_words("The US military nearly boarded a Chinese ship") == [
        "military",
        "nearly",
        "boarded",
        "chinese",
        "ship",
    ]


def test_attribution_english_forms():
    names = ["CNN", "Cable News Network"]
    for text in (
        "According to CNN, four sources said so.",
        "CNN reported that the ship was intercepted.",
        "CNN first reported the episode.",
        "The episode was first reported by CNN on Thursday.",
        "Cable News Network revealed the near miss.",
        "As CNN reported, the ship carried nothing.",
        "The report, per CNN, was AI-generated.",
        "Officials nearly boarded the ship (via CNN).",
        "Gizmodo wrote about it, citing CNN.",
        "Gizmodo, citing a report by CNN, said the ship was Chinese.",
        "CNN's report set off alarm bells.",
        "The story in CNN describes four sources.",
        "CNN, which first reported the story, said so.",
    ):
        assert find_attribution(text, names) is not None, text
    assert find_attribution("The CNNMoney desk said. Nothing else.", names) is None
    assert find_attribution("According to NBC, the ship left.", names) is None
    assert find_attribution("CNN is a network.", names) is None
    assert find_attribution("x", []) is None


def test_attribution_chinese_forms():
    names = ["CNN", "美国有线电视新闻网"]
    for text in (
        "据美国有线电视新闻网报道，美军差点登船。",
        "据CNN报道，情报有误。",
        "美国有线电视新闻网（CNN）报道称，美军差点登船。",
        "CNN报道，美军差点登船。",
        "该报告引述CNN的说法。",
        "报道援引美国有线电视新闻网的消息。",
        "CNN称，四名消息人士证实。",
        "美國有線電視新聞網報導，美軍差點登船。",
    ):
        assert find_attribution(text, names + ["美國有線電視新聞網"]) is not None, text
    assert find_attribution("路透社报道，美军差点登船。", names) is None


def test_attribution_phrases_for_search():
    p = attribution_phrases(["CNN", "美国有线电视新闻网", "AP"])
    assert "according to CNN" in p and "CNN reported" in p and "据美国有线电视新闻网" in p
    assert not any("AP" in x for x in p)
    assert attribution_phrases(["CNN报道"]) == ["CNN报道", "CNN報道"]


def test_gdelt_headline_query_splits_at_short_words():
    q = headline_query(HEADLINE)
    assert q == '"military nearly boarded Chinese ship after" "chatbot produced false intelligence"'
    q = headline_query(GIZMODO_HEADLINE)
    assert '"Military Nearly Boarded"' in q and '"Chinese Ship Based"' in q and " War " in q
    assert headline_query("") is None
    assert (
        headline_query("Exclusive: US military had close call after using AI")
        == '"military had close call after using"'
    )
    assert headline_query("Exclusive:") is None
    assert headline_query("美军差点登上中国船只 AI 情报有误") == '"美军差点登上中国船只AI情报有误"'
    long = " ".join(f"word{i}" for i in range(60))
    assert len(headline_query(long)) <= 200


def test_gdelt_entity_query_quotes_and_skips_short_words():
    assert entity_query(
        "CNN", ["Chinese ship", "AI", "US military", "China", "Pentagon"]
    ) == '"CNN" "Chinese ship" China Pentagon'.replace('"CNN"', "CNN")
    assert entity_query("AP", ["AI", "US"]) is None
    assert entity_query(None, ["Chinese ship"]) == '"Chinese ship"'
    assert entity_query("The Hill", ["Chinese ship"]) == '"The Hill" "Chinese ship"'


def test_web_queries():
    qs = web_queries("https://cnn.com/x", HEADLINE, "CNN")
    assert qs[0] == '"https://cnn.com/x"' and qs[1] == f'"{HEADLINE}"'
    assert qs[2] == 'CNN "US military nearly boarded Chinese ship after AI"'
    assert web_queries("https://cnn.com/x", None, "CNN") == ['"https://cnn.com/x"']
    assert headline_fragment("A: B, C") == "A: B, C"
