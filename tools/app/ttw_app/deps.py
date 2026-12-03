"""Per-request helpers: database connection, templates, flash messages, markdown."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt

from ttw_app import __version__
from ttw_core import __version__ as core_version
from ttw_core import paths, store
from ttw_core.offline import offline
from ttw_core.timeutil import now_iso, utcnow

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
# Reports quote text from watched sites. Raw HTML is off, and so is the image rule: a
# report must never make the reader's browser fetch an address a watched party chose.
_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table").disable("image")

TOOLS = [
    ("brief", "Brief", "/brief"),
    ("archiver", "Archiver", "/archiver"),
    ("bsky-monitor", "Bluesky", "/bsky"),
    ("telegram-collector", "Telegram", "/telegram"),
    ("official-watch", "Official sources", "/watch"),
    ("reddit-collector", "Reddit", "/reddit"),
    ("propagation-tracer", "Propagation", "/trace"),
    ("citation-tracer", "Citations", "/cite"),
    ("domain-intel", "Domains", "/domains"),
    ("story", "Stories", "/stories"),
    ("search", "Search", "/search"),
    ("evidence", "Evidence", "/evidence"),
    ("runner", "Schedule", "/runner"),
]


def data_dir() -> Path:
    return paths.data_dir()


def get_conn() -> Iterator[sqlite3.Connection]:
    conn = store.connect(data_dir() / "ttw.db")
    store.migrate(conn)
    try:
        yield conn
    finally:
        conn.close()


def render(request: Request, template: str, **ctx):
    ctx.setdefault("tools", TOOLS)
    ctx.setdefault("msg", request.query_params.get("msg"))
    ctx.setdefault("err", request.query_params.get("err"))
    ctx.setdefault("now_utc", now_iso())
    ctx.setdefault("version", __version__)
    ctx.setdefault("core_version", core_version)
    ctx.setdefault("active", template.split("/")[0])
    ctx.setdefault("offline", offline())
    return templates.TemplateResponse(request, template, ctx)


def redirect(url: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
    if err:
        url += ("&" if "?" in url else "?") + "err=" + quote(err)
    return RedirectResponse(url, status_code=303)


def markdown_html(text: str) -> str:
    return _md.render(text)


def short(sha: str | None, n: int = 12) -> str:
    return (sha or "")[:n]


def utc_now_label() -> str:
    return now_iso() + " (" + utcnow().astimezone().strftime("%H:%M %Z local") + ")"


templates.env.filters["short"] = short
templates.env.filters["md"] = markdown_html
