"""Relevance gate: does a pickup carry the origin story, or only its keywords?

GDELT keyword search returns pages that merely contain the words. Before a pickup is
compared with the origin, the gate counts the origin's entities present in the pickup
text and checks for an anchor: the origin's own words (a quoted span, or verbatim
5-word runs) or the origin outlet's name. Counts alone do not separate a live ticker
that mentions the United States, China and artificial intelligence from a real pickup;
the anchor does. Everything is deterministic and the detail says what matched.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ttw_trace.claims import Claim, Sentence, normalise_text_for_quotes
from ttw_trace.similarity import shingles

NAMED_LABELS = {"ORG", "GPE", "LOC", "NORP", "PERSON", "FAC", "PRODUCT", "EVENT"}
MIN_NORM_CHARS = 3
TOP_N = 10
MIN_QUOTE_WORDS_LATIN = 2
MIN_QUOTE_CHARS_LATIN = 10
MIN_QUOTE_CHARS_CJK = 4
MIN_VERBATIM_RUNS = 3
DEFAULT_MIN_RELEVANCE = 3

_CJK = re.compile(r"[㐀-䶿一-鿿]")
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go"}
_GENERIC_LABELS = {"www", "news", "m", "amp", "en", "www2", "edition", "live", "blog"}


def _distinctive_quote(norm: str) -> bool:
    if _CJK.search(norm):
        return len(norm) >= MIN_QUOTE_CHARS_CJK
    return len(norm) >= MIN_QUOTE_CHARS_LATIN and len(norm.split()) >= MIN_QUOTE_WORDS_LATIN


def outlet_label(url: str) -> str | None:
    """'https://www.cnn.com/...' -> 'cnn'; 'https://news.bbc.co.uk/...' -> 'bbc'."""
    host = urlsplit(url).netloc.lower().split(":")[0]
    labels = [x for x in host.split(".") if x]
    if len(labels) < 2:
        return None
    labels = labels[:-1]
    if labels and labels[-1] in _SECOND_LEVEL and len(labels) > 1:
        labels = labels[:-1]
    while labels and labels[-1] in _GENERIC_LABELS:
        labels = labels[:-1]
    if not labels:
        return None
    label = labels[-1]
    return label if len(label) >= MIN_NORM_CHARS else None


def _contains(norm: str, text_lower: str) -> bool:
    if _CJK.search(norm):
        return norm in text_lower
    return re.search(r"(?<!\w)" + re.escape(norm) + r"(?!\w)", text_lower) is not None


@dataclass
class OriginProfile:
    """What the relevance gate looks for: the origin's named entities (with the number
    of claims each appears in), its distinctive quoted spans, its outlet label and its
    word 5-shingles."""

    entities: dict[str, str] = field(default_factory=dict)  # norm -> label
    frequency: Counter = field(default_factory=Counter)  # norm -> claims mentioning it
    quotes: dict[str, str] = field(default_factory=dict)  # norm -> surface text
    outlet: str | None = None
    shingles: set[str] = field(default_factory=set)

    @property
    def top(self) -> list[str]:
        order = {n: i for i, n in enumerate(self.entities)}
        return [
            n for n, _ in sorted(self.frequency.items(), key=lambda kv: (-kv[1], order[kv[0]]))
        ][:TOP_N]

    @classmethod
    def build(cls, claims: list[Claim], origin_text: str, origin_url: str) -> OriginProfile:
        prof = cls(outlet=outlet_label(origin_url), shingles=shingles(origin_text))
        for c in claims:
            in_claim: set[str] = set()
            for e in c.entities:
                if e.label in NAMED_LABELS and len(e.norm) >= MIN_NORM_CHARS:
                    prof.entities.setdefault(e.norm, e.label)
                    in_claim.add(e.norm)
                elif e.label == "QUOTE" and _distinctive_quote(e.norm):
                    prof.quotes.setdefault(e.norm, e.text)
            prof.frequency.update(in_claim)
        return prof


@dataclass
class Relevance:
    shared: int
    score: float
    entities: list[str]
    quotes: list[str]
    outlet_named: bool
    verbatim_runs: int
    anchored: bool
    relevant: bool
    detail: str


def assess(
    profile: OriginProfile,
    text: str,
    sentences: list[Sentence],
    min_relevance: int = DEFAULT_MIN_RELEVANCE,
    require_anchor: bool = True,
) -> Relevance:
    """Score one pickup against the origin profile and decide whether it is relevant:
    at least min_relevance shared origin entities (named entities, distinctive quotes,
    the origin outlet) and, when require_anchor is set, at least one anchor (a quote,
    the outlet name, or MIN_VERBATIM_RUNS verbatim 5-word runs)."""
    low = text.lower()
    norms = {e.norm for s in sentences for e in s.entities}
    present = sorted(n for n in profile.entities if n in norms or _contains(n, low))
    quote_text = normalise_text_for_quotes(text)
    quotes = sorted(q for q in profile.quotes if q in quote_text)
    outlet_named = bool(profile.outlet) and (
        profile.outlet in norms or _contains(profile.outlet, low)
    )
    runs = len(profile.shingles & shingles(text)) if profile.shingles else 0
    top = profile.top
    score = (sum(1 for n in top if n in present) / len(top)) if top else 0.0
    shared = len(present) + len(quotes) + (1 if outlet_named else 0)
    anchored = bool(quotes) or outlet_named or runs >= MIN_VERBATIM_RUNS
    relevant = shared >= min_relevance and (anchored or not require_anchor)

    parts = [f"shared {shared} origin entities"]
    bits = []
    if outlet_named:
        bits.append(f"origin outlet {profile.outlet} named")
    if quotes:
        bits.append(
            "quotes: " + ", ".join(f"“{profile.quotes[q].rstrip(',.;:!?')}”" for q in quotes)
        )
    bits.append("named: " + (", ".join(present) if present else "none"))
    parts.append("; ".join(bits))
    parts.append(f"top-{len(top)} share {score:.2f}")
    if profile.shingles:
        parts.append(f"verbatim 5-word runs {runs} of {len(profile.shingles)}")
    if not relevant:
        why = []
        if shared < min_relevance:
            why.append(f"fewer than {min_relevance} shared entities")
        if require_anchor and not anchored:
            why.append(
                "no anchor (no origin quote"
                + (f", origin outlet {profile.outlet} not named" if profile.outlet else "")
                + f", fewer than {MIN_VERBATIM_RUNS} verbatim runs)"
            )
        parts.insert(0, "not relevant: " + " and ".join(why))
    return Relevance(
        shared=shared,
        score=round(score, 3),
        entities=present,
        quotes=quotes,
        outlet_named=outlet_named,
        verbatim_runs=runs,
        anchored=anchored,
        relevant=relevant,
        detail="; ".join(parts),
    )
