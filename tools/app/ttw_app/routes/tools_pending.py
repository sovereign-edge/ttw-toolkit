"""Placeholder page for a tool whose web page is not installed yet."""

from __future__ import annotations

from fastapi import APIRouter, Request

from ttw_app.deps import TOOLS, render


def make_router(prefix: str) -> APIRouter:
    router = APIRouter()
    label = next((lbl for _, lbl, href in TOOLS if href.strip("/") == prefix), prefix)

    @router.get(f"/{prefix}")
    def pending(request: Request):
        return render(request, "pending.html", label=label, active=prefix)

    return router
