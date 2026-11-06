"""Parsing of Telegram's public web preview (https://t.me/s/<channel>) with lxml. No I/O.

The preview is a server-rendered page that Telegram publishes for channels whose owner
left the web preview on. It shows the newest twenty posts, pages backwards with
?before=<post id>, searches within the channel with ?q=<text>, and serves a single
post at https://t.me/<channel>/<id>?embed=1. Everything here reads that markup; the
collector in core.py decides what to do with it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode, urlsplit

from lxml import html as lxml_html

from ttw_core.timeutil import normalise

BASE = "https://t.me"
_COUNT_RE = re.compile(r"^\s*([\d][\d,]*(?:\.\d+)?)\s*([KMB]?)\s*$", re.I)
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_BG_RE = re.compile(r"background-image\s*:\s*url\(\s*['\"]?([^'\")]+)")
_SUFFIX = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}
_COUNTER_KINDS = (
    ("subscr", "subscribers"),
    ("member", "subscribers"),
    ("photo", "photos"),
    ("video", "videos"),
    ("file", "files"),
    ("link", "links"),
)


@dataclass
class ChannelInfo:
    username: str
    title: str | None = None
    description: str | None = None
    verified: bool = False
    counters: dict[str, int | None] = field(default_factory=dict)
    counters_raw: dict[str, str] = field(default_factory=dict)


@dataclass
class Message:
    ref: str
    channel: str
    post_id: int
    posted_at: str | None
    text: str
    text_html: str | None
    views: int | None
    views_raw: str | None
    author: str | None = None
    forwarded_from: str | None = None
    forwarded_from_url: str | None = None
    reply_to: str | None = None
    media: dict = field(default_factory=dict)
    links: list[dict] = field(default_factory=list)
    service: bool = False


@dataclass
class Page:
    channel: ChannelInfo | None
    messages: list[Message]
    before: int | None = None
    after: int | None = None

    @property
    def username(self) -> str | None:
        if self.channel is not None:
            return self.channel.username
        return self.messages[0].channel if self.messages else None


# references and URLs ------------------------------------------------------------------


HOSTS = {"t.me", "telegram.me", "telegram.dog", "www.t.me"}
# First path segments of t.me that are features, not channels.
RESERVED = {
    "s", "c", "joinchat", "addstickers", "addemoji", "addlist", "addtheme", "share", "proxy",
    "socks", "login", "iv", "setlanguage", "confirmphone", "msg", "bg", "invoice", "boost",
    "giftcode", "contact", "blog", "faq", "apps", "dl",
}


def _telegram_path(text: str) -> list[str] | None:
    """Path segments of a Telegram link without the leading s/, or None when the text
    is a bare handle. ValueError for a link to anywhere else: the first segment of some
    other site's URL is not a channel."""
    raw = (text or "").strip()
    if "/" not in raw and not raw.lower().startswith(("t.me", "telegram.me")):
        return None
    if "://" not in raw:
        raw = "https://" + raw.removeprefix("//")
    parts = urlsplit(raw)
    if (parts.hostname or "").lower() not in HOSTS:
        raise ValueError(f"not a Telegram link: {text!r}")
    segments = [p for p in parts.path.split("/") if p]
    if segments and segments[0] == "s":
        segments = segments[1:]
    return segments


def _handle(raw: str, text: str) -> str:
    raw = raw.lstrip("@")
    if not _USERNAME_RE.match(raw) or raw.lower() in RESERVED:
        raise ValueError(f"not a Telegram channel handle: {text!r}")
    return raw.lower()


def normalise_username(text: str) -> str:
    """'@Name', 'name', 'https://t.me/s/Name', 't.me/Name/12' -> 'name'. ValueError if not a
    channel handle, a link to another site, or a t.me feature such as joinchat."""
    segments = _telegram_path(text)
    if segments is None:
        return _handle((text or "").strip(), text)
    return _handle(segments[0] if segments else "", text)


