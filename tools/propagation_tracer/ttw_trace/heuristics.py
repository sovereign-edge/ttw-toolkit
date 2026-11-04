"""Small deterministic heuristics: wire-copy detection and the Chinese script rule.

Both are candidate signals for a human, so each returns the rule that fired.
"""

from __future__ import annotations

import re

from ttw_core.langs import HANT_COUNTRIES, han_script

TW_HK_COUNTRIES = HANT_COUNTRIES

_WIRE_CASED = re.compile(r"\b(AFP|AP)\b")
_WIRE_ANY = re.compile(r"\b(Reuters|Associated Press|Xinhua)\b", re.IGNORECASE)
_WIRE_CJK = re.compile(r"(新华|新華|法新社|路透)")
_WIRE_DOMAIN = re.compile(r"(reuters|apnews|xinhua|afp)")

WIRE_TEXT_WINDOW = 400


def traditional_rule(title: str | None, country: str | None) -> str | None:
    """Return the rule that marks a Chinese-language hit as Traditional (zh-Hant) before
    it is captured, or None.

    GDELT does not distinguish Traditional from Simplified Chinese. Rule 1: the title is
    written in Traditional characters (ttw_core.langs counts the characters that exist
    in one script only). Rule 2: the source country is Taiwan, Hong Kong or Macau.
    After capture the page text decides (ttw_core.langs.page_lang).
    """
    if title and han_script(title) == "Hant":
        return "traditional_chars_in_title"
    if country and country.strip().lower() in HANT_COUNTRIES:
        return "country_tw_hk"
    return None


def is_wire(
    text: str | None = None,
    title: str | None = None,
    outlet: str | None = None,
    byline: str | None = None,
) -> tuple[bool, str | None]:
    """Heuristic wire-copy flag. Looks at the byline, the title, the first 400 characters
    of the text, and the outlet domain for AFP, Reuters, AP, Associated Press, Xinhua
    and their Chinese names. Returns (flag, reason)."""
    for label, sample in (("byline", byline), ("title", title)):
        hit = _match_text(sample)
        if hit:
            return True, f"{label}: {hit}"
    if text:
        hit = _match_text(text[:WIRE_TEXT_WINDOW])
        if hit:
            return True, f"text: {hit}"
    if outlet:
        m = _WIRE_DOMAIN.search(outlet.lower())
        if m:
            return True, f"outlet: {m.group(1)}"
    return False, None


def _match_text(sample: str | None) -> str | None:
    if not sample:
        return None
    for rx in (_WIRE_CASED, _WIRE_ANY, _WIRE_CJK):
        m = rx.search(sample)
        if m:
            return m.group(1)
    return None
