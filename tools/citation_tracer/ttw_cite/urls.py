"""URL normalisation and the set of forms a URL takes in HTML.

normalise() gives one comparable key per page: https, lowercase host without www., m.
or amp. prefixes, no /amp suffix, no fragment, no tracking parameters, no trailing
slash. Archive wrappers (web.archive.org, archive.ph and friends) are unwrapped, so a
link to an archived copy of the origin still counts as a link to the origin.
variants() goes the other way: every spelling to look for in a page.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PREFIXES = ("utm_", "mc_", "pk_", "piwik_", "matomo_", "hsa_", "vero_", "_hs")
TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "gbraid",
    "wbraid",
    "msclkid",
    "yclid",
    "igshid",
    "igsh",
    "twclid",
    "ttclid",
    "ref",
    "ref_src",
    "ref_url",
    "referer",
    "referrer",
    "s",
    "ncid",
    "cmpid",
    "cmp",
    "ocid",
    "ftag",
    "spm",
    "_ga",
    "_gl",
    "__twitter_impression",
    "sr_share",
    "share_type",
    "share",
    "ito",
    "amp",
    "outputtype",
    "output",
    "smid",
    "smtyp",
    "taid",
    "guccounter",
    "guce_referrer",
    "guce_referrer_sig",
    "xtor",
    "at_medium",
    "at_campaign",
    "at_custom1",
    "at_custom2",
    "at_custom3",
    "at_custom4",
    "srnd",
    "leadsource",
    "sh",
    "stream",
    "ns_mchannel",
    "ns_campaign",
    "ns_source",
    "ns_linkname",
    "ns_fee",
}
HOST_PREFIXES = ("www.", "m.", "amp.", "mobile.", "www2.", "edition.", "lite.")
ARCHIVE_HOSTS = {"archive.ph", "archive.today", "archive.is", "archive.li", "archive.vn"}
SOCIAL_DOMAINS = {
    "twitter.com",
    "x.com",
    "t.co",
    "facebook.com",
    "fb.com",
    "instagram.com",
    "threads.net",
    "bsky.app",
    "reddit.com",
    "redd.it",
    "linkedin.com",
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "pinterest.com",
    "whatsapp.com",
    "telegram.me",
    "t.me",
    "mastodon.social",
    "flipboard.com",
    "wa.me",
    "line.me",
    "weibo.com",
    "weibo.cn",
    "qq.com",
    "douyin.com",
}

_WAYBACK_RE = re.compile(
    r"^https?://(?:web\.)?archive\.org/web/(?:\d{1,14}[a-z_]*/|\*/)?(.+)$", re.IGNORECASE
)
_AMP_TAIL_RE = re.compile(r"(?:/amp|/amp/|\.amp|/amp\.html|/amp\.htm)$", re.IGNORECASE)
_TRIM_RE = re.compile(r'^[\s<>"\'()\[\]{}]+|[\s<>"\'()\[\]{},.;:!?]+$')


def unwrap_archive(url: str) -> str:
    """The page behind an archive.org or archive.ph style wrapper, else the URL itself."""
    url = url.strip()
    m = _WAYBACK_RE.match(url)
    if m:
        inner = m.group(1)
        if inner.startswith(("http://", "https://")):
            return inner
        return "https://" + inner.lstrip("/")
    parts = urlsplit(url)
    host = parts.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    if host in ARCHIVE_HOSTS:
        path = parts.path.lstrip("/")
        # archive.ph/https://example.com/... and archive.ph/2026.09.19/https://example.com/...
        m2 = re.match(r"^(?:[\w.\-]+/)?(https?://.+)$", path)
        if m2:
            return m2.group(1)
    return url


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k in TRACKING_PARAMS or any(k.startswith(p) for p in TRACKING_PREFIXES)


def strip_tracking(query: str) -> str:
    pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if not _is_tracking(k)]
    pairs = [(k, v) for k, v in pairs if k]
    return urlencode(sorted(pairs), doseq=True)


def strip_host(host: str) -> str:
    host = host.lower().split("@")[-1]
    if host.endswith(":80") or host.endswith(":443"):
        host = host.rsplit(":", 1)[0]
    changed = True
    while changed:
        changed = False
        for p in HOST_PREFIXES:
            if host.startswith(p) and host.count(".") >= 2:
                host = host[len(p) :]
                changed = True
    return host


def normalise(url: str) -> str:
    """One comparable form of a URL. Never raises; junk comes back trimmed and lowercased."""
    url = _TRIM_RE.sub("", url or "")
    if not url:
        return ""
    url = unwrap_archive(url)
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme == "http":
        scheme = "https"
    host = strip_host(parts.netloc)
    path = parts.path or ""
    path = _AMP_TAIL_RE.sub("", path)
    path = re.sub(r"/{2,}", "/", path)
    if path.endswith("/index.html") or path.endswith("/index.htm"):
        path = path.rsplit("/", 1)[0]
    path = path.rstrip("/")
    query = strip_tracking(parts.query) if parts.query else ""
    return urlunsplit((scheme, host, path, query, ""))


def bare_key(url: str) -> str:
    """The normalised URL without its scheme: the substring that any wrapper contains."""
    n = normalise(url)
    return n.split("://", 1)[-1] if n else ""


def domain_of(url: str) -> str:
    return strip_host(urlsplit(normalise(url)).netloc)


def is_social(url: str) -> bool:
    d = domain_of(url)
    return any(d == s or d.endswith("." + s) for s in SOCIAL_DOMAINS)


def same_site(a: str, b: str) -> bool:
    return registered_domain(a) == registered_domain(b)


def same_page(a: str, b: str) -> bool:
    """The same article on the same site under another subdomain or query string:
    cnn.com/x, edition.cnn.com/x and cnn.com/x?cid=ios_app are one page."""
    pa, pb = urlsplit(normalise(a)), urlsplit(normalise(b))
    if not pa.path.strip("/") or not pb.path.strip("/"):
        return normalise(a) == normalise(b)
    return registered_domain(a) == registered_domain(b) and pa.path == pb.path


_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne", "go"}


def registered_domain(url_or_host: str) -> str:
    host = url_or_host if "://" not in url_or_host else urlsplit(url_or_host).netloc
    host = strip_host(host)
    labels = [x for x in host.split(".") if x]
    if len(labels) <= 2:
        return host
    if labels[-2] in _SECOND_LEVEL and len(labels) >= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def variants(url: str) -> set[str]:
    """Every spelling of the URL to look for in HTML: http and https, with and without
    www., with and without a trailing slash, amp forms, and archive wrappers."""
    n = normalise(url)
    if not n:
        return set()
    parts = urlsplit(n)
    host, path, query = parts.netloc, parts.path, parts.query
    out: set[str] = set()
    hosts = {host, "www." + host}
    paths = {path, path + "/", path + "/amp", path + "/amp/"}
    if path:
        paths.add(path + ".amp")
    else:
        paths = {"", "/", "/amp"}
    for h in hosts:
        for p in paths:
            q = f"?{query}" if query else ""
            for scheme in ("http", "https"):
                out.add(f"{scheme}://{h}{p}{q}")
        out.add(f"{h}{path}{('?' + query) if query else ''}")
        out.add(f"https://amp.{h.removeprefix('www.')}{path}")
    core = n
    out.add(f"https://web.archive.org/web/{core}")
    out.add(f"https://web.archive.org/web/*/{core}")
    out.add(f"https://archive.ph/{core}")
    out.add(f"https://archive.today/{core}")
    out.add(f"https://archive.is/{core}")
    return out


_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.IGNORECASE)


def urls_in_text(text: str | None) -> list[str]:
    """Every http(s) URL in a piece of text, trimmed of trailing punctuation, in order."""
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for m in _URL_IN_TEXT_RE.finditer(text):
        u = _TRIM_RE.sub("", m.group(0))
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out
