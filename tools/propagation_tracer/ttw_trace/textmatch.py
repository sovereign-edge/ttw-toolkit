"""Sentence splitting, headline matching and attribution patterns: English, Chinese in
both scripts, and Russian.

Everything is deterministic regex work over extracted text; the result always carries
the sentence that matched so a reader can check it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from ttw_core.langs import to_simplified, to_traditional

_CJK = re.compile(r"[㐀-䶿一-鿿]")
_WS = re.compile(r"\s+")
_CYR = re.compile(r"[Ѐ-ӿ]")
# One splitter for every script: Chinese stops, then Latin and Cyrillic stops followed by
# a capital, a digit or an opening quote (including the Russian «), then newlines.
_SENT = re.compile(r"(?<=[。！？；])\s*|(?<=[.!?…])[\"'”’»)]*\s+(?=[A-ZА-ЯЁ0-9\"'“‘«(\[])|\n+")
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


def has_cyrillic(text: str) -> bool:
    return bool(_CYR.search(text or ""))


def sentences(text: str) -> list[str]:
    """Split text into sentences: full stops and newlines for Latin and Cyrillic script,
    the CJK stops for Chinese. Short fragments are kept; the caller decides what to match."""
    if not text:
        return []
    return [s for s in (squash(x) for x in _SENT.split(text)) if s]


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
# Both scripts are listed; names are matched in both scripts too (see _alternation).
ATTRIBUTION_ZH = [
    r"据{X}",
    r"據{X}",
    r"根据{X}",
    r"根據{X}",
    r"{X}{P}(?:\d{1,2}日)?报道",
    r"{X}{P}(?:\d{1,2}日)?報道",
    r"{X}{P}(?:\d{1,2}日)?报导",
    r"{X}{P}(?:\d{1,2}日)?報導",
    r"引述{X}",
    r"援引{X}",
    r"{X}{P}称",
    r"{X}{P}稱",
    r"{X}{P}指出",
    r"{X}{P}消息",
    r"{X}{P}的报道",
    r"{X}{P}的報道",
    r"{X}{P}的報導",
]
# {D} allows the kind of outlet between the verb and the name: по данным телеканала CNN,
# со ссылкой на газету «Нью-Йорк Таймс».
_RU_DESCRIPTOR = (
    r"(?:(?:американск|британск|китайск|российск|западн)[а-яё]*\s+)?"
    r"(?:(?:телеканал|телекомпани|агентств|информагентств|информационн|газет|издани|портал|"
    r"журнал|радиостанци|сайт|служб)[а-яё]*\s+){0,2}[«\"“]?"
)
ATTRIBUTION_RU = [
    r"по данным {D}{X}",
    r"по информации {D}{X}",
    r"по сведениям {D}{X}",
    r"как сообща(?:ет|ют|л|ла|ло|ли) {D}{X}",
    r"как сообщил[аои]? {D}{X}",
    r"об этом сообща(?:ет|ют) {D}{X}",
    r"об этом (?:пишет|сообщил[аои]?) {D}{X}",
    r"сообща(?:ет|ют) {D}{X}",
    r"сообщил[аои]? {D}{X}",
    r"со ссылкой на {D}{X}",
    r"ссылаясь на {D}{X}",
    r"как пишет {D}{X}",
    r"пишет {D}{X}",
    r"как переда[её]т {D}{X}",
    r"переда[её]т {D}{X}",
    r"{X}[»\"”]?,? (?:сообща(?:ет|ют)|сообщил[аои]?|пишет|переда[её]т|утверждает)",
]
_RU_VOWEL_END = "аеёиоуыэюяйьъ"
_RU_ADJ_ENDINGS = ("ый", "ий", "ой", "ая", "яя", "ое", "ее", "ые", "ие")
_RU_TAIL = r"[а-яё]{0,3}"


def russian_stem_pattern(name: str) -> str:
    """A regex for a Cyrillic name or term in any case: each word of four or more
    letters loses its final vowel (an adjective its two-letter ending) and may take up
    to three letters, so Рейтер matches Рейтера, Новости matches Новостей and
    искусственный интеллект matches искусственного интеллекта. Short words and acronyms
    (РИА, ТАСС) match as written with an optional ending."""
    parts = []
    for word in re.split(r"(\s+|-)", name.strip()):
        if not word:
            continue
        if word.isspace():
            parts.append(r"\s+")
        elif word == "-":
            parts.append(r"[-\u2010\u2011 ]?")
        elif not _CYR.search(word):
            parts.append(re.escape(word))
        elif len(word) < 4:
            parts.append(re.escape(word) + r"[а-яё]{0,2}")
        else:
            low = word.lower()
            if len(word) >= 6 and low.endswith(_RU_ADJ_ENDINGS):
                stem = word[:-2]  # adjectives: искусственный, искусственного, искусственном
            elif low[-1] in _RU_VOWEL_END:
                stem = word[:-1]
            else:
                stem = word
            parts.append(re.escape(stem) + _RU_TAIL)
    return "".join(parts)


def name_variants(names: list[str]) -> list[str]:
    """The names plus, for Chinese ones, their form in the other script."""
    out: list[str] = []
    for n in names:
        n = (n or "").strip()
        if not n:
            continue
        forms = [n]
        if has_cjk(n):
            forms += [to_simplified(n), to_traditional(n)]
        for f in forms:
            if f not in out:
                out.append(f)
    return out


def _alternation(names: list[str]) -> str:
    parts = []
    for n in sorted(set(name_variants(names)), key=len, reverse=True):
        if has_cjk(n):
            parts.append(re.escape(n))
        elif has_cyrillic(n):
            parts.append(r"(?<![А-Яа-яЁё])" + russian_stem_pattern(n) + r"(?![А-Яа-яЁё])")
        else:
            # Latin names need a boundary against Latin letters only: 据CNN报道 must match.
            parts.append(r"(?<![A-Za-z0-9.])" + re.escape(n) + r"(?![A-Za-z0-9])")
    return "(?:" + "|".join(parts) + ")" if parts else ""


def compile_attribution(names: list[str]) -> list[re.Pattern]:
    return list(_compiled(tuple(names)))


@lru_cache(maxsize=256)
def _compiled(names: tuple[str, ...]) -> tuple[re.Pattern, ...]:
    alt = _alternation(list(names))
    if not alt:
        return ()
    # Chinese and Russian patterns always apply: a Chinese page writes 据CNN报道 and a
    # Russian page по данным CNN, both with the Latin name.
    out = [re.compile(p.replace("{X}", alt), re.IGNORECASE) for p in ATTRIBUTION_EN]
    out += [re.compile(p.replace("{X}", alt).replace("{P}", _PAREN)) for p in ATTRIBUTION_ZH]
    out += [
        re.compile(p.replace("{X}", alt).replace("{D}", _RU_DESCRIPTOR), re.IGNORECASE)
        for p in ATTRIBUTION_RU
    ]
    return tuple(out)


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
    """Plain phrases (no regex) for a full-text search index: 'according to CNN',
    'по данным CNN', '据美国有线电视新闻网', in the scripts the names are written in."""
    out: list[str] = []
    for n in name_variants(names):
        if len(n) < 3:
            continue
        if n.endswith(("报道", "報道", "报导", "報導")):
            out.append(n)  # an alias that already is the attribution form
        elif has_cjk(n):
            out += [f"据{n}", f"據{n}", f"{n}报道", f"{n}報道", f"{n}報導"]
        elif has_cyrillic(n):
            out += [f"по данным {n}", f"со ссылкой на {n}", f"сообщает {n}"]
        else:
            out += [f"according to {n}", f"{n} reported", f"{n} reports", f"citing {n}"]
            out += [f"по данным {n}", f"со ссылкой на {n}", f"据{n}", f"據{n}"]
    seen: list[str] = []
    for x in out:
        if x not in seen:
            seen.append(x)
    return seen
