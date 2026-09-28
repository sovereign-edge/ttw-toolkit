"""Sentence splitting, headline matching and attribution patterns. Defined in
ttw_trace.textmatch so that both tracers share them; kept here for this package's API."""

from __future__ import annotations

from ttw_trace.textmatch import (
    ATTRIBUTION_EN,
    ATTRIBUTION_RU,
    ATTRIBUTION_ZH,
    HEADLINE_MIN_SHARE,
    STOPWORDS,
    AttributionMatch,
    HeadlineMatch,
    attribution_phrases,
    compile_attribution,
    content_words,
    find_attribution,
    has_cjk,
    has_cyrillic,
    headline_in,
    name_variants,
    russian_stem_pattern,
    sentences,
    squash,
)

__all__ = [
    "ATTRIBUTION_EN",
    "ATTRIBUTION_RU",
    "ATTRIBUTION_ZH",
    "HEADLINE_MIN_SHARE",
    "STOPWORDS",
    "AttributionMatch",
    "HeadlineMatch",
    "attribution_phrases",
    "compile_attribution",
    "content_words",
    "find_attribution",
    "has_cjk",
    "has_cyrillic",
    "headline_in",
    "name_variants",
    "russian_stem_pattern",
    "sentences",
    "squash",
]
