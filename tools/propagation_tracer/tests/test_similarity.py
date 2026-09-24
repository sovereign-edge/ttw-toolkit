from ttw_trace.similarity import (
    NUM_HASHES,
    from_hex,
    group_duplicates,
    is_cjk,
    minhash,
    shingles,
    similarity,
    to_hex,
)

from ttw_core import extract

from .conftest import fx


def _text(name: str) -> str:
    return extract.extract(fx(name), content_type="text/html").text


def test_shingles_are_words_for_latin_and_characters_for_cjk():
    latin = shingles("The US military swung into action with plans to intercept", 5)
    assert "the us military swung into" in latin and "swung into action with plans" in latin
    assert all(len(s.split(" ")) == 5 for s in latin)
    assert not is_cjk("The US military swung into action")
    cjk = shingles("美军因AI错误情报险些登临中国船只", 5)
    assert is_cjk("美军因AI错误情报险些登临中国船只")
    assert "军因AI错" in cjk and "登临中国船" in cjk
    assert all(len(s) == 5 for s in cjk)
    assert "美军因ai错" not in cjk  # CJK shingles keep case and spacing as written
    # short texts still get one shingle; empty texts none
    assert shingles("only three words") == {"only three words"}
    assert shingles("   ") == set()
    assert minhash("") is None


def test_minhash_identical_unrelated_and_near_duplicate():
    a = _text("pickup_a.html")
    sig_a = minhash(a)
    assert len(sig_a) == NUM_HASHES and minhash(a) == sig_a  # deterministic
    assert similarity(sig_a, minhash(a)) == 1.0
    assert similarity(sig_a, minhash(_text("pickup_e.html"))) < 0.05
    near = similarity(sig_a, minhash(_text("pickup_d.html")))
    assert 0.6 <= near < 1.0
    assert similarity(sig_a, None) == 0.0
    # exact shingle-set Jaccard is inside the estimate's error band
    sa, sd = shingles(a), shingles(_text("pickup_d.html"))
    exact = len(sa & sd) / len(sa | sd)
    assert abs(near - exact) < 0.15


def test_minhash_cjk_texts():
    c = _text("pickup_c.html")
    assert similarity(minhash(c), minhash(c)) == 1.0
    changed = c.replace("美军", "美国军方", 1)
    assert 0.8 <= similarity(minhash(c), minhash(changed)) < 1.0
    assert similarity(minhash(c), minhash(_text("pickup_a.html"))) < 0.05


def test_hex_round_trip():
    sig = minhash("one two three four five six seven")
    text = to_hex(sig)
    assert len(text) == NUM_HASHES * 16 and from_hex(text) == sig
    assert to_hex(None) is None and from_hex(None) is None and from_hex("") is None


def test_group_duplicates_picks_earliest_and_is_transitive():
    base = "the quick brown fox jumps over the lazy dog again and again " * 20
    s1 = minhash(base)
    s2 = minhash(base.replace("lazy", "sleepy", 3))  # near s1
    s3 = minhash(base.replace("fox", "cat", 6))  # near s1, further from s2
    other = minhash("completely different words about markets and shipping rates " * 20)
    items = [
        (10, "2026-09-19T00:00:00Z", s1),
        (11, "2026-09-18T20:00:00Z", s2),  # earliest, so the representative
        (12, None, s3),
        (13, "2026-09-18T19:00:00Z", other),
        (14, "2026-09-18T19:00:00Z", None),  # no text, never grouped
    ]
    groups = group_duplicates(items, 0.6)
    assert len(groups) == 1
    g = groups[0]
    assert g.representative == 11 and g.members == [11, 10, 12]
    assert g.similarity[11] == 1.0 and g.similarity[10] >= 0.6
    assert similarity(s2, s3) < 0.6 < similarity(s1, s3)  # 12 joins through 10
    assert group_duplicates(items, 1.0) == []
