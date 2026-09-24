"""MCP tool functions for the evidence provenance layer (registered from server.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from ttw_core import paths, store
from ttw_core.report import slugify
from ttw_core.timeutil import parse_interval


def _ev():
    from ttw_evidence.core import Evidence

    conn = store.connect(paths.data_dir() / "ttw.db")
    store.migrate(conn)
    return Evidence(conn=conn, data_dir=paths.data_dir())


def _fmt(obj) -> str:
    if hasattr(obj, "__dataclass_fields__"):
        return "\n".join(f"- {k}: {getattr(obj, k)}" for k in obj.__dataclass_fields__)
    return str(obj)


def evidence_warc_sync() -> str:
    return "WARC backfill:\n" + _fmt(_ev().warc_sync())


def evidence_warc_verify(since: str = "7d") -> str:
    checks = _ev().warc_verify(since=since)
    bad = [c for c in checks if c.result != "ok"]
    out = [f"{len(checks)} WARC records checked, {len(bad)} not ok."]
    out += [f"- {c.result} capture {c.capture_id}: {c.detail}" for c in bad[:50]]
    return "\n".join(out)


def evidence_manifest(date: str | None = None) -> str:
    return "Manifest:\n" + _fmt(_ev().manifest(date=date or None))


def evidence_timestamp(date: str | None = None) -> str:
    results = _ev().timestamp(date=date or None)
    if not results:
        return "No timestamp obtained (no manifest for that day?)."
    return "Trusted timestamps:\n" + "\n\n".join(_fmt(t) for t in results)


def evidence_verify(date: str | None = None) -> str:
    lines = _ev().verify(date=date or None)
    bad = [x for x in lines if x.result != "ok"]
    out = [f"{len(lines)} checks, {len(bad)} not ok."]
    out += [f"- {x.result} {x.kind} {x.path}: {x.detail}" for x in bad[:100]]
    return "\n".join(out)


def evidence_export(
    url: str | None = None,
    tool: str | None = None,
    since: str | None = None,
    story: str | None = None,
) -> str:
    kwargs = {}
    if url:
        kwargs["url"] = url
    if tool:
        kwargs["tool"] = tool
    if since:
        parse_interval(since)
        kwargs["since"] = since
    if story:
        kwargs["story"] = story
    if not kwargs:
        return "Give a tracked url (or archiver id), a tool with a window, or a story slug."
    out_dir = paths.data_dir() / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    label = slugify(url or story or tool or "bundle")
    result = _ev().export(out=out_dir / f"ttw-evidence_{label}_{stamp}.zip", **kwargs)
    path = Path(result.path)
    return (
        f"Bundle written to {path} ({path.stat().st_size} bytes), {len(result.capture_ids)} captures, "
        f"{len(result.files)} files, sha256 {result.sha256}."
    )


def evidence_status() -> str:
    ev = _ev()
    ms = ev.manifests()
    ts = ev.timestamps()
    lines = [f"{len(ms)} manifests, {len(ts)} timestamps."]
    for m in ms[-7:]:
        state = "superseded" if m["superseded"] else "current"
        lines.append(f"- {m['date']}: {m['path']} ({state})")
    for t in ts[-7:]:
        lines.append(
            f"- timestamp {t['method']} for manifest {t['manifest_id']}: {t['timestamp_utc'] or 'pending'}, verified={'yes' if t['verified'] else 'no'}"
        )
    return "\n".join(lines)


EVIDENCE_TOOLS = [
    (
        evidence_status,
        "Evidence provenance status: daily manifests and trusted timestamps recorded so far.",
    ),
    (evidence_warc_sync, "Backfill WARC records for captures that lack one."),
    (
        evidence_warc_verify,
        "Check WARC payload digests against the stored capture hashes for a window like 7d.",
    ),
    (
        evidence_manifest,
        "Generate the sha256 manifest of a day's evidence files (default today, UTC).",
    ),
    (evidence_timestamp, "Obtain an RFC 3161 trusted timestamp for a day's manifest."),
    (evidence_verify, "Recompute a day's manifest hashes and verify its timestamp token."),
    (
        evidence_export,
        "Export a verifiable zip bundle of evidence for a tracked URL, a tool and window, or a story.",
    ),
]
