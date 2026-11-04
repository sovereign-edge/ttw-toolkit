"""GDELT DOC 2.0 article search. Free, no key, one request every 5 seconds per IP.

Errors come back as HTTP 200 with a text/html body ("Your search contained a keyword
that was too short."), so the body is inspected, not just the status. Every response,
error or not, is handed to the sink to be stored as a raw capture.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import datetime
from urllib.parse import urlencode

from ttw_core.fetch import Fetcher
from ttw_core.langs import ZH_HANS, ZH_HANT, expand_langs, normalise_lang
from ttw_core.timeutil import parse_dt
from ttw_trace.heuristics import traditional_rule
from ttw_trace.langquery import longer_terms
from ttw_trace.providers.base import (
    Hit,
    SearchOutcome,
    Sink,
    domain_of,
    has_cjk,
    terms_for_lang,
)

NAME = "gdelt"
HOST = "api.gdeltproject.org"
ENDPOINT = f"https://{HOST}/api/v2/doc/doc"
INTERVAL_SECONDS = 5.0
MAX_RECORDS = 250
MIN_KEYWORD_CHARS = 3

# Language code -> GDELT sourcelang value. Both Chinese scripts share "chinese" and
# are told apart afterwards.
SOURCELANG = {
    "en": "english",
    "zh": "chinese",
    "zh-hans": "chinese",
    "zh-hant": "chinese",
    "ru": "russian",
    "fr": "french",
    "de": "german",
    "es": "spanish",
    "ja": "japanese",
    "ko": "korean",
    "ar": "arabic",
    "pt": "portuguese",
    "it": "italian",
}
LANG_CODE = {
    "english": "en",
    "chinese": "zh-Hans",
    "french": "fr",
    "german": "de",
    "spanish": "es",
    "russian": "ru",
    "japanese": "ja",
    "korean": "ko",
    "arabic": "ar",
    "portuguese": "pt",
    "italian": "it",
}

_QUOTED = re.compile(r'"([^"]*)"')


def validate_query(term: str) -> list[str]:
    """Client-side checks mirroring GDELT's documented rejections."""
    problems: list[str] = []
    t = term.strip()
    if not t:
        return ["empty term"]
    if t.count('"') % 2:
        problems.append("unbalanced double quotes")
    for phrase in _QUOTED.findall(t):
        if not phrase.strip():
            problems.append("empty quoted phrase")
    bare = _QUOTED.sub(" ", t)
    for word in bare.split():
        if word.lower() in ("or", "and", "not", "-") or word.startswith("-"):
            continue
        if ":" in word:
            continue
        if has_cjk(word):
            # GDELT's minimum is documented for Latin keywords; Chinese words are often
            # two characters, so they are sent as given and the API's answer is recorded.
            continue
        if len(word) < MIN_KEYWORD_CHARS:
            problems.append(
                f"keyword too short for GDELT (min {MIN_KEYWORD_CHARS} chars): {word!r}"
            )
    return problems


def build_query(term: str, sourcelang: str) -> str:
    return f"{term.strip()} sourcelang:{sourcelang}"


def build_url(query: str, days: int) -> str:
    params = {
        "query": query,
        "mode": "artlist",
        "format": "json",
        "maxrecords": MAX_RECORDS,
        "timespan": f"{int(days)}d",
        "sort": "DateAsc",
    }
    return f"{ENDPOINT}?{urlencode(params)}"


def parse_seendate(value: str | None) -> str | None:
    """'20260918T172900Z' -> '2026-09-18T17:29:00Z'."""
    if not value:
        return None
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z?", value.strip())
    if m:
        y, mo, d, h, mi, s = m.groups()
        return f"{y}-{mo}-{d}T{h}:{mi}:{s}Z"
    dt = parse_dt(value)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def parse_artlist(body: bytes) -> tuple[list[dict], str | None]:
    """Return (articles, error). GDELT reports errors as plain text with status 200."""
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return [], None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [], text.splitlines()[0][:300]
    if not isinstance(data, dict):
        return [], "unexpected response shape"
    arts = data.get("articles") or []
    return [a for a in arts if isinstance(a, dict) and a.get("url")], None


