from __future__ import annotations

import pytest

from ttw_core.langs import (
    DEFAULT_LANGS,
    base_lang,
    detect_script,
    expand_langs,
    han_script,
    is_chinese,
    normalise_lang,
    page_lang,
    script_counts,
    to_simplified,
    to_traditional,
    to_traditional_tw,
)

HANS = "据美国有线电视新闻网报道，美军今年春天险些登上一艘中国船只，原因是人工智能生成的情报出错。"
HANT = "據美國有線電視新聞網報導，美軍今年春天險些登上一艘中國船隻，原因是人工智慧生成的情報出錯。"
RUSSIAN = "По данным телеканала CNN, американские военные едва не высадились на китайское судно."
ENGLISH = (
    "The US military nearly boarded a Chinese ship after an AI chatbot produced false intelligence."
)


@pytest.mark.parametrize(
    ("code", "want"),
    [
        ("zh", "zh-Hans"),
        ("zh-CN", "zh-Hans"),
        ("zh_cn", "zh-Hans"),
        ("zh-SG", "zh-Hans"),
        ("zh-Hans", "zh-Hans"),
        ("ZH-HANS-CN", "zh-Hans"),
        ("zh-TW", "zh-Hant"),
        ("zh-HK", "zh-Hant"),
        ("zh-MO", "zh-Hant"),
        ("zh-hant", "zh-Hant"),
        ("zh-Hant-TW", "zh-Hant"),
        ("en", "en"),
        ("en-GB", "en"),
        ("RU", "ru"),
        ("ru-RU", "ru"),
        ("English", "en"),
        ("Chinese", "zh-Hans"),
        ("Russian", "ru"),
        ("fr", "fr"),
        ("", None),
        (None, None),
    ],
)
def test_normalise_lang(code, want):
    assert normalise_lang(code) == want


def test_expand_langs():
    assert expand_langs(None) == DEFAULT_LANGS == ["en", "zh-Hans", "zh-Hant", "ru"]
    assert expand_langs("") == DEFAULT_LANGS
    assert expand_langs("en,zh") == ["en", "zh-Hans", "zh-Hant"]
    assert expand_langs(["zh-TW", "zh-HK", "ru", "ru-RU"]) == ["zh-Hant", "ru"]
    assert expand_langs(["zh-CN", "zh"]) == ["zh-Hans", "zh-Hant"]
    assert expand_langs(" en , fr ") == ["en", "fr"]
    assert (
        is_chinese("zh-TW") and is_chinese("zh") and not is_chinese("ru") and not is_chinese(None)
    )
    assert base_lang("zh-Hant") == "zh" and base_lang("zh-TW") == "zh" and base_lang(None) == "en"
    assert base_lang("ru-RU") == "ru"


def test_detect_script():
    assert detect_script(HANS) == "Hans"
    assert detect_script(HANT) == "Hant"
    assert detect_script(RUSSIAN) == "Cyrl"  # the Latin "CNN" does not change the answer
    assert detect_script(ENGLISH) == "Latn"
    assert detect_script("") == "Latn" and detect_script("1234 !!") == "Latn"
    assert detect_script(HANS + HANT) == "mixed"
    assert detect_script(HANS + " " + RUSSIAN) == "mixed"
    assert detect_script("船") == "Hans"  # the same in both scripts: no deciding character
    assert han_script("船") is None and han_script(HANT) == "Hant" and han_script(HANS) == "Hans"
    # one stray Simplified character in a Traditional page does not make it mixed
    assert detect_script(HANT + "国") == "Hant"
    c = script_counts(HANT)
    assert c["hant_only"] > 5 and c["hans_only"] == 0 and c["cyrillic"] == 0


def test_conversions():
    assert to_simplified("美國有線電視新聞網") == "美国有线电视新闻网"
    assert to_traditional("美国有线电视新闻网") == "美國有線電視新聞網"
    assert to_traditional("中国船只") == "中國船隻"
    assert to_traditional_tw("人工智能") == "人工智慧"
    assert to_simplified(ENGLISH) == ENGLISH and to_traditional("") == ""
    assert to_simplified(to_traditional(HANS)) == HANS


def test_page_lang():
    assert page_lang(HANS) == "zh-Hans"
    assert page_lang(HANT) == "zh-Hant"
    assert page_lang(HANT, declared="zh-CN") == "zh-Hant"  # the script wins over the label
    assert page_lang(HANS, declared="zh-TW") == "zh-Hans"
    assert page_lang(RUSSIAN) == "ru" and page_lang(RUSSIAN, declared="en") == "ru"
    assert page_lang(ENGLISH) == "en" and page_lang(ENGLISH, declared="en-US") == "en"
    assert page_lang("", declared="zh-TW") == "zh-Hant"
    assert page_lang("", declared="zh", country="Taiwan") == "zh-Hant"
    assert page_lang("", declared=None) is None
    assert page_lang("船上的人", declared="zh-HK") == "zh-Hant"  # undecidable text, declared Hant
    assert page_lang("船上的人", country="Hong Kong") == "zh-Hant"
    assert page_lang("船上的人") == "zh-Hans"
    assert page_lang("これは日本語のテキストです。船の上の人たちについて。") == "ja"
    assert (
        page_lang(
            "Le navire chinois a failli etre aborde par les militaires americains.", declared="fr"
        )
        == "fr"
    )
