import json
from pathlib import Path

import pytest
from warcio.archiveiterator import ArchiveIterator

from ttw_core import store, warc

BODY = b"<html><body><p>hello evidence</p></body></html>"
AT = "2026-09-24T05:06:07Z"


def _insert(
    conn, data_dir: Path, tool="archiver", status=200, body=BODY, at=AT, url="https://a.test/x"
):
    sha = store.sha256_hex(body)
    raw = store.raw_path_for(tool, sha, "html", at, data_dir)
    store.write_raw(raw, body)
    row = store.CaptureRow(
        tool=tool,
        requested_url=url,
        final_url=url + "?final" if status else url,
        status=status,
        captured_at=at,
        sha256=sha,
        raw_path=str(raw.relative_to(data_dir)),
        headers_json=store.headers_to_json(
            [("Content-Type", "text/html"), ("Content-Encoding", "gzip"), ("Set-Cookie", "a")]
        )
        if status
        else None,
        note="manual_import: x.html" if status is None else None,
    )
    return store.insert_capture(conn, row, data_dir)


def _records(path: Path):
    with open(path, "rb") as fh:
        return [
            (r.rec_type, dict(r.rec_headers.headers), r.http_headers, r.content_stream().read())
            for r in ArchiveIterator(fh)
        ]


def test_migration_adds_warc_columns(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(captures)")}
    assert {"warc_path", "warc_record_id"} <= cols


def test_capture_produces_readable_response_record(conn, data_dir):
    cid = _insert(conn, data_dir)
    row = store.get_capture(conn, cid)
    assert row["warc_path"] == "warc/archiver/2026-09-24.warc.gz"
    assert row["warc_record_id"].startswith("urn:uuid:")
    recs = _records(data_dir / row["warc_path"])
    assert [r[0] for r in recs] == ["warcinfo", "response"]
    info = recs[0][3].decode()
    assert "software: ttw-toolkit/" in info
    rtype, headers, http, body = recs[1]
    assert headers["WARC-Target-URI"] == "https://a.test/x?final"
    assert headers["WARC-Record-ID"] == f"<{row['warc_record_id']}>"
    assert headers["WARC-Date"] == AT
    assert headers["WARC-Payload-Digest"] == "sha256:" + row["sha256"]
    assert headers["WARC-X-TTW-Note"] == "body stored decoded"
    assert headers["WARC-X-TTW-Requested-URI"] == "https://a.test/x"
    assert http.get_statuscode() == "200"
    assert http.statusline == "200 OK"
    assert http.get_header("content-type") == "text/html"
    assert http.get_header("content-encoding") is None
    assert http.get_header("content-length") == str(len(BODY))
    assert body == BODY


def test_import_without_status_is_resource_record(conn, data_dir):
    cid = _insert(conn, data_dir, status=None)
    row = store.get_capture(conn, cid)
    recs = _records(data_dir / row["warc_path"])
    assert recs[-1][0] == "resource"
    assert recs[-1][1]["WARC-Target-URI"] == "https://a.test/x"
    assert recs[-1][3] == BODY


def test_appending_keeps_earlier_records_readable(conn, data_dir):
    a = _insert(conn, data_dir)
    b = _insert(conn, data_dir, body=b"second body")
    ra, rb = store.get_capture(conn, a), store.get_capture(conn, b)
    assert ra["warc_path"] == rb["warc_path"]
    recs = _records(data_dir / ra["warc_path"])
    assert [r[0] for r in recs] == ["warcinfo", "response", "response"]
    assert recs[2][3] == b"second body"
    ids = [rid for rid, _ in warc.iter_records(data_dir / ra["warc_path"])]
    assert ids[1:] == [ra["warc_record_id"], rb["warc_record_id"]]


def test_fake_raw_path_leaves_warc_columns_null(conn):
    row = store.CaptureRow(
        tool="t",
        requested_url="https://a",
        final_url="https://a",
        status=200,
        captured_at=AT,
        sha256="0" * 64,
        raw_path="raw/t/2026/09/24/nothing.html",
    )
    cid = store.insert_capture(conn, row)
    got = store.get_capture(conn, cid)
    assert got["warc_path"] is None and got["warc_record_id"] is None
    assert got["note"] is None


def test_warc_failure_is_noted_not_fatal(conn, data_dir, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(warc, "append_capture_record", boom)
    cid = _insert(conn, data_dir, status=None)
    got = store.get_capture(conn, cid)
    assert got["warc_path"] is None
    assert got["note"] == "manual_import: x.html; warc: disk full"


def test_parse_headers_and_status_line():
    assert warc.parse_headers(json.dumps({"A": "1", "b": ["2", "3"]})) == {
        "a": ["1"],
        "b": ["2", "3"],
    }
    assert warc.parse_headers(None) == {}
    assert warc.http_status_line(404) == "404 Not Found"
    assert warc.http_status_line(599) == "599"


def test_record_sha256_matches_body(conn, data_dir):
    cid = _insert(conn, data_dir)
    row = store.get_capture(conn, cid)
    recs = {rid: warc.record_sha256(r) for rid, r in warc.iter_records(data_dir / row["warc_path"])}
    assert recs[row["warc_record_id"]] == row["sha256"]


@pytest.mark.parametrize("at", ["2026-09-24T23:59:59Z", "2026-09-24T00:00:00+02:00"])
def test_warc_path_uses_utc_date(at, data_dir):
    p = warc.warc_path_for("t", at, data_dir)
    expected = "2026-09-24" if at.endswith("Z") else "2026-09-23"
    assert p == data_dir / "warc" / "t" / f"{expected}.warc.gz"