def parse_post_ref(text: str) -> tuple[str, int]:
    """'channel/123', 'https://t.me/channel/123', 't.me/s/channel/123?x' -> ('channel', 123)."""
    raw = (text or "").strip()
    if "://" in raw or raw.lower().startswith(("t.me", "telegram.me")):
        parts = _telegram_path(raw) or []
    else:
        parts = raw.lstrip("@").split("/")
    if len(parts) != 2 or not parts[1].isdigit():
        raise ValueError(f"not a Telegram post reference: {text!r}")
    return _handle(parts[0], text), int(parts[1])


def post_ref(username: str, post_id: int) -> str:
    return f"{username.lower()}/{post_id}"


def post_url(ref: str) -> str:
    return f"{BASE}/{ref}"


def channel_url(
    username: str, before: int | None = None, after: int | None = None, q: str | None = None
) -> str:
    params: list[tuple[str, str]] = []
    if q:
        params.append(("q", q))
    if before is not None:
        params.append(("before", str(before)))
    if after is not None:
        params.append(("after", str(after)))
    url = f"{BASE}/s/{quote(username)}"
    return url + ("?" + urlencode(params) if params else "")


def embed_url(username: str, post_id: int) -> str:
    return f"{BASE}/{quote(username)}/{post_id}?embed=1"


def is_preview_url(url: str) -> bool:
    """True for a t.me/s/<channel> URL; the preview redirects elsewhere when a channel
    has no public preview (private, nonexistent, or preview turned off)."""
    return urlsplit(url).path.startswith("/s/")


def parse_count(text: str | None) -> int | None:
    """'3.1M' -> 3100000, '16.2K' -> 16200, '1,234' -> 1234; None when unreadable."""
    if text is None:
        return None
    m = _COUNT_RE.match(text)
    if not m:
        return None
    number = float(m.group(1).replace(",", ""))
    return int(round(number * _SUFFIX[m.group(2).lower()]))


# markup -------------------------------------------------------------------------------


def _classes(el) -> set[str]:
    return set((el.get("class") or "").split())


def _find(el, cls: str, tag: str = "*"):
    for node in el.iter(tag if tag != "*" else None):
        if cls in _classes(node):
            return node
    return None


def _find_all(el, cls: str, tag: str = "*") -> list:
    return [node for node in el.iter(tag if tag != "*" else None) if cls in _classes(node)]


def _text(el) -> str:
    if el is None:
        return ""
    return " ".join(el.text_content().split())


def _multiline_text(el) -> str:
    """Text of an element with <br> as line breaks and whitespace tidied per line."""
    if el is None:
        return ""
    for br in el.iter("br"):
        br.tail = "\n" + (br.tail or "")
    text = el.text_content().replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    out = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", out)


def _inner_html(el) -> str:
    parts = [el.text or ""]
    for child in el:
        parts.append(lxml_html.tostring(child, encoding="unicode", with_tail=True))
    return "".join(parts).strip()


def _bg_url(el) -> str | None:
    m = _BG_RE.search(el.get("style") or "") if el is not None else None
    return m.group(1) if m else None


def _ref_from_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        username, post_id = parse_post_ref(url)
    except ValueError:
        return None
    return post_ref(username, post_id)


def _parse_channel(tree) -> ChannelInfo | None:
    info = _find(tree, "tgme_channel_info", "div")
    if info is None:
        return None
    username_el = _find(info, "tgme_channel_info_header_username", "div")
    username = _text(username_el).lstrip("@").lower()
    if not username:
        return None
    title = _text(_find(info, "tgme_channel_info_header_title", "div")) or None
    description = _multiline_text(_find(info, "tgme_channel_info_description", "div")) or None
    labels = _find(info, "tgme_channel_info_header_labels", "div")
    verified = labels is not None and _find(labels, "verified-icon") is not None
    counters: dict[str, int | None] = {}
    counters_raw: dict[str, str] = {}
    for counter in _find_all(info, "tgme_channel_info_counter", "div"):
        value = _text(_find(counter, "counter_value", "span"))
        kind_text = _text(_find(counter, "counter_type", "span")).lower()
        kind = next((name for prefix, name in _COUNTER_KINDS if kind_text.startswith(prefix)), None)
        if kind is None or not value:
            continue
        counters[kind] = parse_count(value)
        counters_raw[kind] = value
    return ChannelInfo(username, title, description, verified, counters, counters_raw)


