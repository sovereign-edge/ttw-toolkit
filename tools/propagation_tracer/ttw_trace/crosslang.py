"""Relevance across languages without translation.

Within the origin's language the relevance gate compares entities found by spaCy. A
page in another language cannot be compared that way, so the case's approved terms form
an entity map (one entity, its approved forms in each language, plus the outlet names
from the alias table) and a shared entity is counted when any approved form appears in
the page. The gate then asks for an anchor as well: a link to the origin, an attribution
naming its outlet, or an approved translated quote or headline found verbatim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ttw_core.langs import EN, base_lang, normalise_lang, to_simplified
from ttw_trace.textmatch import has_cjk, has_cyrillic, russian_stem_pattern

DEFAULT_MIN_SHARED = 3
EntityMap = dict[str, dict[str, list[str]]]


def _find(term: str, text: str, text_simplified: str) -> bool:
    """A term is present: Chinese as a substring in either script, Russian by stem so
    that inflected forms match, Latin with word boundaries, all case-insensitive."""
    term = term.strip()
    if not term:
        return False
    if has_cjk(term):
        return term in text or to_simplified(term) in text_simplified
    if has_cyrillic(term):
        rx = r"(?<![А-Яа-яЁё])" + russian_stem_pattern(term) + r"(?![А-Яа-яЁё])"
        return re.search(rx, text, re.IGNORECASE) is not None
    return (
        re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, re.I)
        is not None
    )


def forms_for(entity_map: EntityMap, key: str, lang: str | None) -> list[str]:
    """Approved forms of an entity usable on a page of the given language: the forms of
    that language, of the other Chinese script for a Chinese page, and the Latin forms
    (a Russian or Chinese page often writes CNN or Pentagon in Latin letters)."""
    code = normalise_lang(lang)
    out: list[str] = []
    for form_lang, forms in entity_map.get(key, {}).items():
        same = form_lang == code or (
            base_lang(form_lang) == "zh" and base_lang(code) == "zh" and code is not None
        )
        latin = form_lang == EN
        for f in forms:
            if (same or latin or code is None) and f not in out:
                out.append(f)
    return out


@dataclass
class CrossRelevance:
    shared: int
    entities: list[str] = field(default_factory=list)  # entity keys found
    matched: dict[str, str] = field(default_factory=dict)  # entity key -> form found
    quotes: list[str] = field(default_factory=list)
    anchors: list[str] = field(default_factory=list)
    anchored: bool = False
    relevant: bool = False
    terms_available: bool = False
    detail: str = ""


def assess_crosslang(
    entity_map: EntityMap,
    text: str,
    lang: str | None,
    min_shared: int = DEFAULT_MIN_SHARED,
    anchors: list[str] | None = None,
    quotes: list[str] | None = None,
) -> CrossRelevance:
    """Count the mapped entities present in a page of another language and decide
    relevance: at least min_shared entities and an anchor. anchors are what the caller
    already confirmed ('link', 'attribution'); quotes are the approved translated quotes
    and headlines of the page's language, matched verbatim here."""
    text = text or ""
    simplified = to_simplified(text) if has_cjk(text) else text
    found: dict[str, str] = {}
    usable = 0
    for key in entity_map:
        forms = forms_for(entity_map, key, lang)
        native = [f for f in forms if has_cjk(f) or has_cyrillic(f)]
        if native:
            usable += 1
        for f in forms:
            if _find(f, text, simplified):
                found[key] = f
                break
    hit_quotes = [q for q in (quotes or []) if q and _find(q, text, simplified)]
    have = list(anchors or []) + (["translated quote"] if hit_quotes else [])
    shared = len(found)
    relevant = shared >= min_shared and bool(have)
    parts = [f"shared {shared} mapped entities"]
    if found:
        parts.append("found: " + ", ".join(f"{k} ({v})" for k, v in sorted(found.items())))
    parts.append("anchor: " + (", ".join(have) if have else "none"))
    if not usable:
        parts.append(f"no approved terms in {normalise_lang(lang) or 'this language'}")
    if not relevant:
        why = []
        if shared < min_shared:
            why.append(f"fewer than {min_shared} shared mapped entities")
        if not have:
            why.append("no anchor (no link, attribution or approved translated quote)")
        parts.insert(0, "not relevant: " + " and ".join(why))
    return CrossRelevance(
        shared=shared,
        entities=sorted(found),
        matched=found,
        quotes=hit_quotes,
        anchors=have,
        anchored=bool(have),
        relevant=relevant,
        terms_available=usable > 0,
        detail="; ".join(parts),
    )


def with_outlets(entity_map: EntityMap, origin_urls: list[str]) -> EntityMap:
    """The entity map plus the origin outlets' names in every language from the alias
    table, so an outlet named in the page counts as a shared entity."""
    from ttw_trace.outlets import names_by_lang

    out = {k: {lang: list(v) for lang, v in forms.items()} for k, forms in entity_map.items()}
    for url in origin_urls:
        by = names_by_lang(url)
        if not by:
            continue
        key = by["en"][0].lower() if by.get("en") else url
        slot = out.setdefault(key, {})
        for lang, names in by.items():
            for n in names:
                if n not in slot.setdefault(lang, []):
                    slot[lang].append(n)
    return out
