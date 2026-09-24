"""GDELT DOC 2.0 through the propagation tracer's client (rate limit, 429 backoff, error
bodies). Two queries per origin: the headline as quoted phrases and the outlet name plus
the most frequent origin entities. GDELT's domain: operator is deliberately not used; it
finds pages on the origin's own site, not pages citing it."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime

from ttw_trace.providers.gdelt import GdeltProvider as _TraceGdelt

from ttw_cite.providers.base import Candidate, OriginInfo, Outcome, SearchRecord, Sink
from ttw_cite.queries import entity_query, headline_query
from ttw_core.fetch import Fetcher, FetchResult

NAME = "gdelt"


def queries_for(origin: OriginInfo) -> list[str]:
    out: list[str] = []
    q = headline_query(origin.headline or "")
    if q:
        out.append(q)
    q = entity_query(origin.outlet, origin.entities)
    if q and q not in out:
        out.append(q)
    return out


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
        self._retry_waits = retry_waits

    def available(self) -> tuple[bool, str]:
        return True, "no key needed"

    def discover(
        self, origins: list[OriginInfo], days: int, langs: list[str], now: datetime
    ) -> Outcome:
        out = Outcome()
        terms: list[str] = []
        for o in origins:
            for q in queries_for(o):
                if q not in terms:
                    terms.append(q)
        if not terms:
            out.errors.append("gdelt: no query could be built (origin has no headline or entities)")
            return out
        stored: list[tuple[str, int | None, int | None]] = []

        def recording_sink(result: FetchResult, note: str) -> int | None:
            cid = self.sink(result, note) if self.sink is not None else None
            stored.append((note, cid, result.status))
            return cid

        inner = _TraceGdelt(
            self.fetcher, sink=recording_sink, sleep=self._sleep, retry_waits=self._retry_waits
        )
        res = inner.search(terms, langs, days, now)
        out.errors.extend(res.errors)
        per_query = Counter(h.query for h in res.hits)
        for note, cid, status in stored:
            query = note.split(": ", 1)[1] if ": " in note else note
            err = next((e for e in res.errors if repr(query) in e), None)
            if err is None and status != 200:
                err = f"HTTP {status}"
            out.searches.append(
                SearchRecord(NAME, query, capture_id=cid, hits=per_query.get(query, 0), error=err)
            )
        for h in res.hits:
            out.candidates.append(
                Candidate(
                    url=h.url,
                    provider=NAME,
                    title=h.title,
                    outlet=h.outlet,
                    lang=h.lang,
                    country=h.country,
                    first_seen_utc=h.first_seen_utc,
                    query=h.query,
                )
            )
        return out
