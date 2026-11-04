"""Provider protocol and the Hit record every provider returns.

A provider turns (terms, langs, days) into a list of Hit. It fetches through a
ttw_core Fetcher and hands every raw API response to a sink callable so the caller
can store it as a capture; providers never write to the database themselves.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from urllib.parse import urlsplit

from ttw_core.fetch import FetchResult

# The sink receives the raw response and a short note, and returns the capture id.
Sink = Callable[[FetchResult, str], int | None]

_CJK = re.compile(r"[㐀-䶿一-鿿]")


@dataclass
class Hit:
    url: str
    title: str | None
    first_seen_utc: str | None
    outlet: str | None
    lang: str | None  # ISO code as the provider reports it: en, zh, zh-TW
    country: str | None
    provider: str
    lang_rule: str | None = None  # which post-filter rule assigned the language, if any
    query: str | None = None


@dataclass
class SearchOutcome:
    hits: list[Hit] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    requests: int = 0


class Provider(Protocol):
    name: str
    sink: Sink | None

    def available(self) -> tuple[bool, str]: ...

    def search(
        self, terms: list[str], langs: list[str], days: int, now: datetime
    ) -> SearchOutcome: ...


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


def domain_of(url: str) -> str:
    host = urlsplit(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def terms_for_lang(terms: list[str], lang: str) -> list[str]:
    """A term written in Chinese characters is only sent for Chinese, a Cyrillic term
    only for Russian. Latin-script terms go to every language: an English phrase can
    appear verbatim in a Chinese or Russian article, and GDELT also indexes machine
    translations of them."""
    from ttw_trace.langquery import term_lang_fits

    return [t for t in terms if term_lang_fits(t, lang)]
