"""Discovery providers. gdelt and local need no key; brave and google_cse need keys."""

from ttw_cite.providers.base import Candidate, OriginInfo, Outcome, Provider, SearchRecord

__all__ = ["Candidate", "OriginInfo", "Outcome", "Provider", "SearchRecord"]
