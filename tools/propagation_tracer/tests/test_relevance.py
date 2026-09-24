from ttw_trace.claims import analyse, extract_claims
from ttw_trace.relevance import OriginProfile, assess, outlet_label

from ttw_core import extract

from .conftest import ORIGIN, fx


def _text(name: str) -> str:
    return extract.extract(fx(name), content_type="text/html").text


def _profile() -> OriginProfile:
    origin = _text("origin_cnn.html")
    return OriginProfile.build(extract_claims(origin, "en"), origin, ORIGIN)


def test_outlet_label():
    assert outlet_label("https://www.cnn.com/2026/09/18/politics/x") == "cnn"
    assert outlet_label("https://news.bbc.co.uk/2/hi/x.stm") == "bbc"
    assert outlet_label("https://edition.cnn.com/x") == "cnn"
    assert outlet_label("https://www.dw.com/en/x") is None  # too short to match safely
    assert outlet_label("https://localhost/x") is None


def test_origin_profile_has_entities_quotes_outlet_and_shingles():
    prof = _profile()
    assert prof.outlet == "cnn"
    assert {"united states", "china", "artificial intelligence", "pentagon"} <= set(prof.entities)
    assert "4" not in prof.entities  # numbers and dates are not relevance evidence
    assert prof.top[0] in ("united states", "artificial intelligence")
    assert len(prof.top) <= 10
    assert "entirely false" in prof.quotes and "almost started a war" in prof.quotes
    assert "hallucination" not in prof.quotes  # a one-word quote is not distinctive
    assert len(prof.shingles) > 50


def test_assess_relevant_pickup_and_irrelevant_digest():
    prof = _profile()
    a = _text("pickup_a.html")
    r = assess(prof, a, analyse(a, "en"))
    assert r.relevant and r.anchored and r.outlet_named
    assert r.shared >= 6 and 0 < r.score <= 1
    assert "entirely false" in r.quotes
    assert r.detail.startswith("shared ") and "origin outlet cnn named" in r.detail
    e = _text("pickup_e.html")
    r = assess(prof, e, analyse(e, "en"))
    assert not r.relevant and not r.anchored and r.quotes == [] and r.outlet_named is False
    assert r.entities == ["artificial intelligence", "united states"] and r.shared == 2
    assert r.verbatim_runs < 3
    assert r.detail.startswith("not relevant: fewer than 3 shared entities and no anchor")
    # the gate is tunable: count only, or a lower count
    assert assess(prof, e, analyse(e, "en"), min_relevance=2, require_anchor=False).relevant
    assert not assess(prof, e, analyse(e, "en"), min_relevance=3, require_anchor=False).relevant


def test_anchor_by_verbatim_runs_alone():
    prof = _profile()
    origin = _text("origin_cnn.html")
    # an uncredited copy of two origin paragraphs, with the outlet name removed
    copy = "\n".join(origin.splitlines()[2:5]).replace("CNN", "the network")
    r = assess(prof, copy, analyse(copy, "en"))
    assert not r.outlet_named and r.verbatim_runs >= 3 and r.anchored and r.relevant
