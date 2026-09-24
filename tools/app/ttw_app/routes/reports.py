from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import groupby

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from ttw_app.deps import data_dir, markdown_html, render

router = APIRouter()


@dataclass
class ReportFile:
    tool: str
    name: str
    mtime: str
    size: str


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def scan_reports() -> list[ReportFile]:
    base = data_dir() / "reports"
    out: list[ReportFile] = []
    if not base.exists():
        return out
    for path in base.glob("*/*"):
        if not path.is_file() or path.name.startswith("."):
            continue
        st = path.stat()
        mtime = datetime.fromtimestamp(st.st_mtime, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        out.append(ReportFile(path.parent.name, path.name, mtime, _human(st.st_size)))
    out.sort(key=lambda r: (r.mtime, r.name), reverse=True)
    return out


@router.get("/reports")
def reports_page(request: Request):
    files = sorted(scan_reports(), key=lambda r: (r.tool, r.mtime, r.name), reverse=False)
    grouped = [
        (tool, sorted(list(items), key=lambda r: r.name, reverse=True))
        for tool, items in groupby(files, key=lambda r: r.tool)
    ]
    return render(
        request,
        "reports.html",
        active="reports",
        grouped=grouped,
        reports_dir=data_dir() / "reports",
    )


@router.get("/reports/{tool}/{name}")
def report_page(request: Request, tool: str, name: str, raw: int = 0):
    base = (data_dir() / "reports").resolve()
    path = (base / tool / name).resolve()
    if not str(path).startswith(str(base)) or not path.is_file():
        raise HTTPException(404, "no such report")
    text = path.read_text(encoding="utf-8", errors="replace")
    if raw:
        return PlainTextResponse(text)
    is_md = path.suffix.lower() == ".md"
    return render(
        request,
        "report.html",
        active="reports",
        tool=tool,
        name=name,
        is_markdown=is_md,
        html=markdown_html(text) if is_md else "",
        text=text,
    )
