from ttw_trace.claims import Entity, Sentence, analyse, extract_claims
from ttw_trace.ledger import (
    KIND_ADDITION,
    KIND_ATTRIBUTION,
    KIND_OMISSION,
    KIND_QUOTE,
    attribution_entities,
    compare,
    needs_manual_comparison,
    origin_attribution_set,
)

from ttw_core import extract

from .conftest import fx


def _text(name: str) -> str:
    return extract.extract(fx(name), content_type="text/html").text


def _compare(pickup_name: str, min_shared: int = 2):
    origin = _text("origin_cnn.html")
    claims = extract_claims(origin, "en")
    origin_sentences = analyse(origin, "en")
    pickup = analyse(_text(pickup_name), "en")
    return claims, compare(claims, origin_sentences, origin, pickup, min_shared)


def test_planted_additions_are_found():
    _, entries = _compare("pickup_a.html")
    adds = {(e.entity_norm, e.detail) for e in entries if e.kind == KIND_ADDITION}
    norms = {n for n, _ in adds}
    assert "iran" in norms  # "bound for Iran"
    assert "us special operations command pacific" in norms  # "SOCPAC analyst"
    assert "yong sheng" in norms and "us fifth fleet" in norms
    assert "united states" not in norms and "china" not in norms and "pentagon" not in norms
    # each addition names the sentence and the unmatched entity
    iran = next(e for e in entries if e.entity_norm == "iran")
    assert "bound for Iran" in iran.pickup_sentence and iran.detail == "GPE: Iran"


def test_planted_omission_is_reported_and_kept_claims_are_not():
    claims, entries = _compare("pickup_a.html")
    omitted = {e.origin_claim_id for e in entries if e.kind == KIND_OMISSION}
    hegseth = next(c.claim_id for c in claims if "Hegseth" in c.text)
    assert hegseth in omitted
    kept = next(c.claim_id for c in claims if "entirely false" in c.text)
    assert kept not in omitted
    assert all(
        e.detail.startswith("no pickup sentence shares") for e in entries if e.kind == KIND_OMISSION
    )


def test_omission_threshold_is_configurable():
    _, strict = _compare("pickup_b.html", min_shared=3)
    _, loose = _compare("pickup_b.html", min_shared=1)
    n_strict = sum(1 for e in strict if e.kind == KIND_OMISSION)
    n_loose = sum(1 for e in loose if e.kind == KIND_OMISSION)
    assert n_loose <= n_strict


def test_attribution_change_and_fabricated_quote():
    _, entries = _compare("pickup_a.html")
    attr = {e.entity_norm for e in entries if e.kind == KIND_ATTRIBUTION}
    assert "cnn" in attr and "reuters" in attr
    assert "sources" not in attr  # "according to one of the sources" matches the origin
    quotes = [e for e in entries if e.kind == KIND_QUOTE]
    assert len(quotes) == 1
    assert "no operation was ever authorized" in quotes[0].detail
    # the verbatim origin quote "entirely false" is not flagged
    assert not any("entirely false" in e.detail for e in quotes)


def test_faithful_wire_copy_has_few_rows():
    _, entries = _compare("pickup_b.html")
    kinds = [e.kind for e in entries]
    assert KIND_QUOTE not in kinds
    adds = {e.entity_norm for e in entries if e.kind == KIND_ADDITION}
    # the planted additions plus the wire dateline (Washington, Reuters), nothing else
    assert adds == {"iran", "us special operations command pacific", "washington", "reuters"}


def test_attribution_entities_prefer_the_closest_candidate():
    s = Sentence(
        text="The ship was intercepted, CNN reported on Thursday, citing four sources.",
        entities=[Entity(label="ORG", text="CNN", norm="cnn", start=26)],
    )
    assert [(p, e.norm) for p, e in attribution_entities(s)] == [
        ("reported", "cnn"),
        ("sources", "sources"),
    ]
    generic = Sentence(text="It was entirely false, according to one official.", entities=[])
    assert [(p, e.norm) for p, e in attribution_entities(generic)] == [("according to", "sources")]
    assert attribution_entities(Sentence(text="Nothing was reported here.", entities=[])) == []


def test_origin_attribution_set_and_language_gate():
    origin = _text("origin_cnn.html")
    assert origin_attribution_set(analyse(origin, "en")) == {"sources"}
    assert needs_manual_comparison("en", "zh") is True
    assert needs_manual_comparison("zh", "zh-TW") is False
    assert needs_manual_comparison(None, "en") is False
