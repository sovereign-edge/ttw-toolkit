"""Stable username anonymisation: user_1, user_2 in order of first appearance.

The order is the post author first, then comment authors sorted by (created_utc, id),
so the same stored data yields the same mapping on every run regardless of score
changes. Deleted, removed and AutoModerator authors are left as they are.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ttw_reddit.client import SKIP_AUTHORS

_MENTION_RE = re.compile(r"(?<![\w/])/?u/([A-Za-z0-9_-]{2,30})")


def build_mapping(authors: Iterable[str | None]) -> dict[str, str]:
    """Map each real author to user_N in the order given, skipping the exempt names."""
    mapping: dict[str, str] = {}
    for author in authors:
        if not author or author in SKIP_AUTHORS or author in mapping:
            continue
        mapping[author] = f"user_{len(mapping) + 1}"
    return mapping


def author_label(author: str | None, mapping: dict[str, str] | None) -> str:
    if not author:
        return "[deleted]"
    if mapping is None:
        return author
    return mapping.get(author, author)


def scrub_mentions(text: str, mapping: dict[str, str] | None) -> str:
    """Replace u/<name> mentions of mapped users inside free text."""
    if not mapping or not text:
        return text

    def repl(m: re.Match) -> str:
        name = m.group(1)
        return m.group(0).replace(name, mapping[name]) if name in mapping else m.group(0)

    return _MENTION_RE.sub(repl, text)
