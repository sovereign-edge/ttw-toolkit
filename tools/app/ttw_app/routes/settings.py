from __future__ import annotations

import importlib
import os

from fastapi import APIRouter, Request

from ttw_app.deps import data_dir, render, utc_now_label
from ttw_core import USER_AGENT
from ttw_core.browser import availability as browser_availability
from ttw_core.fetch import DEFAULT_INTERVAL, default_fetcher

router = APIRouter()

CREDS = [
    ("BSKY_RESEARCH_HANDLE", "bsky-monitor (only if a session is ever needed)"),
    ("BSKY_RESEARCH_APP_PASSWORD", "bsky-monitor (only if a session is ever needed)"),
    ("REDDIT_CLIENT_ID", "reddit-collector"),
    ("REDDIT_CLIENT_SECRET", "reddit-collector"),
    ("REDDIT_USER_AGENT", "reddit-collector"),
    ("REDDIT_RESEARCH_USERNAME", "reddit-collector (only if read access needs it)"),
    ("REDDIT_RESEARCH_PASSWORD", "reddit-collector (only if read access needs it)"),
    ("NEWSAPI_KEY", "propagation-tracer (optional provider)"),
    ("MEDIACLOUD_KEY", "propagation-tracer (optional provider)"),
    ("TTW_OPSEC_EXPECT", "domain-intel opsec check (expected exit network substrings)"),
    ("TTW_OPSEC_FORBID", "domain-intel opsec check (forbidden exit network substrings)"),
    ("TTW_OFFLINE", "all tools: 1 stops every request to any site (kill switch)"),
    ("TTW_DATA_DIR", "all tools (optional override)"),
]

PACKAGES = [
    ("archiver", "ttw_archiver"),
    ("bsky-monitor", "ttw_bsky"),
    ("telegram-collector", "ttw_telegram"),
    ("domain-intel", "ttw_domain"),
    ("runner", "ttw_runner"),
    ("brief", "ttw_brief"),
    ("official-watch", "ttw_watch"),
    ("reddit-collector", "ttw_reddit"),
    ("propagation-tracer", "ttw_trace"),
]


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


@router.get("/settings")
def settings_page(request: Request):
    d = data_dir()
    db = d / "ttw.db"
    raw_files = [p for p in (d / "raw").rglob("*") if p.is_file()] if (d / "raw").exists() else []
    installed = []
    for name, pkg in PACKAGES:
        try:
            mod = importlib.import_module(pkg)
            installed.append((name, pkg, True, getattr(mod, "__version__", "")))
        except ImportError as exc:
            installed.append((name, pkg, False, str(exc)))
    return render(
        request,
        "settings.html",
        active="settings",
        data_dir=d,
        db_path=db,
        db_size=_human(db.stat().st_size) if db.exists() else "absent",
        raw_count=len(raw_files),
        raw_size=_human(sum(p.stat().st_size for p in raw_files)),
        user_agent=USER_AGENT,
        browser=str(browser_availability()),
        rate=DEFAULT_INTERVAL,
        limiter_note=getattr(default_fetcher().limiter, "degraded", None),
        time_label=utc_now_label(),
        creds=[(var, tool, bool(os.environ.get(var))) for var, tool in CREDS],
        installed=installed,
    )
