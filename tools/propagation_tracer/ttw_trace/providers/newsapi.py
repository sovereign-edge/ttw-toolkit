"""NewsAPI /v2/everything, active only when NEWSAPI_KEY is set.

The key travels in the X-Api-Key header, never in the URL, so the stored request URL
of the capture does not contain it. NewsAPI reports no source country.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from urllib.parse import urlencode

from ttw_core.fetch import Fetcher
from ttw_core.timeutil import normalise
from ttw_trace.providers.base import Hit, SearchOutcome, Sink, domain_of, terms_for_lang

NAME = "newsapi"
ENDPOINT = "https://newsapi.org/v2/everything"
ENV_KEY = "NEWSAPI_KEY"
PAGE_SIZE = 100

# NewsAPI language codes are two letters; zh-TW collapses to zh.
LANGS = {"ar", "de", "en", "es", "fr", "he", "it", "nl", "no", "pt", "ru", "sv", "ud", "zh"}


def build_url(term: str, lang: str, days: int, now: datetime) -> str:
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    params = {
        "q": term,
        "language": lang,
        "from": since,
        "sortBy": "publishedAt",
        "pageSize": PAGE_SIZE,
    }
    return f"{ENDPOINT}?{urlencode(params)}"


def parse_everything(body: bytes) -> tuple[list[dict], str | None]:
    try:
        data = json.loads(body.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return [], "response is not JSON"
    if not isinstance(data, dict):
        return [], "unexpected response shape"
    if data.get("status") != "ok":
        return [], f"{data.get('code', 'error')}: {data.get('message', 'no message')}"
    return [a for a in data.get("articles") or [] if isinstance(a, dict) and a.get("url")], None


def hit_from_article(article: dict, query: str, lang: str) -> Hit:
    src = article.get("source") or {}
    return Hit(
        url=article["url"],
        title=article.get("title") or None,
        first_seen_utc=normalise(article.get("publishedAt")),
        outlet=domain_of(article["url"]) or (src.get("name") or "").lower() or None,
        lang=lang,
        country=None,
        provider=NAME,
        query=query,
    )


class NewsApiProvider:
    name = NAME

    def __init__(self, fetcher: Fetcher, sink: Sink | None = None, key: str | None = None) -> None:
        self.fetcher = fetcher
        self.sink = sink
        self._key = key if key is not None else os.environ.get(ENV_KEY)

    def available(self) -> tuple[bool, str]:
        if self._key:
            return True, f"{ENV_KEY} present"
        return False, f"{ENV_KEY} not set"

    def search(self, terms: list[str], langs: list[str], days: int, now: datetime) -> SearchOutcome:
        out = SearchOutcome()
        if not self._key:
            out.errors.append(f"newsapi: {ENV_KEY} not set")
            return out
        seen: dict[str, Hit] = {}
        api_langs: list[tuple[str, str]] = []
        for lang in langs:
            code = lang.split("-")[0].lower()
            if code not in LANGS:
                out.errors.append(f"newsapi: unsupported language {lang!r}")
                continue
            if code not in [c for c, _ in api_langs]:
                api_langs.append((code, lang))
        for code, lang in api_langs:
            for term in terms_for_lang(terms, lang):
                url = build_url(term, code, days, now)
                result = self.fetcher.get(url, check_robots=False, headers={"X-Api-Key": self._key})
                out.requests += 1
                if self.sink is not None:
                    self.sink(result, f"newsapi search: {term} language={code}")
                articles, err = parse_everything(result.body) if result.body else ([], None)
                if result.status != 200 and not err:
                    err = result.error or result.reason or f"HTTP {result.status}"
                if err:
                    out.errors.append(f"newsapi: {term!r} ({code}): {err}")
                    continue
                for a in articles:
                    hit = hit_from_article(a, term, code)
                    seen.setdefault(hit.url, hit)
        out.hits = sorted(seen.values(), key=lambda h: (h.first_seen_utc or "9", h.url))
        return out
