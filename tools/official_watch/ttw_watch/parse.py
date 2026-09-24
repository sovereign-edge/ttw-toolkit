"""Pure parsing helpers: index and feed items, dates, MFA presser titles, alert matching.

Nothing here touches the network or the database, so every function is testable
against a fixture file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from urllib.parse import urldefrag, urljoin, urlsplit

import feedparser
from lxml import etree
from lxml import html as lxml_html

from ttw_core.timeutil import iso_z, parse_dt

# Same sentence rule as the archiver's textdiff (copied on purpose, not imported):
# split after Latin sentence punctuation plus whitespace, after CJK full-width
# punctuation regardless of spacing, and on line breaks.
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|(?<=[。！？；])\s*")
_WS = re.compile(r"\s+")


def split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for sent in _SENTENCE_END.split(line):
            sent = _WS.sub(" ", sent).strip()
            if sent:
                out.append(sent)
    return out


# items ----------------------------------------------------------------------------


@dataclass
class IndexItem:
    url: str
    title: str | None
    published_at: str | None = None  # ISO 8601 Z when known


def _clean_title(text: str | None) -> str | None:
    if text is None:
        return None
    t = _WS.sub(" ", text).strip()
    return t or None


def _absolute(base: str, href: str | None) -> str | None:
    if not href:
        return None
    href = href.strip()
    if href.startswith(("javascript:", "mailto:", "tel:", "#")):
        return None
    url, _frag = urldefrag(urljoin(base, href))
    if urlsplit(url).scheme not in ("http", "https"):
        return None
    return url


def parse_html_index(body: bytes, base_url: str, selector: str) -> list[IndexItem]:
    """Items from an HTML index page.

    selector is CSS, or XPath when it starts with '/' or '(' . Each matched element is an
    anchor or contains one; the anchor text is the title. A date printed inside the
    matched element, or encoded in the item URL, becomes published_at.
    """
    try:
        tree = lxml_html.document_fromstring(body)
    except (etree.ParserError, ValueError):
        return []
    if selector.startswith(("/", "(")):
        nodes = tree.xpath(selector)
    else:
        nodes = tree.cssselect(selector)
    items: list[IndexItem] = []
    seen: set[str] = set()
    for node in nodes:
        if not isinstance(node, lxml_html.HtmlElement):
            continue
        anchor = node if node.tag == "a" else next(iter(node.iter("a")), None)
        if anchor is None:
            continue
        url = _absolute(base_url, anchor.get("href"))
        if url is None or url in seen or url.rstrip("/") == base_url.rstrip("/"):
            continue
        seen.add(url)
        title = _clean_title(anchor.get("title")) or _clean_title(anchor.text_content())
        published = date_in_text(node.text_content()) or date_in_url(url)
        items.append(IndexItem(url=url, title=title, published_at=published))
    return items


def parse_feed(body: bytes, base_url: str) -> list[IndexItem]:
    """Items from an RSS or Atom feed via feedparser."""
    feed = feedparser.parse(body)
    items: list[IndexItem] = []
    seen: set[str] = set()
    for entry in feed.entries:
        url = _absolute(base_url, entry.get("link"))
        if url is None or url in seen:
            continue
        seen.add(url)
        published = None
        for key in ("published_parsed", "updated_parsed"):
            st = entry.get(key)
            if st:
                published = iso_z(datetime(*st[:6], tzinfo=UTC))
                break
        if published is None:
            published = date_in_text(entry.get("published") or "") or date_in_url(url)
        items.append(
            IndexItem(url=url, title=_clean_title(entry.get("title")), published_at=published)
        )
    return items


def parse_sitemap(body: bytes, base_url: str) -> list[IndexItem]:
    """Items from a sitemap: every <url><loc>, with <lastmod> as published_at."""
    try:
        root = etree.fromstring(body)
    except etree.XMLSyntaxError:
        return []
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    items: list[IndexItem] = []
    seen: set[str] = set()
    for node in root.findall("s:url", ns) + root.findall("url"):
        loc = node.findtext("s:loc", namespaces=ns) or node.findtext("loc")
        url = _absolute(base_url, loc)
        if url is None or url in seen:
            continue
        seen.add(url)
        lastmod = node.findtext("s:lastmod", namespaces=ns) or node.findtext("lastmod")
        dt = parse_dt(lastmod)
        title = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1] or url
        items.append(IndexItem(url=url, title=title, published_at=iso_z(dt) if dt else None))
    return items


def parse_index(kind: str, body: bytes, base_url: str, selector: str | None) -> list[IndexItem]:
    if kind == "rss":
        return parse_feed(body, base_url)
    if kind == "sitemap":
        return parse_sitemap(body, base_url)
    if kind == "html-index":
        if not selector:
            raise ValueError("html-index sources need an item selector")
        return parse_html_index(body, base_url, selector)
    raise ValueError(f"unknown source type {kind!r}; use rss, html-index or sitemap")


# dates ------------------------------------------------------------------------------

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for m in names
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE_CJK = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DATE_EN = re.compile(rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})\b", re.IGNORECASE)
_DATE_EN_DMY = re.compile(rf"\b(\d{{1,2}})\s+({_MONTH_ALT})\.?\s+(\d{{4}})\b", re.IGNORECASE)
_URL_T = re.compile(r"/t(\d{4})(\d{2})(\d{2})_")
_URL_YMD = re.compile(r"/(\d{4})/(\d{2})/(\d{2})/")
_URL_YMD_DASH = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_URL_COMPACT = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)")


def _valid(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def date_in_text(text: str) -> str | None:
    """First date in text as ISO 8601 (midnight UTC), or None."""
    d = date_only_in_text(text)
    return f"{d.isoformat()}T00:00:00Z" if d else None


def date_only_in_text(text: str) -> date | None:
    if not text:
        return None
    m = _DATE_CJK.search(text)
    if m:
        return _valid(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _DATE_ISO.search(text)
    if m:
        return _valid(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _DATE_EN.search(text)
    if m:
        return _valid(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
    m = _DATE_EN_DMY.search(text)
    if m:
        return _valid(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    return None


def date_only_in_url(url: str) -> date | None:
    path = urlsplit(url).path
    for rx in (_URL_T, _URL_YMD, _URL_YMD_DASH, _URL_COMPACT):
        m = rx.search(path)
        if m:
            d = _valid(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if d:
                return d
    return None


def date_in_url(url: str) -> str | None:
    d = date_only_in_url(url)
    return f"{d.isoformat()}T00:00:00Z" if d else None


_META_DATE = re.compile(
    r"<meta\s+[^>]*?(?:property|name)\s*=\s*[\"'](?:article:published_time|PubDate|"
    r"pubdate|publishdate|date|DC\.date\.issued)[\"'][^>]*?content\s*=\s*[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)
_META_DATE_REV = re.compile(
    r"<meta\s+[^>]*?content\s*=\s*[\"']([^\"']+)[\"'][^>]*?(?:property|name)\s*=\s*[\"']"
    r"(?:article:published_time|PubDate|pubdate|publishdate|date|DC\.date\.issued)[\"']",
    re.IGNORECASE,
)
_TIME_TAG = re.compile(r"<time[^>]*\bdatetime\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)


def date_in_page(raw: str) -> str | None:
    """Publication date from page metadata (meta tags, first <time datetime>), or None."""
    head = raw[:60000]
    for rx in (_META_DATE, _META_DATE_REV, _TIME_TAG):
        m = rx.search(head)
        if m:
            dt = parse_dt(m.group(1))
            if dt:
                return iso_z(dt)
    return None


# MFA presser titles ------------------------------------------------------------------

# Presser type by fixed phrases in each language. Ordered: first match wins.
PRESSER_TYPES_ZH: list[tuple[str, str]] = [
    ("主持例行记者会", "regular"),
    ("例行记者会", "regular"),
    ("答记者问", "remarks"),
    ("发表谈话", "statement"),
    ("声明", "statement"),
    ("谈话", "statement"),
]
PRESSER_TYPES_EN: list[tuple[str, str]] = [
    ("regular press conference", "regular"),
    ("press conference", "regular"),
    ("remarks", "remarks"),
    ("statement", "statement"),
]


@dataclass(frozen=True)
class PresserKey:
    date: date | None
    kind: str

    @property
    def complete(self) -> bool:
        return self.date is not None and self.kind != "other"


def presser_key(title: str | None, url: str, lang: str) -> PresserKey:
    """(date, type) for an official item, from a fixed-pattern title and the URL.

    The date comes from the title when printed there, otherwise from the URL
    (fmprc item ids carry t<yyyymmdd>_). Type is a small lookup, not a translation.
    """
    title = title or ""
    table = PRESSER_TYPES_ZH if lang == "zh" else PRESSER_TYPES_EN
    haystack = title if lang == "zh" else title.lower()
    kind = "other"
    for phrase, name in table:
        if phrase in haystack:
            kind = name
            break
    d = date_only_in_text(title) or date_only_in_url(url)
    return PresserKey(date=d, kind=kind)


# alerts ------------------------------------------------------------------------------


def compile_rule(pattern: str) -> re.Pattern[str]:
    """Plain keyword: case-insensitive substring. /regex/ : compiled as a regex."""
    if len(pattern) > 2 and pattern.startswith("/") and pattern.endswith("/"):
        return re.compile(pattern[1:-1], re.IGNORECASE)
    return re.compile(re.escape(pattern), re.IGNORECASE)


def rule_applies(rule_lang: str, item_lang: str | None) -> bool:
    return rule_lang in ("any", "", None) or (item_lang or "").lower() == rule_lang.lower()


def find_match(pattern: str, title: str | None, text: str) -> str | None:
    """The first sentence (title counts as one) matching pattern, or None."""
    rx = compile_rule(pattern)
    for sentence in ([title] if title else []) + split_sentences(text):
        if rx.search(sentence):
            return sentence
    return None