def _parse_message(el) -> Message | None:
    data_post = (el.get("data-post") or "").strip()
    try:
        username, post_id = parse_post_ref(data_post)
    except ValueError:
        return None
    classes = _classes(el)
    text_el = None
    for node in _find_all(el, "tgme_widget_message_text", "div"):
        if "js-message_text" in _classes(node):
            text_el = node
            break
    text_html = _inner_html(text_el) if text_el is not None else None
    links: list[dict] = []
    if text_el is not None:
        for a in text_el.iter("a"):
            href = (a.get("href") or "").strip()
            if href and not href.startswith("tg://"):
                links.append({"url": href, "text": _text(a)})
    text = _multiline_text(text_el)

    time_el = None
    date_el = _find(el, "tgme_widget_message_date", "a")
    if date_el is not None:
        time_el = date_el.find(".//time")
    posted_at = normalise(time_el.get("datetime")) if time_el is not None else None

    views_raw = _text(_find(el, "tgme_widget_message_views", "span")) or None
    author = _text(_find(el, "tgme_widget_message_from_author", "span")) or None

    fwd = _find(el, "tgme_widget_message_forwarded_from_name", "a")
    if fwd is None:
        fwd = _find(el, "tgme_widget_message_forwarded_from_name", "span")
    forwarded_from = _text(fwd) or None
    forwarded_from_url = (fwd.get("href") if fwd is not None else None) or None

    reply = _find(el, "tgme_widget_message_reply", "a")
    reply_to = _ref_from_url(reply.get("href")) if reply is not None else None

    media: dict = {}
    photos = [
        {"url": a.get("href"), "image": _bg_url(a)}
        for a in _find_all(el, "tgme_widget_message_photo_wrap", "a")
    ]
    if photos:
        media["photos"] = photos
    videos = []
    for a in _find_all(el, "tgme_widget_message_video_player", "a") + _find_all(
        el, "tgme_widget_message_roundvideo_player", "a"
    ):
        video = a.find(".//video")
        duration = _text(_find(a, "message_video_duration", "time")) or None
        videos.append(
            {
                "url": a.get("href"),
                "thumb": _bg_url(_find(a, "tgme_widget_message_video_thumb", "i")),
                "src": video.get("src") if video is not None else None,
                "duration": duration,
            }
        )
    if videos:
        media["videos"] = videos
    docs = []
    for a in _find_all(el, "tgme_widget_message_document_wrap", "a"):
        docs.append(
            {
                "url": a.get("href"),
                "title": _text(_find(a, "tgme_widget_message_document_title", "div")) or None,
                "extra": _text(_find(a, "tgme_widget_message_document_extra", "div")) or None,
            }
        )
    if docs:
        media["documents"] = docs
    preview = _find(el, "tgme_widget_message_link_preview", "a")
    if preview is not None:
        media["link_preview"] = {
            "url": preview.get("href"),
            "site_name": _text(_find(preview, "link_preview_site_name", "div")) or None,
            "title": _text(_find(preview, "link_preview_title", "div")) or None,
            "description": _text(_find(preview, "link_preview_description", "div")) or None,
            "image": _bg_url(_find(preview, "link_preview_image", "i")),
        }
    poll = _find(el, "tgme_widget_message_poll", "div")
    if poll is not None:
        media["poll"] = {
            "question": _text(_find(poll, "tgme_widget_message_poll_question", "div")) or None,
            "options": [
                _text(o) for o in _find_all(poll, "tgme_widget_message_poll_option_text", "div")
            ],
        }
    notes = []
    for label in _find_all(el, "message_media_not_supported_label", "div"):
        t = _text(label)
        if t and t not in notes:
            notes.append(t)
    if notes:
        media["notes"] = notes

    return Message(
        ref=post_ref(username, post_id),
        channel=username,
        post_id=post_id,
        posted_at=posted_at,
        text=text,
        text_html=text_html,
        views=parse_count(views_raw),
        views_raw=views_raw,
        author=author,
        forwarded_from=forwarded_from,
        forwarded_from_url=forwarded_from_url,
        reply_to=reply_to,
        media=media,
        links=links,
        service="tgme_widget_message_service" in classes or "service_message" in classes,
    )


