"""Brave Search API (web results), active only when BRAVE_SEARCH_KEY is set. The key
travels in the X-Subscription-Token header, never in the URL."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from urllib.parse import urlencode

from ttw_cite.providers.base import Candidate, OriginInfo, Outcome, SearchRecord, Sink
from ttw_cite.queries import web_queries
from ttw_cite.urls import domain_of
from ttw_core.fetch import Fetcher
from ttw_core.timeutil import normalise as norm_time

NAME = "brave"
ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
ENV_KEY = "BRAVE_SEARCH_KEY"
COUNT = 20


def build_url(query: str, days: int, now: datetime, lang: str | None = None) -> str:
    since = now - timedelta(days=days)
    params = {
        "q": query,
        "count": COUNT,
        "freshness": f"{since:%Y-%m-%d}to{now:%Y-%m-%d}",
        "text_decorations": "false",
    }
    if lang:
        params["search_lang"] = lang.split("-")[0].lower()
    return f"{ENDPOINT}?{urlencode(params)}"


def parse_results(body: bytes) -> tuple[list[dict], str | None]:
    try:
        data = json.loads(body.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return [], "response is not JSON"
    if not isinstance(data, dict):
        return [], "unexpected response shape"
    if "error" in data and isinstance(data["error"], dict):
        e = data["error"]
        return (
            [],
            f"{e.get('code', e.get('status', 'error'))}: {e.get('detail', e.get('message', ''))}",
        )
    web = data.get("web") or {}
    results = web.get("results") or []
    return [r for r in results if isinstance(r, dict) and r.get("url")], None


def candidate_from(result: dict, query: str) -> Candidate:
    meta = result.get("meta_url") or {}
    return Candidate(
        url=result["url"],
        provider=NAME,
        title=result.get("title") or None,
        outlet=(meta.get("hostname") or domain_of(result["url"]) or "").lower() or None,
        lang=result.get("language") or None,
        country=None,
        first_seen_utc=norm_time(result.get("page_age") or result.get("age_iso")),
        query=query,
    )


class BraveProvider:
    name = NAME

    def __init__(self, fetcher: Fetcher, sink: Sink | None = None, key: str | None = None) -> None:
        self.fetcher = fetcher
        self.sink = sink
        self._key = key if key is not None else os.environ.get(ENV_KEY)

    def available(self) -> tuple[bool, str]:
        return (True, f"{ENV_KEY} present") if self._key else (False, f"{ENV_KEY} not set")

    def discover(
        self, origins: list[OriginInfo], days: int, langs: list[str], now: datetime
    ) -> Outcome:
        out = Outcome()
        if not self._key:
            out.errors.append(f"brave: {ENV_KEY} not set")
            return out
        lang = langs[0] if langs else None
        for o in origins:
            for q in web_queries(o.url, o.headline, o.outlet):
                url = build_url(q, days, now, lang)
                result = self.fetcher.get(
                    url,
                    check_robots=False,
                    headers={"X-Subscription-Token": self._key, "Accept": "application/json"},
                )
                cid = self.sink(result, f"brave search: {q}") if self.sink is not None else None
                results, err = parse_results(result.body) if result.body else ([], None)
                if result.status != 200 and not err:
                    err = result.error or result.reason or f"HTTP {result.status}"
                rec = SearchRecord(NAME, q, capture_id=cid, hits=len(results), error=err)
                out.searches.append(rec)
                if err:
                    out.errors.append(f"brave: {q!r}: {err}")
                    continue
                out.candidates += [candidate_from(r, q) for r in results]
        return out
