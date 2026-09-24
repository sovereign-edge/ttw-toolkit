"""Small deterministic heuristics: wire-copy detection and the zh-TW post-filter.

Both are candidate signals for a human, so each returns the rule that fired.
"""

from __future__ import annotations

import re

# Characters that exist only in the Traditional script (each has a distinct Simplified
# form). 船 is the same in both scripts, so it is deliberately not in this set.
TRADITIONAL_ONLY = set(
    "國軍們這個時間對關為會學體灣臺華電機東車門見語談認識讀書"
    "開發經濟係總統際處產業質應該讓與義議號報導艦執錄"
)
SIMPLIFIED_ONLY = set(
    "国军们这个时间对关为会学体湾台华电机东车门见语谈认识读书"
    "开发经济系总统际处产业质应该让与义议号报导舰执录"
)

TW_HK_COUNTRIES = {"taiwan", "hong kong", "macau", "macao", "tw", "hk", "mo"}

_WIRE_CASED = re.compile(r"\b(AFP|AP)\b")
_WIRE_ANY = re.compile(r"\b(Reuters|Associated Press|Xinhua)\b", re.IGNORECASE)
_WIRE_CJK = re.compile(r"(新华|新華|法新社|路透)")
_WIRE_DOMAIN = re.compile(r"(reuters|apnews|xinhua|afp)")

WIRE_TEXT_WINDOW = 400


def traditional_rule(title: str | None, country: str | None) -> str | None:
    """Return the rule that marks a Chinese-language hit as zh-TW, or None.

    GDELT does not distinguish Traditional from Simplified Chinese. Rule 1: the title
    contains at least one Traditional-only character and no Simplified-only character.
    Rule 2: the source country is Taiwan, Hong Kong or Macau.
    """
    if title:
        chars = set(title)
        if chars & TRADITIONAL_ONLY and not chars & SIMPLIFIED_ONLY:
            return "traditional_chars_in_title"
    if country and country.strip().lower() in TW_HK_COUNTRIES:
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
