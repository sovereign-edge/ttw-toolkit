"""Outbound links of a confirmed citer that look like other coverage of the story.

A page that cites the origin often links to other pickups ("as Gizmodo also reported").
Those links become candidates for the next round, so second-hand retellings are found
through the pages that cite them. Same-site links, social and share links, and links
whose anchor text and path share nothing with the story are left out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from lxml import html as lxml_html

from ttw_cite.patterns import content_words, has_cjk
from ttw_cite.providers.base import OriginInfo
from ttw_cite.urls import is_social, normalise, same_site

NAME = "outlinks"
MIN_SHARED_WORDS = 2
_NON_NEWS = re.compile(
    r"/(tag|tags|topic|topics|category|categories|author|authors|search|login|signup|"
    r"subscribe|newsletter|privacy|terms|about|contact|feed|rss|sitemap|wp-json|cdn-cgi)(/|$)",
    re.IGNORECASE,
)
_SHARE = re.compile(r"(share|sharer|intent/tweet|mailto:|javascript:|whatsapp|telegram)", re.I)


@dataclass
class Outlink:
    url: str
    anchor: str
    shared: list[str]


def story_words(origins: list[OriginInfo]) -> set[str]:
    words: set[str] = set()
    for o in origins:
        words.update(content_words(o.headline or ""))
        for e in o.entities:
            words.update(content_words(e))
    return words


def extract_outlinks(
    raw_html: bytes | str, page_url: str, origins: list[OriginInfo]
) -> list[Outlink]:
    """External links whose anchor text or URL path share at least MIN_SHARED_WORDS
    story words (headline and top entities), or whose anchor is a Chinese headline
    sharing a run of four characters with the origin headline."""
    if isinstance(raw_html, bytes):
        raw_html = raw_html.decode("utf-8", "replace")
    try:
        tree = lxml_html.fromstring(raw_html)
    except Exception:
        return []
    words = story_words(origins)
    cjk_heads = [
        re.sub(r"\s+", "", o.headline) for o in origins if o.headline and has_cjk(o.headline)
    ]
    origin_keys = {o.url_norm for o in origins}
    seen: set[str] = set()
    out: list[Outlink] = []
    for a in tree.xpath("//a[@href]"):
        href = (a.get("href") or "").strip()
        if not href or _SHARE.search(href) or href.startswith("#"):
            continue
        url = urljoin(page_url, href)
        if urlsplit(url).scheme not in ("http", "https"):
            continue
        n = normalise(url)
        if not n or n in seen or n in origin_keys or same_site(url, page_url) or is_social(url):
            continue
        if _NON_NEWS.search(urlsplit(url).path) or not urlsplit(url).path.strip("/"):
            continue
        anchor = " ".join(a.text_content().split())
        path_words = content_words(urlsplit(url).path.replace("-", " ").replace("_", " "))
        shared = sorted(words & (set(content_words(anchor)) | set(path_words)))
        cjk_hit = any(
            any(h[i : i + 4] in anchor for i in range(0, max(1, len(h) - 3)))
            for h in cjk_heads
            if anchor
        )
        if len(shared) >= MIN_SHARED_WORDS or cjk_hit:
            seen.add(n)
            out.append(Outlink(url=url, anchor=anchor[:200], shared=shared))
    return out
