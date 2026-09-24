import pytest
from ttw_trace.heuristics import is_wire, traditional_rule


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"byline": "WASHINGTON (Reuters) - 18 September"}, (True, "byline: Reuters")),
        ({"text": "x" * 500 + " Reuters"}, (False, None)),  # beyond the 400-char window
        ({"text": "By AP staff. The US military..."}, (True, "text: AP")),
        ({"text": "an app for the map"}, (False, None)),  # AP only as a whole word, cased
        ({"text": "the Associated Press reported"}, (True, "text: Associated Press")),
        ({"title": "AFP: US nearly boarded ship"}, (True, "title: AFP")),
        ({"text": "新华社华盛顿9月18日电"}, (True, "text: 新华")),
        ({"text": "法新社報導"}, (True, "text: 法新社")),
        ({"outlet": "cn.reuters.com"}, (True, "outlet: reuters")),
        ({"outlet": "apnews.com"}, (True, "outlet: apnews")),
        ({"outlet": "pickup-a.test", "title": "AI hallucination"}, (False, None)),
    ],
)
def test_is_wire(kwargs, expected):
    assert is_wire(**kwargs) == expected


def test_traditional_rule_title_chars():
    assert traditional_rule("美軍險因AI假情報登臨中國船隻", "China") == "traditional_chars_in_title"
    assert traditional_rule("美媒：美军因AI错误情报险些登临中国船只", "China") is None
    # mixed scripts in one title do not fire the character rule
    assert traditional_rule("美軍 美军", "China") is None
    # 船 is shared by both scripts and must not fire on its own
    assert traditional_rule("船", "China") is None


def test_traditional_rule_country():
    assert (
        traditional_rule("AI hallucination nearly triggered boarding", "Hong Kong")
        == "country_tw_hk"
    )
    assert traditional_rule(None, "Taiwan") == "country_tw_hk"
    assert traditional_rule(None, "United States") is None
