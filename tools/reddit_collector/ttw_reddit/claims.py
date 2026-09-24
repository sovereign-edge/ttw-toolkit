"""Heuristics that pick out comments worth checking. None of this is verification."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")
NUMBER_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?%?")

# Phrases people use when claiming direct knowledge. Case-insensitive, whole words.
# "source:" catches the Reddit habit of appending a source line, including "source: me".
FIRST_HAND_PHRASES = (
    "I was",
    "I work",
    "source:",
    "I can confirm",
    "I served",
    "I worked",
    "I've worked",
    "I am a",
    "I'm a",
    "first-hand",
    "firsthand",
)

_FIRST_HAND_RE = re.compile(
    "|".join(
        (r"(?<![\w])" + re.escape(p) + (r"(?![\w])" if not p.endswith(":") else ""))
        for p in FIRST_HAND_PHRASES
    ),
    re.IGNORECASE,
)


@dataclass
class Signals:
    urls: list[str] = field(default_factory=list)
    numbers: list[str] = field(default_factory=list)
    first_hand: list[str] = field(default_factory=list)

    @property
    def is_claim(self) -> bool:
        return bool(self.urls or self.numbers)


def analyse(body: str) -> Signals:
    text = body or ""
    urls = [u.rstrip(".,;:") for u in URL_RE.findall(text)]
    without_urls = URL_RE.sub(" ", text)
    numbers = [n for n in NUMBER_RE.findall(without_urls) if n.strip(",.")]
    first_hand = sorted({m.group(0) for m in _FIRST_HAND_RE.finditer(text)}, key=str.lower)
    return Signals(urls=urls, numbers=numbers, first_hand=first_hand)
