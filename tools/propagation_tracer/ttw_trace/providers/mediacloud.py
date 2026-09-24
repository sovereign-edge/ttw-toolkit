"""Media Cloud story search (search.mediacloud.org), active only when MEDIACLOUD_KEY is set.

Uses the story-list endpoint of the Media Cloud web search API with the key in the
Authorization header. Language is expressed in the query (language:en). Tested
against fixtures only; the endpoint shape is the documented one as of 2025.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from urllib.parse import urlencode

from ttw_core.fetch import Fetcher
from ttw_core.timeutil import normalise
from ttw_trace.providers.base import Hit, SearchOutcome, Sink, domain_of, terms_for_lang

NAME = "mediacloud"
ENDPOINT = "https://search.mediacloud.org/api/search/story-list"
ENV_KEY = "MEDIACLOUD_KEY"


def build_url(term: str, lang: str, days: int, now: datetime) -> str:
    start = (now - timedelta(days=days)).strftime("%Y-%m-%d")
    end = now.strftime("%Y-%m-%d")
    params = {"q": f"{term} AND language:{lang}", "start": start, "end": end}
    return f"{ENDPOINT}?{urlencode(params)}"


def parse_story_list(body: bytes) -> tuple[list[dict], str | None]:
    try:
        data = json.loads(body.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return [], "response is not JSON"
    if isinstance(data, dict) and "stories" in data:
        stories = data.get("stories") or []
    elif isinstance(data, list):
        stories = data
    elif isinstance(data, dict) and data.get("detail"):
        return [], str(data["detail"])
    else:
        return [], "unexpected response shape"
    return [s for s in stories if isinstance(s, dict) and s.get("url")], None


def hit_from_story(story: dict, query: str, lang: str) -> Hit:
    return Hit(
        url=story["url"],
        title=story.get("title") or None,
        first_seen_utc=normalise(story.get("indexed_date") or story.get("publish_date")),
        outlet=(story.get("media_name") or domain_of(story["url"]) or "").lower() or None,
        lang=(story.get("language") or lang) or None,
        country=None,
        provider=NAME,
        query=query,
    )


class MediaCloudProvider:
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
            out.errors.append(f"mediacloud: {ENV_KEY} not set")
            return out
        seen: dict[str, Hit] = {}
        codes: list[tuple[str, str]] = []
        for lang in langs:
            code = lang.split("-")[0].lower()
            if code not in [c for c, _ in codes]:
                codes.append((code, lang))
        for code, lang in codes:
            for term in terms_for_lang(terms, lang):
                url = build_url(term, code, days, now)
                result = self.fetcher.get(
                    url, check_robots=False, headers={"Authorization": f"Token {self._key}"}
                )
                out.requests += 1
                if self.sink is not None:
                    self.sink(result, f"mediacloud search: {term} language={code}")
                stories, err = parse_story_list(result.body) if result.body else ([], None)
                if result.status != 200 and not err:
                    err = result.error or result.reason or f"HTTP {result.status}"
                if err:
                    out.errors.append(f"mediacloud: {term!r} ({code}): {err}")
                    continue
                for s in stories:
                    hit = hit_from_story(s, term, code)
                    seen.setdefault(hit.url, hit)
        out.hits = sorted(seen.values(), key=lambda h: (h.first_seen_utc or "9", h.url))
        return out
