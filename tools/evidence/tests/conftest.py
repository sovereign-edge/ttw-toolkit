from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from ttw_evidence.core import Evidence

from ttw_core import store

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 9, 24, 12, 0, 0, tzinfo=UTC)
AT = "2026-09-24T05:06:07Z"


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    monkeypatch.delenv("TTW_TSA_URL", raising=False)
    monkeypatch.delenv("TTW_TSA_CERT_URL", raising=False)
    return d


@pytest.fixture
def ev(data_dir) -> Evidence:
    conn = store.connect(data_dir / "ttw.db")
    e = Evidence(conn=conn, data_dir=data_dir, now=NOW)
    yield e
    conn.close()


def add_capture(
    ev: Evidence,
    body: bytes,
    *,
    tool: str = "archiver",
    status: int | None = 200,
    at: str = AT,
    url: str = "https://a.test/x",
    text: str | None = "extracted text",
    with_warc: bool = True,
) -> int:
    """Insert a capture with a real raw (and text) file. with_warc=False inserts by SQL."""
    sha = store.sha256_hex(body)
    raw = store.raw_path_for(tool, sha, "html", at, ev.data_dir)
    store.write_raw(raw, body)
    text_rel = None
    if text is not None:
        tpath = store.text_path_for(raw)
        store.write_text(tpath, text)
        text_rel = str(tpath.relative_to(ev.data_dir))
    row = store.CaptureRow(
        tool=tool,
        requested_url=url,
        final_url=url,
        status=status,
        captured_at=at,
        sha256=sha,
        raw_path=str(raw.relative_to(ev.data_dir)),
        text_path=text_rel,
        headers_json=store.headers_to_json([("Content-Type", "text/html")]) if status else None,
    )
    if with_warc:
        return store.insert_capture(ev.conn, row, ev.data_dir)
    cur = ev.conn.execute(
        """INSERT INTO captures(tool, requested_url, final_url, status, captured_at, sha256,
                                raw_path, text_path, headers_json)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (tool, url, url, status, at, sha, row.raw_path, text_rel, row.headers_json),
    )
    ev.conn.commit()
    return int(cur.lastrowid)