def hit_from_article(article: dict, query: str, requested_langs: list[str]) -> Hit | None:
    """Map one GDELT article record to a Hit. A Chinese hit is zh-Hant when its title is
    written in Traditional characters or its source country is Taiwan, Hong Kong or
    Macau, else zh-Hans; a hit in a script that was not asked for is dropped."""
    lang_name = (article.get("language") or "").lower()
    code = LANG_CODE.get(lang_name, lang_name or None)
    country = article.get("sourcecountry") or None
    title = article.get("title") or None
    rule = None
    wanted = set(expand_langs(requested_langs))
    if lang_name == "chinese":
        rule = traditional_rule(title, country)
        code = ZH_HANT if rule else ZH_HANS
        if code not in wanted:
            return None
    return Hit(
        url=article["url"],
        title=title,
        first_seen_utc=parse_seendate(article.get("seendate")),
        outlet=(article.get("domain") or domain_of(article["url"])).lower(),
        lang=code,
        country=country,
        provider=NAME,
        lang_rule=rule,
        query=query,
    )


class GdeltProvider:
    name = NAME

    def __init__(
        self,
        fetcher: Fetcher,
        sink: Sink | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retry_waits: tuple[float, ...] = (15.0, 30.0, 60.0),
    ) -> None:
        self.fetcher = fetcher
        self.sink = sink
        self._sleep = sleep
        self.retry_waits = retry_waits

    def available(self) -> tuple[bool, str]:
        return True, "no key needed"

    def _get(self, url: str):
        """GET with a patient retry on 429: a shared exit IP often trips GDELT's limit."""
        result = self.fetcher.get(url, check_robots=False, retries=0)
        for wait in self.retry_waits:
            if result.status != 429:
                break
            self._sleep(wait)
            result = self.fetcher.get(url, check_robots=False, retries=0)
        return result

    def search(self, terms: list[str], langs: list[str], days: int, now: datetime) -> SearchOutcome:
        out = SearchOutcome()
        # Both Chinese scripts share one GDELT request; the hits are split afterwards.
        groups: dict[str, list[str]] = {}
        for lang in langs:
            code = (normalise_lang(lang) or "").lower()
            sl = SOURCELANG.get(code) or SOURCELANG.get(str(lang).lower())
            if sl is None:
                out.errors.append(f"gdelt: unsupported language {lang!r}")
                continue
            groups.setdefault(sl, []).append(lang)
        seen: dict[str, Hit] = {}
        for sourcelang, group_langs in groups.items():
            group_terms: list[str] = []
            for lang in group_langs:
                for t in terms_for_lang(terms, lang):
                    if t not in group_terms:
                        group_terms.append(t)
            for term in group_terms:
                problems = validate_query(term)
                if problems:
                    out.errors.append(f"gdelt: skipped {term!r}: " + "; ".join(problems))
                    continue
                for a, query in self._ask(term, sourcelang, days, out):
                    hit = hit_from_article(a, query, group_langs)
                    if hit is None:
                        continue
                    prev = seen.get(hit.url)
                    if prev is None or (
                        hit.first_seen_utc
                        and (not prev.first_seen_utc or hit.first_seen_utc < prev.first_seen_utc)
                    ):
                        seen[hit.url] = hit
        out.hits = sorted(seen.values(), key=lambda h: (h.first_seen_utc or "9", h.url))
        return out

    def _ask(self, term: str, sourcelang: str, days: int, out: SearchOutcome):
        """One query, and after a 'keyword too short' refusal the same query without its
        short keywords. Both requests are stored; the refusal stays in the errors."""
        attempt: str | None = term
        while attempt:
            query = build_query(attempt, sourcelang)
            result = self._get(build_url(query, days))
            out.requests += 1
            if self.sink is not None:
                self.sink(result, f"gdelt search: {query}")
            if result.status != 200:
                reason = result.error or result.reason or f"HTTP {result.status}"
                out.errors.append(f"gdelt: {query!r}: {reason}")
                return
            articles, err = parse_artlist(result.body)
            if not err:
                for a in articles:
                    yield a, query
                return
            out.errors.append(f"gdelt: {query!r}: {err}")
            nxt = longer_terms(attempt) if "too short" in err.lower() else None
            attempt = nxt if nxt and nxt != attempt else None
