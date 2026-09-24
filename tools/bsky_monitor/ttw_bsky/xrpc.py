"""Pure helpers for the Bluesky XRPC API: URLs, post references, post views, matching.

Nothing here touches the network or the database, so all of it is unit tested
directly. The AppView JSON shapes follow the app.bsky lexicons; only the fields
the monitor stores are read, the whole object is kept as raw evidence.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from atproto import AtUri

from ttw_core.timeutil import normalise

PUBLIC_APPVIEW = "https://public.api.bsky.app/xrpc/"
FALLBACK_APPVIEW = "https://api.bsky.app/xrpc/"
DEFAULT_PDS = "https://bsky.social/xrpc/"
POST_COLLECTION = "app.bsky.feed.post"

SEARCH_POSTS = "app.bsky.feed.searchPosts"
AUTHOR_FEED = "app.bsky.feed.getAuthorFeed"
POST_THREAD = "app.bsky.feed.getPostThread"
GET_POSTS = "app.bsky.feed.getPosts"
RESOLVE_HANDLE = "com.atproto.identity.resolveHandle"

_BSKY_POST_URL = re.compile(r"^https?://(?:www\.)?bsky\.app/profile/([^/]+)/post/([^/?#]+)")
_QUERY_TOKEN = re.compile(r'"([^"]+)"|(\S+)')


def xrpc_url(base: str, method: str, params: dict[str, Any] | None = None) -> str:
    """Build an XRPC GET URL. Lists become repeated parameters; None values are dropped."""
    base = base if base.endswith("/") else base + "/"
    url = base + method
    if params:
        items: list[tuple[str, str]] = []
        for k, v in params.items():
            if v is None:
                continue
            if isinstance(v, list | tuple):
                items.extend((k, str(x)) for x in v)
            else:
                items.append((k, str(v)))
        if items:
            url += "?" + urlencode(items, quote_via=quote)
    return url


def method_of(url: str) -> str:
    """The XRPC method name in a URL, for capture notes."""
    return urlsplit(url).path.rsplit("/", 1)[-1]


# post references ------------------------------------------------------------------


def parse_post_ref(value: str) -> tuple[str, str]:
    """Accept an at:// URI or a bsky.app post URL. Returns (authority, rkey).

    The authority is a DID or a handle; the caller resolves handles to DIDs.
    """
    value = value.strip()
    if value.startswith("at://"):
        uri = AtUri.from_str(value)
        if uri.collection != POST_COLLECTION or not uri.rkey:
            raise ValueError(f"not a post URI: {value}")
        return uri.host, uri.rkey
    m = _BSKY_POST_URL.match(value)
    if m:
        return m.group(1), m.group(2)
    raise ValueError(f"not a Bluesky post reference (at:// URI or bsky.app URL): {value}")


def post_uri(authority: str, rkey: str) -> str:
    return f"at://{authority}/{POST_COLLECTION}/{rkey}"


def post_url(handle: str, uri: str) -> str:
    """Web link for a post: https://bsky.app/profile/<handle>/post/<rkey>."""
    return f"https://bsky.app/profile/{handle}/post/{AtUri.from_str(uri).rkey}"


# post views -------------------------------------------------------------------------


def flatten_post(view: dict) -> dict:
    """Pull the stored columns out of an app.bsky.feed.defs#postView."""
    record = view.get("record") or {}
    author = view.get("author") or {}
    reply = record.get("reply") or {}
    langs = record.get("langs") or []
    embed = view.get("embed")
    return {
        "uri": view["uri"],
        "cid": view.get("cid", ""),
        "author_did": author.get("did", ""),
        "author_handle": author.get("handle", ""),
        "created_at": normalise(record.get("createdAt")),
        "indexed_at": normalise(view.get("indexedAt")),
        "text": record.get("text", ""),
        "lang": langs[0] if langs else None,
        "reply_root": (reply.get("root") or {}).get("uri"),
        "reply_parent": (reply.get("parent") or {}).get("uri"),
        "embed_json": json.dumps(embed, ensure_ascii=False, sort_keys=True) if embed else None,
        "raw_json": json.dumps(view, ensure_ascii=False, sort_keys=True),
    }


def engagement_of(view: dict) -> dict[str, int]:
    return {
        "likes": int(view.get("likeCount") or 0),
        "reposts": int(view.get("repostCount") or 0),
        "replies": int(view.get("replyCount") or 0),
        "quotes": int(view.get("quoteCount") or 0),
    }


def thread_posts(thread: dict) -> list[dict]:
    """Every postView reachable from a getPostThread response: parents, the post, replies."""
    out: list[dict] = []
    node = thread.get("thread")
    parents: list[dict] = []
    p = node.get("parent") if isinstance(node, dict) else None
    while isinstance(p, dict) and p.get("$type") == "app.bsky.feed.defs#threadViewPost":
        parents.append(p["post"])
        p = p.get("parent")
    out.extend(reversed(parents))

    def walk(n: Any) -> None:
        if not isinstance(n, dict) or n.get("$type") != "app.bsky.feed.defs#threadViewPost":
            return
        out.append(n["post"])
        for r in n.get("replies") or []:
            walk(r)

    walk(node)
    return out


def plain_text(data: Any) -> str:
    """Readable extraction of an API response for the data/text mirror."""
    posts: list[dict] = []
    if isinstance(data, dict):
        if "posts" in data:
            posts = list(data["posts"])
        elif "feed" in data:
            posts = [item["post"] for item in data["feed"] if "post" in item]
        elif "thread" in data:
            posts = thread_posts(data)
        elif "did" in data and len(data) == 1:
            return data["did"]
    lines = []
    for v in posts:
        f = flatten_post(v)
        e = engagement_of(v)
        lines.append(
            f"{f['author_handle']}  {f['created_at'] or '?'}  {f['uri']}\n"
            f"likes={e['likes']} reposts={e['reposts']} replies={e['replies']} "
            f"quotes={e['quotes']}\n{f['text']}\n"
        )
    return "\n".join(lines)


# local matching -------------------------------------------------------------------------


def query_tokens(query: str) -> list[str]:
    """Split a search query into phrases (quoted) and words, lower-cased."""
    return [(a or b).lower() for a, b in _QUERY_TOKEN.findall(query) if (a or b)]


def matches_query(text: str, query: str) -> bool:
    """True when every phrase and word of the query occurs in the text (case-insensitive).

    This approximates the AppView's search for posts obtained another way (an author
    feed). Search operators such as from: or since: are ignored rather than evaluated.
    """
    low = text.lower()
    tokens = [t for t in query_tokens(query) if ":" not in t]
    return bool(tokens) and all(t in low for t in tokens)


def is_edge_refusal(status: int | None, content_type: str | None) -> bool:
    """A 401/403 that is not an XRPC JSON error came from a CDN edge, not the AppView."""
    ct = (content_type or "").lower()
    return status in (401, 403) and "json" not in ct
