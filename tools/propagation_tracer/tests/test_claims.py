from ttw_trace.claims import Claim, extract_claims, normalise, quoted_spans

from ttw_core import extract

from .conftest import fx


def origin_text() -> str:
    return extract.extract(fx("origin_cnn.html"), content_type="text/html").text


def test_normalise_aliases_and_numbers():
    assert normalise("the United States", "GPE") == "united states"
    assert normalise("U.S.", "GPE") == "united states"
    assert normalise("PRC", "GPE") == "china"
    assert normalise("美國", "GPE") == "united states"
    assert normalise("SOCPAC", "ORG") == "us special operations command pacific"
    assert normalise("four", "CARDINAL") == "4"
    assert normalise("Pentagon's", "ORG") == "pentagon"
    assert normalise("“Almost started a war,”", "QUOTE") == "almost started a war"


def test_quoted_spans_handle_straight_curly_and_chinese_quotes():
    text = 'He said "entirely false" and “almost started a war” and 「完全是错误的」.'
    assert [q for _, q in quoted_spans(text)] == [
        "entirely false",
        "almost started a war",
        "完全是错误的",
    ]


def test_extract_claims_from_origin_is_deterministic_and_tagged():
    text = origin_text()
    claims = extract_claims(text, "en")
    again = extract_claims(text, "en")
    assert [c.text for c in claims] == [c.text for c in again]
    assert [c.claim_id for c in claims] == list(range(1, len(claims) + 1))
    assert 10 <= len(claims) <= 20
    labels = {e.label for c in claims for e in c.entities}
    assert {"ORG", "GPE", "CARDINAL", "QUOTE", "PERSON"} <= labels
    norms = {e.norm for c in claims for e in c.entities}
    assert {
        "united states",
        "china",
        "pentagon",
        "pete hegseth",
        "4",
        "almost started a war",
    } <= norms
    # every claim carries at least one entity, and sentences without entities are dropped
    assert all(c.entities for c in claims)
    assert not any("Any US operation" in c.text and not c.entities for c in claims)


def test_claim_round_trips_through_json():
    c = extract_claims(origin_text(), "en")[0]
    row = {"claim_id": c.claim_id, "text": c.text, "entities_json": c.entities_json()}
    back = Claim.from_row(row)
    assert back.norms == c.norms and back.text == c.text


def test_chinese_model_splits_sentences_and_finds_entities():
    text = extract.extract(fx("pickup_c.html"), content_type="text/html").text
    claims = extract_claims(text, "zh")
    assert claims
    norms = {e.norm for c in claims for e in c.entities}
    assert "pentagon" in norms  # 五角大楼 via the alias table
    assert "完全是错误的" in norms  # Chinese straight-quoted span
