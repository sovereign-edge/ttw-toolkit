"""Append one WARC record per capture to data/warc/<tool>/<yyyy-mm-dd>.warc.gz.

What these WARC files are and are not
- Each record carries the capture's body exactly as stored in data/raw, which is the
  HTTP body after transport decoding (gzip, chunking). It is not the wire bytes.
  content-encoding and transfer-encoding are therefore dropped from the reconstructed
  HTTP headers, content-length is set to the stored length, and every record carries
  WARC-X-TTW-Note: body stored decoded so a replay tool is not misled.
- WARC-Payload-Digest is sha256:<hex> of the body, the same value as captures.sha256.
- Captures without an HTTP status (manual imports, fixtures) become resource records.
- Every gzip member holds one record, so appending to an existing file is valid.
- One warcinfo record opens each new file.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from http import HTTPStatus
from io import BytesIO
from pathlib import Path

from ttw_core import __version__, paths
from ttw_core.timeutil import parse_dt

DROPPED_HEADERS = {"content-encoding", "transfer-encoding", "content-length"}
NOTE_HEADER = "WARC-X-TTW-Note"
NOTE_VALUE = "body stored decoded"
SOFTWARE = f"ttw-toolkit/{__version__}"


def warc_path_for(tool: str, captured_at: str, data_dir: Path | None = None) -> Path:
    """data/warc/<tool>/<yyyy-mm-dd>.warc.gz, dated by the capture time (UTC)."""
    base = data_dir or paths.data_dir()
    dt = parse_dt(captured_at)
    if dt is None:
        raise ValueError(f"captured_at not parseable: {captured_at!r}")
    return base / "warc" / tool / f"{dt:%Y-%m-%d}.warc.gz"


def payload_digest(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


def parse_headers(headers: str | dict | None) -> dict[str, list[str]]:
    """Accept the stored headers_json string or a dict of name -> list of values."""
    if not headers:
        return {}
    if isinstance(headers, str):
        headers = json.loads(headers)
    out: dict[str, list[str]] = {}
    for k, v in dict(headers).items():
        values = v if isinstance(v, list | tuple) else [v]
        out[str(k).lower()] = [str(x) for x in values]
    return out


def http_status_line(status: int) -> str:
    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        phrase = ""
    return f"{status} {phrase}".rstrip()


def _http_headers(status: int, headers: dict[str, list[str]], body_len: int):
    from warcio.statusandheaders import StatusAndHeaders

    pairs: list[tuple[str, str]] = []
    for name in sorted(headers):
        if name in DROPPED_HEADERS:
            continue
        for value in headers[name]:
            pairs.append((name, value))
    pairs.append(("content-length", str(body_len)))
    return StatusAndHeaders(http_status_line(status), pairs, protocol="HTTP/1.1")


def append_capture_record(
    data_dir: Path,
    tool: str,
    requested_url: str,
    final_url: str,
    status: int | None,
    headers: dict[str, list[str]] | str | None,
    body: bytes,
    captured_at: str,
) -> tuple[str, str]:
    """Append a response (or resource) record; return (warc_path relative, record id).

    The record id is the bare urn:uuid value (no angle brackets).
    """
    from warcio.warcwriter import WARCWriter

    data_dir = Path(data_dir)
    path = warc_path_for(tool, captured_at, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    dt = parse_dt(captured_at)
    warc_date = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    warc_headers = {
        "WARC-Date": warc_date,
        "WARC-Payload-Digest": payload_digest(body),
        NOTE_HEADER: NOTE_VALUE,
    }
    if requested_url and requested_url != final_url:
        warc_headers["WARC-X-TTW-Requested-URI"] = requested_url
    uri = final_url or requested_url
    with open(path, "ab") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            writer = WARCWriter(fh, gzip=True)
            if fh.tell() == 0:
                info = writer.create_warcinfo_record(
                    path.name,
                    {
                        "software": SOFTWARE,
                        "format": "WARC File Format 1.0",
                        "description": (
                            f"ttw-toolkit captures for tool {tool}; payloads are stored "
                            "decoded (see WARC-X-TTW-Note on each record)"
                        ),
                    },
                )
                writer.write_record(info)
            if status is not None:
                record = writer.create_warc_record(
                    uri,
                    "response",
                    payload=BytesIO(body),
                    length=len(body),
                    http_headers=_http_headers(status, parse_headers(headers), len(body)),
                    warc_headers_dict=warc_headers,
                )
            else:
                record = writer.create_warc_record(
                    uri,
                    "resource",
                    payload=BytesIO(body),
                    length=len(body),
                    warc_content_type="application/octet-stream",
                    warc_headers_dict=warc_headers,
                )
            writer.write_record(record)
            fh.flush()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    record_id = record.rec_headers.get_header("WARC-Record-ID").strip("<>")
    return str(path.relative_to(data_dir)), record_id


def iter_records(path: Path):
    """Yield (record_id without brackets, record) for every record in a WARC file."""
    from warcio.archiveiterator import ArchiveIterator

    with open(path, "rb") as fh:
        for record in ArchiveIterator(fh):
            rid = (record.rec_headers.get_header("WARC-Record-ID") or "").strip("<>")
            yield rid, record


def record_sha256(record) -> str:
    """SHA-256 hex of a record's payload (the HTTP body for response records)."""
    h = hashlib.sha256()
    stream = record.content_stream()
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        h.update(chunk)
    return h.hexdigest()
