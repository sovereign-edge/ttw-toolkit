"""Search queries per language, built from approved terms. No translation happens here:
the terms were typed or approved by a person."""

from __future__ import annotations

from ttw_core.langs import EN, RU, ZH_HANS, ZH_HANT, normalise_lang
from ttw_trace.textmatch import has_cjk, has_cyrillic

ENTITY_TERMS_PER_QUERY = 2
MAX_COMBINED_QUERIES = 3
CJK_PHRASE_MIN_CHARS = 4
GDELT_MIN_CHARS = 3


def _quote(term: str) -> str:
    term = term.strip().replace('"', "")
    if has_cjk(term):
        return term  # Chinese has no word spaces; GDELT takes the run of characters
    return f'"{term}"' if " " in term else term


def is_phrase(term: str) -> bool:
    """A term specific enough to be searched on its own: several words, or four or more
    Chinese characters."""
    term = term.strip()
    if has_cjk(term):
        return len(term) >= CJK_PHRASE_MIN_CHARS
    return len(term.split()) >= 2


def native_queries(
    lang: str,
    outlet_names: list[str],
    entity_terms: list[str],
    phrases: list[str] | None = None,
) -> list[str]:
    """Queries for one language: the outlet name with two approved entity terms at a
    time (at most three such queries), then every approved phrase on its own."""
    out: list[str] = []
    names = [n for n in outlet_names if n.strip()][:1]
    terms = [t for t in entity_terms if t.strip() and t not in outlet_names]
    chunks = [
        terms[i : i + ENTITY_TERMS_PER_QUERY] for i in range(0, len(terms), ENTITY_TERMS_PER_QUERY)
    ][:MAX_COMBINED_QUERIES]
    for chunk in chunks:
        parts = [_quote(n) for n in names] + [_quote(t) for t in chunk]
        q = " ".join(parts)
        if q and q not in out and (names or len(chunk) > 1):
            out.append(q)
    for t in [*(phrases or []), *terms]:
        if is_phrase(t):
            q = f'"{t.strip()}"' if not has_cjk(t) else t.strip()
            if q not in out:
                out.append(q)
    return out


def longer_terms(query: str, min_chars: int = GDELT_MIN_CHARS) -> str | None:
    """The fallback after a 'keyword too short' refusal: the same query without the
    keywords shorter than min_chars. None when nothing changes or nothing is left."""
    kept, dropped = [], False
    for tok in _tokens(query):
        bare = tok.strip('"')
        short = any(len(w) < min_chars for w in bare.split()) if bare else True
        if short and ":" not in tok:
            dropped = True
        else:
            kept.append(tok)
    if not dropped or not kept:
        return None
    return " ".join(kept)


def _tokens(query: str) -> list[str]:
    out, buf, quoted = [], "", False
    for ch in query:
        if ch == '"':
            quoted = not quoted
            buf += ch
        elif ch.isspace() and not quoted:
            if buf:
                out.append(buf)
            buf = ""
        else:
            buf += ch
    if buf:
        out.append(buf)
    return out


def term_lang_fits(term: str, lang: str) -> bool:
    """Which languages a query is sent to: Chinese terms to Chinese sources, Cyrillic
    terms to Russian sources, Latin terms to every language (GDELT also indexes machine
    translations, so an English query restricted to Chinese or Russian sources finds
    native pages)."""
    code = normalise_lang(lang) or EN
    if has_cjk(term):
        return code in (ZH_HANS, ZH_HANT)
    if has_cyrillic(term):
        return code == RU
    return True
