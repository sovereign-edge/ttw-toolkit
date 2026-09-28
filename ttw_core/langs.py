"""Language codes and script handling shared by the tracers.

Canonical codes: en, zh-Hans, zh-Hant, ru. Anything a provider or a page declares is
normalised to these (other languages keep their two-letter code). Chinese script is
decided by counting characters that exist in one script only, with OpenCC's character
conversion as the oracle: a character that changes under t2s is Traditional-only, one
that changes under s2t is Simplified-only. Everything is deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

EN, ZH_HANS, ZH_HANT, RU = "en", "zh-Hans", "zh-Hant", "ru"
CANONICAL = (EN, ZH_HANS, ZH_HANT, RU)
DEFAULT_LANGS = [EN, ZH_HANS, ZH_HANT, RU]
LANG_NAMES = {
    EN: "English",
    ZH_HANS: "Chinese (Simplified)",
    ZH_HANT: "Chinese (Traditional)",
    RU: "Russian",
}

_HANS_ALIASES = {"zh", "zh-cn", "zh-sg", "zh-my", "zh-hans", "zh-hans-cn", "zh-hans-sg", "cmn"}
_HANT_ALIASES = {"zh-tw", "zh-hk", "zh-mo", "zh-hant", "zh-hant-tw", "zh-hant-hk", "zh-hant-mo"}
_NAMES = {"english": EN, "chinese": ZH_HANS, "russian": RU, "mandarin": ZH_HANS}
HANT_COUNTRIES = {"taiwan", "hong kong", "macau", "macao", "tw", "hk", "mo"}

_HAN = re.compile(r"[㐀-䶿一-鿿]")
_KANA = re.compile(r"[぀-ヿ]")
_CYR = re.compile(r"[Ѐ-ӿ]")
_LAT = re.compile(r"[A-Za-z]")

HAN_WEIGHT = 3  # one Chinese character carries about as much as three Latin letters
MIXED_SHARE = 0.25  # a second script above this share of the weighted total means mixed
SCRIPT_MIXED_RATIO = 0.2  # Hans-only versus Hant-only counts closer than this: mixed


def normalise_lang(code: str | None) -> str | None:
    """'zh-TW' -> 'zh-Hant', 'zh' -> 'zh-Hans', 'en-GB' -> 'en', 'RU' -> 'ru'.

    Plain 'zh' normalises to zh-Hans because a single label is needed; for searching,
    expand_langs turns it into both scripts. Unknown languages keep their base code.
    """
    if code is None:
        return None
    c = str(code).strip().replace("_", "-").lower()
    if not c:
        return None
    if c in _NAMES:
        return _NAMES[c]
    if c in _HANS_ALIASES:
        return ZH_HANS
    if c in _HANT_ALIASES:
        return ZH_HANT
    if c.startswith("zh"):
        return ZH_HANT if "hant" in c else ZH_HANS
    return c.split("-")[0]


def expand_langs(codes: Iterable[str] | str | None) -> list[str]:
    """Canonical codes in order, without repeats. Plain 'zh' means both scripts; an
    empty input means the four default languages."""
    if codes is None:
        return list(DEFAULT_LANGS)
    if isinstance(codes, str):
        codes = codes.split(",")
    out: list[str] = []
    for raw in codes:
        raw = (raw or "").strip()
        if not raw:
            continue
        if raw.replace("_", "-").lower() in ("zh", "chinese", "cmn", "mandarin"):
            found = [ZH_HANS, ZH_HANT]
        else:
            n = normalise_lang(raw)
            found = [n] if n else []
        for f in found:
            if f not in out:
                out.append(f)
    return out or list(DEFAULT_LANGS)


def is_chinese(code: str | None) -> bool:
    return (normalise_lang(code) or "").startswith("zh")


def base_lang(code: str | None) -> str:
    """'zh-Hant' -> 'zh', 'ru' -> 'ru', None -> 'en': the language without its script."""
    n = normalise_lang(code)
    return n.split("-")[0] if n else "en"


@lru_cache(maxsize=2)
def _converter(config: str):
    from opencc import OpenCC

    return OpenCC(config)


def to_simplified(text: str) -> str:
    return _converter("t2s").convert(text) if text and _HAN.search(text) else text


def to_traditional(text: str) -> str:
    return _converter("s2t").convert(text) if text and _HAN.search(text) else text


def to_traditional_tw(text: str) -> str:
    """Traditional with Taiwan vocabulary (人工智能 becomes 人工智慧 where OpenCC knows it)."""
    return _converter("s2twp").convert(text) if text and _HAN.search(text) else text


@lru_cache(maxsize=20000)
def _char_kind(ch: str) -> str:
    """'t' Traditional-only, 's' Simplified-only, '' shared by both scripts."""
    if _converter("t2s").convert(ch) != ch:
        return "t"
    if _converter("s2t").convert(ch) != ch:
        return "s"
    return ""


def script_counts(text: str) -> dict[str, int]:
    han = _HAN.findall(text or "")
    kinds = [_char_kind(c) for c in han]
    return {
        "han": len(han),
        "hant_only": kinds.count("t"),
        "hans_only": kinds.count("s"),
        "kana": len(_KANA.findall(text or "")),
        "cyrillic": len(_CYR.findall(text or "")),
        "latin": len(_LAT.findall(text or "")),
    }


def han_script(text: str) -> str | None:
    """'Hans', 'Hant' or 'mixed' for Chinese text; None when no character decides it."""
    c = script_counts(text)
    t, s = c["hant_only"], c["hans_only"]
    if t == 0 and s == 0:
        return None
    if min(t, s) / max(t, s) >= SCRIPT_MIXED_RATIO and min(t, s) >= 2:
        return "mixed"
    return "Hant" if t > s else "Hans"


def detect_script(text: str) -> str:
    """'Hans', 'Hant', 'Cyrl', 'Latn' or 'mixed'. Chinese text with no deciding
    character counts as Hans; empty text as Latn."""
    c = script_counts(text)
    weights = {"han": c["han"] * HAN_WEIGHT, "cyrillic": c["cyrillic"], "latin": c["latin"]}
    total = sum(weights.values())
    if total == 0:
        return "Latn"
    top = max(weights, key=lambda k: weights[k])
    if weights["han"] / total >= MIXED_SHARE and weights["cyrillic"] / total >= MIXED_SHARE:
        return "mixed"
    if top == "latin":
        return "Latn"
    if top == "cyrillic":
        return "Cyrl"
    return han_script(text) or "Hans"


def _langid(text: str) -> str | None:
    try:
        import py3langid
    except Exception:  # pragma: no cover
        return None
    if len(text) < 20:
        return None
    try:
        lang, _ = py3langid.classify(text[:20000])
    except Exception:  # pragma: no cover
        return None
    return lang


def page_lang(text: str, declared: str | None = None, country: str | None = None) -> str | None:
    """Canonical language of a page from its text, its declared html lang and, for
    Chinese with no deciding character, its source country. The script check wins over
    the declaration: a page declared zh-CN but written in Traditional is zh-Hant."""
    decl = normalise_lang(declared)
    text = text or ""
    counts = script_counts(text)
    if not (counts["han"] or counts["cyrillic"] or counts["latin"]):
        if is_chinese(decl) and country and country.strip().lower() in HANT_COUNTRIES:
            return ZH_HANT
        return decl
    script = detect_script(text)
    if script in ("Hans", "Hant") or (script == "mixed" and counts["cyrillic"] == 0):
        if counts["kana"] > counts["han"] * 0.1 and decl not in (ZH_HANS, ZH_HANT):
            return "ja"
        decided = han_script(text)
        if decided == "Hant":
            return ZH_HANT
        if decided == "Hans":
            return ZH_HANS
        if decl == ZH_HANT or (country and country.strip().lower() in HANT_COUNTRIES):
            return ZH_HANT
        if decided == "mixed":
            c = script_counts(text)
            return ZH_HANT if c["hant_only"] > c["hans_only"] else ZH_HANS
        return ZH_HANS
    if script == "Cyrl":
        guess = _langid(text)
        if guess in (None, "ru") or decl == RU:
            return RU
        return normalise_lang(guess)
    if script == "mixed":
        return decl or normalise_lang(_langid(text))
    guess = _langid(text)
    if decl and not is_chinese(decl) and decl != RU:
        return decl
    return normalise_lang(guess) or decl or EN
