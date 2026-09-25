"""Search queries built from an origin: GDELT phrases, Brave and Google queries."""

from __future__ import annotations

import re

from ttw_cite.patterns import has_cjk

GDELT_MAX_CHARS = 200
GDELT_MIN_WORD = 3
FRAGMENT_WORDS = 8

_DASHES = chr(0x2013) + chr(0x2014)  # en and em dash, kept out of the source as literals
_SPLIT = re.compile(r"[\s:;,.!?()\[\]\"“”'‘’|/" + _DASHES + r"]+|\s-\s")
# Kicker labels that are not part of the story: "Exclusive: ...", "Analysis | ...".
_KICKER = re.compile(
    r"^\s*(?:exclusive|breaking|analysis|opinion|explainer|live|watch|video|update|updated)"
    r"\s*[:|" + _DASHES + r"-]\s*",
    re.IGNORECASE,
)


def strip_kicker(headline: str) -> str:
    return _KICKER.sub("", headline or "", count=1).strip()


def _runs(headline: str) -> list[list[str]]:
    """Consecutive words of GDELT_MIN_WORD or more characters, split at short words and
    punctuation, so every quoted phrase is one GDELT accepts."""
    runs: list[list[str]] = [[]]
    for token in _SPLIT.split(headline):
        w = token.strip("-")
        if not w:
            runs.append([])
            continue
        if len(w) < GDELT_MIN_WORD and not has_cjk(w):
            runs.append([])
            continue
        runs[-1].append(w)
    return [r for r in runs if r]


def headline_query(headline: str, max_chars: int = GDELT_MAX_CHARS) -> str | None:
    """The headline as quoted phrases for GDELT. Words shorter than three characters
    split the headline into separate phrases; single leftover words are kept bare."""
    headline = strip_kicker(headline)
    if not headline:
        return None
    if has_cjk(headline):
        phrase = re.sub(r"\s+", "", headline.strip())
        return f'"{phrase[: max_chars - 2]}"' if len(phrase) >= 2 else None
    parts: list[str] = []
    for run in _runs(headline):
        parts.append(f'"{" ".join(run)}"' if len(run) > 1 else run[0])
    while parts and len(" ".join(parts)) > max_chars:
        if len(parts) > 1:
            shortest = min(range(len(parts)), key=lambda i: len(parts[i]))
            parts.pop(shortest)
            continue
        words = parts[0].strip('"').split()
        if len(words) <= 2:
            break
        parts[0] = '"' + " ".join(words[:-1]) + '"'
    return " ".join(parts) or None


def entity_query(outlet: str | None, entities: list[str], limit: int = 3) -> str | None:
    """Outlet name plus the most frequent origin entities, e.g. '"CNN" "Chinese ship" nuclear'."""
    terms: list[str] = []

    def add(term: str) -> bool:
        words = term.split()
        if not words:
            return False
        if not has_cjk(term) and any(len(w) < GDELT_MIN_WORD for w in words):
            return False
        quoted = f'"{term}"' if len(words) > 1 or has_cjk(term) else term
        if quoted.lower() in (t.lower() for t in terms):
            return False
        terms.append(quoted)
        return True

    if outlet:
        add(outlet.strip())
    n = 0
    for e in entities:
        if n >= limit:
            break
        if add(e.strip()):
            n += 1
    return " ".join(terms) if n else None


def headline_fragment(headline: str, words: int = FRAGMENT_WORDS) -> str:
    """The first few words of the headline for a web search engine."""
    if has_cjk(headline):
        return headline.strip()[: words * 3]
    toks = [t for t in re.split(r"\s+", strip_kicker(headline)) if t]
    return " ".join(toks[:words]).strip(" :,-")


def web_queries(url: str, headline: str | None, outlet: str | None) -> list[str]:
    """Queries for a web search API: the URL in quotes, the headline in quotes, the outlet
    plus a headline fragment."""
    out = [f'"{url}"']
    if headline and headline.strip():
        out.append(f'"{headline.strip()}"')
        frag = headline_fragment(headline)
        if outlet and frag:
            out.append(f'{outlet} "{frag}"')
    return out