def parse_page(data: bytes | str) -> Page:
    """Channel block, posts in page order (oldest first, as Telegram renders them) and the
    before/after ids of the paging links. Works for the channel feed, the ?q= search
    results and a single ?embed=1 post."""
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    if not data.strip():
        return Page(None, [])
    tree = lxml_html.fromstring(data)
    channel = _parse_channel(tree)
    messages: list[Message] = []
    for el in _find_all(tree, "tgme_widget_message", "div"):
        if el.get("data-post") is None:
            continue
        m = _parse_message(el)
        if m is not None:
            messages.append(m)
    before = after = None
    for a in _find_all(tree, "tme_messages_more", "a"):
        if a.get("data-before", "").isdigit():
            before = int(a.get("data-before"))
        if a.get("data-after", "").isdigit():
            after = int(a.get("data-after"))
    return Page(channel, messages, before, after)


def plain_text(page: Page) -> str:
    """Readable extraction of a preview page for the data/text mirror."""
    lines: list[str] = []
    if page.channel is not None:
        c = page.channel
        counters = " ".join(f"{k}={v}" for k, v in c.counters_raw.items())
        lines.append(f"channel @{c.username}: {c.title or ''}  {counters}".rstrip())
        if c.description:
            lines.append(c.description)
        lines.append("")
    for m in page.messages:
        head = f"{m.ref}  {m.posted_at or '?'}  views={m.views_raw or '?'}"
        if m.forwarded_from:
            head += f"  forwarded from {m.forwarded_from}"
        if m.reply_to:
            head += f"  reply to {m.reply_to}"
        if m.author:
            head += f"  signed {m.author}"
        lines.append(head)
        if m.text:
            lines.append(m.text)
        for item in media_summary(m.media):
            lines.append(f"[{item}]")
        lines.append("")
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


def media_summary(media: dict) -> list[str]:
    out: list[str] = []
    if media.get("photos"):
        n = len(media["photos"])
        out.append(f"photo x{n}" if n > 1 else "photo")
    for v in media.get("videos") or []:
        out.append("video" + (f" {v['duration']}" if v.get("duration") else ""))
    for d in media.get("documents") or []:
        out.append("file: " + (d.get("title") or d.get("url") or ""))
    lp = media.get("link_preview")
    if lp:
        out.append(f"link preview: {lp.get('title') or ''} <{lp.get('url') or ''}>".strip())
    if media.get("poll"):
        out.append("poll: " + (media["poll"].get("question") or ""))
    for note in media.get("notes") or []:
        out.append(note)
    return out


def link_signature(links: list[dict] | None) -> list[str]:
    """The addresses a post's text links to, as a comparable list."""
    return sorted({str(x.get("url") or x.get("href") or "") for x in links or []} - {""})


def media_signature(media: dict | None) -> list[str]:
    """What a post carries, in a form that only changes when the post was edited: how
    many photos, each video's length, file names, the poll question. Addresses of media
    files and the link preview are left out, because Telegram's servers change those on
    their own."""
    media = media or {}
    out: list[str] = []
    if media.get("photos"):
        out.append(f"photos x{len(media['photos'])}")
    for v in media.get("videos") or []:
        out.append("video" + (f" {v['duration']}" if v.get("duration") else ""))
    for d in media.get("documents") or []:
        out.append("file: " + str(d.get("title") or ""))
    if media.get("poll"):
        out.append("poll: " + str(media["poll"].get("question") or ""))
    return out


# local matching -------------------------------------------------------------------------


def query_tokens(query: str) -> list[str]:
    """Quoted phrases and bare words of a query, lower-cased, in order."""
    out: list[str] = []
    for m in re.finditer(r'"([^"]+)"|(\S+)', query):
        token = (m.group(1) or m.group(2)).strip().lower()
        if token:
            out.append(token)
    return out


def matches_query(text: str, query: str) -> bool:
    """True when every quoted phrase and bare word of the query occurs in the text,
    case-insensitively. The same rule the Bluesky monitor applies to account feeds."""
    low = (text or "").lower()
    tokens = query_tokens(query)
    return bool(tokens) and all(t in low for t in tokens)
