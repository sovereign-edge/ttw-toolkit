"""Near-duplicate detection with MinHash, implemented with hashlib only.

Shingles are word 5-grams for Latin text and character 5-grams for CJK text. The
signature is the minimum of 128 hash functions (blake2b with 128 different salts) over
the shingle set; the share of equal positions in two signatures estimates the Jaccard
similarity of the two shingle sets. Everything is deterministic.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

NUM_HASHES = 128
SHINGLE_SIZE = 5
DIGEST_SIZE = 8
DEFAULT_THRESHOLD = 0.6

_CJK_RE = re.compile(r"[㐀-䶿一-鿿]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_WORD_RE = re.compile(r"\w+")
_WS_RE = re.compile(r"\s+")

_BASES = [
    hashlib.blake2b(digest_size=DIGEST_SIZE, salt=i.to_bytes(16, "big")) for i in range(NUM_HASHES)
]
_MAX = (1 << (8 * DIGEST_SIZE)) - 1


def is_cjk(text: str) -> bool:
    """True when the text has more CJK characters than Latin letters."""
    return len(_CJK_RE.findall(text)) > len(_LATIN_RE.findall(text))


def shingles(text: str, n: int = SHINGLE_SIZE) -> set[str]:
    """Word n-grams (lowercased) for Latin text, character n-grams for CJK text.

    A text shorter than one shingle yields its tokens (or the whole text) as one
    shingle each, so that short texts still get a signature.
    """
    if is_cjk(text):
        units = list(_WS_RE.sub("", text))
        joiner = ""
    else:
        units = _WORD_RE.findall(text.lower())
        joiner = " "
    if not units:
        return set()
    if len(units) < n:
        return {joiner.join(units)}
    return {joiner.join(units[i : i + n]) for i in range(len(units) - n + 1)}


def minhash(text: str, num_hashes: int = NUM_HASHES) -> list[int] | None:
    """MinHash signature of the text's shingles, or None when the text has none."""
    shs = shingles(text)
    if not shs:
        return None
    bases = _BASES[:num_hashes]
    mins = [_MAX] * len(bases)
    for s in shs:
        data = s.encode("utf-8")
        for i, base in enumerate(bases):
            h = base.copy()
            h.update(data)
            v = int.from_bytes(h.digest(), "big")
            if v < mins[i]:
                mins[i] = v
    return mins


def similarity(a: list[int] | None, b: list[int] | None) -> float:
    """Estimated Jaccard similarity: share of equal signature positions."""
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(1 for x, y in zip(a, b, strict=True) if x == y) / len(a)


def to_hex(sig: list[int] | None) -> str | None:
    if sig is None:
        return None
    return "".join(v.to_bytes(DIGEST_SIZE, "big").hex() for v in sig)


def from_hex(text: str | None) -> list[int] | None:
    if not text:
        return None
    width = 2 * DIGEST_SIZE
    return [int(text[i : i + width], 16) for i in range(0, len(text), width)]


@dataclass
class DuplicateGroup:
    """One group of near-identical pickups. Members are pickup ids; the representative
    is the earliest by first_seen_utc (ties by id) and is included in members."""

    representative: int
    members: list[int] = field(default_factory=list)
    similarity: dict[int, float] = field(default_factory=dict)  # member -> sim to rep


def group_duplicates(
    items: list[tuple[int, str | None, list[int] | None]],
    threshold: float = DEFAULT_THRESHOLD,
) -> list[DuplicateGroup]:
    """Group (id, first_seen_utc, signature) items whose pairwise estimated Jaccard is
    at least the threshold (transitively). Singletons are not returned. Groups come
    back ordered by their representative's first-seen time, then id."""
    ids = [i for i, _, sig in items if sig]
    sigs = {i: sig for i, _, sig in items if sig}
    seen = {i: fs for i, fs, sig in items if sig}
    parent = {i: i for i in ids}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a_idx, a in enumerate(ids):
        for b in ids[a_idx + 1 :]:
            if similarity(sigs[a], sigs[b]) >= threshold:
                parent[find(a)] = find(b)
    clusters: dict[int, list[int]] = {}
    for i in ids:
        clusters.setdefault(find(i), []).append(i)

    def order(i: int) -> tuple[int, str, int]:
        fs = seen.get(i)
        return (0 if fs else 1, fs or "", i)

    groups: list[DuplicateGroup] = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        members = sorted(members, key=order)
        rep = members[0]
        groups.append(
            DuplicateGroup(
                representative=rep,
                members=members,
                similarity={m: similarity(sigs[rep], sigs[m]) for m in members},
            )
        )
    groups.sort(key=lambda g: order(g.representative))
    return groups
