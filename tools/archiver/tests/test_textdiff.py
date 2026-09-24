from ttw_archiver.textdiff import compare, split_sentences

from ttw_core import extract

from .conftest import fx


def text_of(name: str) -> str:
    return extract.extract(fx(name), content_type="text/html").text


def test_split_sentences_latin_and_cjk():
    s = split_sentences("One. Two!  Three?\n\n四。五！六")
    assert s == ["One.", "Two!", "Three?", "四。", "五！", "六"]


def test_material_change_detected():
    d = compare(text_of("article_v1.html"), text_of("article_v2.html"))
    assert d.changed
    assert any("Special Operations Command Pacific" in ln for ln in d.added_lines)
    assert any("not aware of the matter" in ln for ln in d.removed_lines)
    assert d.added_chars > 20 and d.removed_chars > 20
    assert d.unified_diff.startswith("--- previous")


def test_template_churn_is_not_a_change():
    d = compare(text_of("article_v1.html"), text_of("article_v1_template_churn.html"))
    assert not d.changed
    assert d.added_chars == 0 and d.removed_chars == 0
    assert d.unified_diff == ""


def test_small_edit_stored_but_not_flagged():
    a = "The vessel carried four containers. It sailed on Monday."
    b = "The vessel carried five containers. It sailed on Monday."
    d = compare(a, b)
    assert not d.changed
    assert "-The vessel carried four containers." in d.unified_diff
    assert "+The vessel carried five containers." in d.unified_diff
    assert d.added_chars <= 4 and d.removed_chars <= 4  # "f" is shared, so 3 each


def test_threshold_is_exclusive():
    base = "Alpha beta gamma delta. Second sentence here."
    exactly_20 = base + " " + "x" * 20 + "."  # 21 chars added including the full stop
    d = compare(base, base + " " + "y" * 19 + ".")  # 20 chars: not flagged
    assert not d.changed and d.added_chars == 20
    d2 = compare(base, exactly_20)
    assert d2.changed and d2.added_chars == 21


def test_whitespace_only_difference_ignored():
    d = compare("A  sentence   here.\n\nAnother.", "A sentence here.\nAnother.")
    assert not d.changed and d.unified_diff == ""
