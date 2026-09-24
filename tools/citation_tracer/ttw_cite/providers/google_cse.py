"""Google Custom Search JSON API, active only when GOOGLE_CSE_KEY and GOOGLE_CSE_CX are
set. Google takes the key as a query parameter, so the stored request URL is redacted
before it reaches the capture table. Result pages of Google web search are never
scraped; only this API is used."""

from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from datetime import datetime
from urllib.parse import urlencode

from ttw_cite.providers.base import Candidate, OriginInfo, Outcome, SearchRecord, Sink
from ttw_cite.queries import web_queries
from ttw_cite.urls import domain_of
from ttw_core.fetch import Fetcher, FetchResult
from ttw_core.timeutil import normalise as norm_time

NAME = "google_cse"
ENDPOINT = "https://www.googleapis.com/customsearch/v1"
ENV_KEY = "GOOGLE_CSE_KEY"
ENV_CX = "GOOGLE_CSE_CX"
NUM = 10
_KEY_RE = re.compile(r"([?&]key=)[^&]*")


def build_url(query: str, key: str, cx: str, days: int, lang: str | None = None) -> str:
    params = {"key": key, "cx": cx, "q": query, "num": NUM, "dateRestrict": f"d{int(days)}"}
    if lang:
        params["lr"] = "lang_" + lang.split("-")[0].lower()
    return f"{ENDPOINT}?{urlencode(params)}"


def redact(result: FetchResult) -> FetchResult:
    return replace(
        result,
        requested_url=_KEY_RE.sub(r"\1REDACTED", result.requested_url),
        final_url=_KEY_RE.sub(r"\1REDACTED", result.final_url),
        history=[(s, _KEY_RE.sub(r"\1REDACTED", u)) for s, u in result.history],
    )


def parse_items(body: bytes) -> tuple[list[dict], str | None]:
    try:
        data = json.loads(body.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return [], "response is not JSON"
    if not isinstance(data, dict):
        return [], "unexpected response shape"
    if "error" in data:
        e = data["error"] if isinstance(data["error"], dict) else {}
        return [], f"{e.get('code', 'error')}: {e.get('message', data['error'])}"
    return [i for i in data.get("items") or [] if isinstance(i, dict) and i.get("link")], None


def candidate_from(item: dict, query: str) -> Candidate:
    tags = ((item.get("pagemap") or {}).get("metatags") or [{}])[0]
    when = (
        tags.get("article:published_time")
        or tags.get("og:updated_time")
        or tags.get("datepublished")
        or tags.get("date")
    )
    return Candidate(
        url=item["link"],
        provider=NAME,
        title=item.get("title") or None,
        outlet=(item.get("displayLink") or domain_of(item["link"]) or "").lower() or None,
        lang=None,
        country=None,
        first_seen_utc=norm_time(when),
        query=query,
    )


class GoogleCseProvider:
    name = NAME

    def __init__(
        self,
        fetcher: Fetcher,
        sink: Sink | None = None,
        key: str | None = None,
        cx: str | None = None,
    ) -> None:
        self.fetcher = fetcher
        self.sink = sink
        self._key = key if key is not None else os.environ.get(ENV_KEY)
        self._cx = cx if cx is not None else os.environ.get(ENV_CX)

    def available(self) -> tuple[bool, str]:
        missing = [n for n, v in ((ENV_KEY, self._key), (ENV_CX, self._cx)) if not v]
        if missing:
            return False, ", ".join(missing) + " not set"
        return True, f"{ENV_KEY} and {ENV_CX} present"

    def discover(
        self, origins: list[OriginInfo], days: int, langs: list[str], now: datetime
    ) -> Outcome:
        out = Outcome()
        ok, why = self.available()
        if not ok:
            out.errors.append(f"google_cse: {why}")
            return out
        lang = langs[0] if langs else None
        for o in origins:
            for q in web_queries(o.url, o.headline, o.outlet):
                url = build_url(q, self._key or "", self._cx or "", days, lang)
                result = redact(self.fetcher.get(url, check_robots=False))
                cid = (
                    self.sink(result, f"google_cse search: {q}") if self.sink is not None else None
                )
                items, err = parse_items(result.body) if result.body else ([], None)
                if result.status != 200 and not err:
                    err = result.error or result.reason or f"HTTP {result.status}"
                out.searches.append(
                    SearchRecord(NAME, q, capture_id=cid, hits=len(items), error=err)
                )
                if err:
                    out.errors.append(f"google_cse: {q!r}: {err}")
                    continue
                out.candidates += [candidate_from(i, q) for i in items]
        return out
