"""Provider protocol for candidate discovery.

A provider turns the case's origins into candidate pages. Network providers fetch
through a ttw_core Fetcher and hand every raw API response to a sink so the caller
stores it as a capture; every request is reported as a SearchRecord so the search log
is complete even when a request failed. Providers never write to the database.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from ttw_core.fetch import FetchResult

Sink = Callable[[FetchResult, str], int | None]


@dataclass
class OriginInfo:
    """What a provider knows about one origin."""

    id: int
    url: str
    url_norm: str
    outlet: str | None
    aliases: list[str]
    headline: str | None
    entities: list[str] = field(default_factory=list)  # surface forms, most frequent first
    text: str = ""


@dataclass
class Candidate:
    url: str
    provider: str
    title: str | None = None
    outlet: str | None = None
    lang: str | None = None
    country: str | None = None
    first_seen_utc: str | None = None
    query: str | None = None  # the provider query or the local item that pointed here


@dataclass
class SearchRecord:
    provider: str
    query: str
    capture_id: int | None = None
    hits: int = 0
    error: str | None = None


@dataclass
class Outcome:
    candidates: list[Candidate] = field(default_factory=list)
    searches: list[SearchRecord] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class Provider(Protocol):
    name: str
    sink: Sink | None

    def available(self) -> tuple[bool, str]: ...

    def discover(
        self, origins: list[OriginInfo], days: int, langs: list[str], now: datetime
    ) -> Outcome: ...


def dedupe(candidates: list[Candidate]) -> list[Candidate]:
    """One Candidate per normalised URL, keeping the earliest first-seen time."""
    from ttw_cite.urls import normalise

    seen: dict[str, Candidate] = {}
    for c in candidates:
        key = normalise(c.url)
        if not key:
            continue
        prev = seen.get(key)
        if prev is None:
            seen[key] = c
        elif c.first_seen_utc and (
            not prev.first_seen_utc or c.first_seen_utc < prev.first_seen_utc
        ):
            c.query = prev.query if prev.query and not c.query else c.query
            seen[key] = c
    return list(seen.values())
