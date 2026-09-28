"""Outlet names: kept here for the citation tracer's API, defined in ttw_trace.outlets
so that both tracers share one table with names in English, both Chinese scripts and
Russian."""

from __future__ import annotations

from ttw_trace.outlets import (
    MIN_GENERIC_LABEL,
    OUTLETS,
    aliases_for,
    names_by_lang,
    outlet_name,
)

ALIASES: dict[str, list[str]] = {
    domain: [*en, *hans, *ru] for domain, (en, hans, ru, _hant) in OUTLETS.items()
}

__all__ = [
    "ALIASES",
    "MIN_GENERIC_LABEL",
    "OUTLETS",
    "aliases_for",
    "names_by_lang",
    "outlet_name",
]
