"""Sentence splitting, headline matching and attribution patterns, English and Chinese.

Everything is deterministic regex work over extracted text; the result always carries
the sentence that matched so a reader can check it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CJK = re.compile(r"[㐀-䶿一-鿿]")
_WS = re.compile(r"\s+")
_SENT_LATIN = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘(\[])|\n+")
_SENT_CJK = re.compile(r"(?<=[。！？；])|\n+")
_WORD = re.compile(r"[\w'’-]+")
STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "after",
    "into",
    "over",
    "has",
    "have",
    "had",
    "was",
    "were",
    "are",
    "its",
    "his",
    "her",
    "their",
    "who",
    "what",
    "how",
    "why",
    "when",
    "says",
    "said",
    "than",
    "then",
    "about",
    "amid",
    "but",
    "not",
    "out",
    "off",
}
HEADLINE_MIN_SHARE = 0.8


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text or ""))


def squash(text: str) -> str:
    return _WS.sub(" ", (text or "").replace("\xa0", " ")).strip()


def sentences(text: str) -> list[str]:
    """Split text into sentences: full stops and newlines for Latin script, the CJK
    stops for Chinese. Short fragments are kept; the caller decides what to match."""
    if not text:
        return []
    rx = _SENT_CJK if has_cjk(text) and len(_CJK.findall(text)) > len(text) / 4 else _SENT_LATIN
    return [s for s in (squash(x) for x in rx.split(text)) if s]


def content_words(text: str) -> list[str]:
    """Lowercased words of three or more characters that are not stopwords, in order."""
    return [
        w.lower() for w in _WORD.findall(text or "") if len(w) >= 3 and w.lower() not in STOPWORDS
    ]


def _in_order_share(needle: list[str], hay: list[str]) -> float:
    if not needle:
        return 0.0
    i = 0
    for w in hay:
        if i < len(needle) and w == needle[i]:
            i += 1
    return i / len(needle)


@dataclass
class HeadlineMatch:
    sentence: str
    share: float
    verbatim: bool


def headline_in(
    headline: str, text: str, min_share: float = HEADLINE_MIN_SHARE
) -> HeadlineMatch | None:
    """Verbatim (case-insensitive, whitespace-normalised) match of the headline in the
    text, else a sentence carrying at least min_share of the headline's content words in
    order. Chinese headlines match as a substring only."""
    h = squash(headline).lower()
    if len(h) < 8:
        return None
    low = squash(text).lower()
    if h in low:
        pos = low.find(h)
        start = max(0, low.rfind(". ", 0, pos) + 2 if low.rfind(". ", 0, pos) >= 0 else 0)
        end = low.find(". ", pos + len(h))
        end = len(low) if end < 0 else end + 1
        return HeadlineMatch(sentence=squash(text)[start:end].strip(), share=1.0, verbatim=True)
    if has_cjk(h):
        return None
    words = content_words(headline)
    if len(words) < 3:
        return None
    best: HeadlineMatch | None = None
    for s in sentences(text):
        share = _in_order_share(words, content_words(s))
        if share >= min_share and (best is None or share > best.share):
            best = HeadlineMatch(sentence=s, share=round(share, 3), verbatim=False)
    return best


# Attribution patterns. {X} is replaced by an alternation of the outlet's names.
ATTRIBUTION_EN = [
    r"according to (?:the )?{X}",
    r"{X}(?:,? which)?(?: has| had| also| earlier| previously)? (?:first )?"
    r"(?:reported|reports|revealed)",
    r"reported (?:first )?by (?:the )?{X}",
    r"{X}, citing",
    r"as (?:the )?{X} (?:first |has |had )?reported",
    r"\bper (?:the )?{X}",
    r"\bvia (?:the )?{X}",
    r"\bciting (?:a |an )?(?:report (?:by|from|in) )?(?:the )?{X}",
    r"{X}(?:'s|’s) (?:report|reporting|story|article|investigation)",
    r"(?:report|reporting|story|article) (?:by|from|in) (?:the )?{X}",
]
# {P} allows a bracketed abbreviation after the name: 美国有线电视新闻网（CNN）报道.
_PAREN = r"(?:（[^）]{1,24}）|\([^)]{1,24}\))?"
ATTRIBUTION_ZH = [
    r"据{X}",
    r"據{X}",
    r"{X}{P}报道",
    r"{X}{P}報道",
    r"{X}{P}报导",
    r"{X}{P}報導",
    r"引述{X}",
    r"援引{X}",
    r"{X}{P}称",
    r"{X}{P}稱",
    r"{X}{P}的报道",
    r"{X}{P}的報道",
]


def _alternation(names: list[str]) -> str:
    parts = []
    for n in sorted({n.strip() for n in names if n and n.strip()}, key=len, reverse=True):
        esc = re.escape(n)
        if has_cjk(n):
            parts.append(esc)
        else:
            # Latin names need a boundary against Latin letters only: 据CNN报道 must match.
            parts.append(r"(?<![A-Za-z0-9.])" + esc + r"(?![A-Za-z0-9])")
    return "(?:" + "|".join(parts) + ")" if parts else ""


def compile_attribution(names: list[str]) -> list[re.Pattern]:
    alt = _alternation(names)
    if not alt:
        return []
    # Chinese patterns always apply: a Chinese page writes 据CNN报道 with the Latin name.
    out = [re.compile(p.replace("{X}", alt), re.IGNORECASE) for p in ATTRIBUTION_EN]
    out += [re.compile(p.replace("{X}", alt).replace("{P}", _PAREN)) for p in ATTRIBUTION_ZH]
    return out


@dataclass
class AttributionMatch:
    sentence: str
    matched: str
    pattern: str


def find_attribution(text: str, names: list[str]) -> AttributionMatch | None:
    """The first sentence in which an attribution pattern names one of the outlet's
    names, with the exact matched span."""
    rxs = compile_attribution(names)
    if not rxs:
        return None
    for s in sentences(text):
        for rx in rxs:
            m = rx.search(s)
            if m:
                return AttributionMatch(sentence=s, matched=m.group(0), pattern=rx.pattern[:60])
    return None


def attribution_phrases(names: list[str]) -> list[str]:
    """Plain phrases (no regex) for a full-text search index: 'according to CNN', ..."""
    out: list[str] = []
    for n in names:
        n = n.strip()
        if len(n) < 3:
            continue
        if n.endswith(("报道", "報道", "报导", "報導")):
            out.append(n)  # an alias that already is the attribution form
        elif has_cjk(n):
            out += [f"据{n}", f"{n}报道", f"{n}報道"]
        else:
            out += [f"according to {n}", f"{n} reported", f"{n} reports", f"citing {n}"]
    return out
