"""Mutation ledger: compare a pickup's sentences with the origin's claims.

Everything here is a candidate list for human verification. The rules are simple on
purpose so that a reader can see why a row exists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ttw_trace.claims import (
    Claim,
    Entity,
    Sentence,
    base_lang,
    normalise_text_for_quotes,
)

KIND_ADDITION = "addition"
KIND_OMISSION = "omission"
KIND_ATTRIBUTION = "attribution_change"
KIND_QUOTE = "quote_not_in_origin"
KIND_MANUAL = "manual_comparison_required"
KIND_NOT_RELEVANT = "not_relevant"
KIND_DUPLICATE = "duplicate_of"

# Labels that count as "something the pickup introduced" when unmatched in the origin.
ADDITION_LABELS = {
    "ORG",
    "GPE",
    "LOC",
    "NORP",
    "PERSON",
    "FAC",
    "PRODUCT",
    "EVENT",
    "CARDINAL",
    "QUANTITY",
    "MONEY",
}

ATTRIBUTION_PATTERNS = [
    "according to",
    "confirmed",
    "sources",
    "source",
    "reported",
    "报道",
    "報道",
    "报导",
    "報導",
    "据",
    "據",
    "消息人士",
    "证实",
    "證實",
    "表示",
]
_ATTR_RE = re.compile("|".join(re.escape(p) for p in ATTRIBUTION_PATTERNS), re.IGNORECASE)
ATTRIBUTION_LABELS = {"ORG", "PERSON"}
ATTRIBUTION_WINDOW = 80
GENERIC_NORM = "sources"
_GENERIC_RE = re.compile(
    r"sources?\b|officials?\b|people familiar|person familiar|知情人士|消息人士|官员|官員",
    re.IGNORECASE,
)

MIN_QUOTE_CHARS_LATIN = 10
MIN_QUOTE_CHARS_CJK = 4
_CJK = re.compile(r"[㐀-䶿一-鿿]")


@dataclass
class LedgerEntry:
    kind: str
    origin_claim_id: int | None = None
    pickup_sentence: str | None = None
    detail: str | None = None
    entity_norm: str | None = None


def _edge_distance(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    if a_end <= b_start:
        return b_start - a_end
    if b_end <= a_start:
        return a_start - b_end
    return 0


def attribution_entities(sentence: Sentence) -> list[tuple[str, Entity]]:
    """For each attribution pattern in the sentence, who the sentence attributes to.

    Candidates are ORG and PERSON entities and generic attributions ("four sources",
    "one official", 知情人士), all within ATTRIBUTION_WINDOW characters of the pattern.
    The closest wins; a generic one is recorded as the entity "sources". A pattern with
    no candidate in range is ignored.
    """
    named = [e for e in sentence.entities if e.label in ATTRIBUTION_LABELS and e.start >= 0]
    generic = [
        Entity(label="GENERIC", text=g.group(0), norm=GENERIC_NORM, start=g.start())
        for g in _GENERIC_RE.finditer(sentence.text)
    ]
    out: list[tuple[str, Entity]] = []
    for m in _ATTR_RE.finditer(sentence.text):
        best: Entity | None = None
        best_d = ATTRIBUTION_WINDOW + 1
        for e in generic + named:
            d = _edge_distance(m.start(), m.end(), e.start, e.start + len(e.text))
            if d < best_d:
                best, best_d = e, d
        if best is not None:
            out.append((m.group(0), best))
    return out


def origin_attribution_set(origin_sentences: list[Sentence]) -> set[str]:
    return {e.norm for s in origin_sentences for _, e in attribution_entities(s)}


def _min_quote_len(q: str) -> int:
    return MIN_QUOTE_CHARS_CJK if _CJK.search(q) else MIN_QUOTE_CHARS_LATIN


def compare(
    origin_claims: list[Claim],
    origin_sentences: list[Sentence],
    origin_text: str,
    pickup_sentences: list[Sentence],
    min_shared_entities: int = 2,
) -> list[LedgerEntry]:
    """Build ledger entries for one pickup (same language as the origin)."""
    entries: list[LedgerEntry] = []
    origin_norms = {e.norm for s in origin_sentences for e in s.entities}
    origin_lower = origin_text.lower()
    origin_quote_text = normalise_text_for_quotes(origin_text)
    origin_attr = origin_attribution_set(origin_sentences)

    # Additions: entities the origin never mentions, by normalised form or as plain text.
    seen_additions: set[tuple[str, str]] = set()
    for s in pickup_sentences:
        for e in s.entities:
            if e.label not in ADDITION_LABELS:
                continue
            if e.norm in origin_norms or not e.norm:
                continue
            if e.norm in origin_lower or e.text.lower() in origin_lower:
                continue
            key = (s.text, e.norm)
            if key in seen_additions:
                continue
            seen_additions.add(key)
            entries.append(
                LedgerEntry(
                    kind=KIND_ADDITION,
                    pickup_sentence=s.text,
                    detail=f"{e.label}: {e.text}",
                    entity_norm=e.norm,
                )
            )

    # Omissions: origin claims with no pickup sentence sharing enough entities.
    for c in origin_claims:
        needed = min(min_shared_entities, len(c.norms))
        if needed == 0:
            continue
        matched = any(len(c.norms & s.norms) >= needed for s in pickup_sentences)
        if not matched:
            entries.append(
                LedgerEntry(
                    kind=KIND_OMISSION,
                    origin_claim_id=c.claim_id,
                    detail=f"no pickup sentence shares {needed} of: " + ", ".join(sorted(c.norms)),
                )
            )

    # Attribution changes: a pattern whose nearest ORG/PERSON is not an origin attribution.
    seen_attr: set[tuple[str, str]] = set()
    for s in pickup_sentences:
        for pattern, ent in attribution_entities(s):
            if ent.norm in origin_attr:
                continue
            key = (s.text, ent.norm)
            if key in seen_attr:
                continue
            seen_attr.add(key)
            origin_list = ", ".join(sorted(origin_attr)) or "(none detected)"
            entries.append(
                LedgerEntry(
                    kind=KIND_ATTRIBUTION,
                    pickup_sentence=s.text,
                    detail=f"'{pattern}' attributed to {ent.text}; "
                    f"origin attributions: {origin_list}",
                    entity_norm=ent.norm,
                )
            )

    # Quote check: quoted spans that do not appear verbatim in the origin.
    seen_quotes: set[str] = set()
    for s in pickup_sentences:
        for e in s.entities:
            if e.label != "QUOTE" or len(e.norm) < _min_quote_len(e.norm):
                continue
            if e.norm in seen_quotes:
                continue
            seen_quotes.add(e.norm)
            if e.norm not in origin_quote_text:
                entries.append(
                    LedgerEntry(
                        kind=KIND_QUOTE,
                        pickup_sentence=s.text,
                        detail=f"quote not in origin: “{e.text}”",
                        entity_norm=e.norm,
                    )
                )
    return entries


def needs_manual_comparison(origin_lang: str | None, pickup_lang: str | None) -> bool:
    return base_lang(origin_lang) != base_lang(pickup_lang)
