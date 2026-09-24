"""Evidence provenance API: WARC sync and verify, daily manifests, trusted timestamps,
verification and export bundles. The CLI, the web app and the MCP server call this."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import shutil
import sqlite3
import subprocess
import uuid
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ttw_archiver.core import MIGRATIONS as ARCHIVER_MIGRATIONS

from ttw_core import __version__ as core_version
from ttw_core import paths, store, warc
from ttw_core.fetch import Fetcher, default_fetcher
from ttw_core.timeutil import iso_z, parse_interval, utcnow
from ttw_evidence import __version__, tsa

MIGRATIONS = Path(__file__).parent / "migrations"
STORY_MISSING = "stories are provided by ttw-story; not available yet"
CAPTURE_COLUMNS = [
    "id",
    "tool",
    "requested_url",
    "final_url",
    "status",
    "captured_at",
    "sha256",
    "raw_path",
    "text_path",
    "lang",
    "headers_json",
    "note",
    "warc_path",
    "warc_record_id",
]


# results --------------------------------------------------------------------------


@dataclass
class WarcSyncResult:
    scanned: int = 0
    written: int = 0
    skipped_missing: int = 0
    failed: int = 0
    errors: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class WarcCheck:
    capture_id: int
    warc_path: str
    record_id: str
    result: str  # ok | mismatch | missing
    detail: str = ""


@dataclass
class ManifestResult:
    id: int
    date: str
    path: str  # relative to the data dir
    sha256: str
    lines: int
    changed: bool  # a new manifest file was written
    superseded_path: str | None = None
    missing: list[str] = field(default_factory=list)


@dataclass
class TimestampResult:
    id: int | None
    manifest_id: int
    method: str
    tsa_url: str | None
    token_path: str | None
    timestamp_utc: str | None
    verified: bool
    error: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class VerifyLine:
    kind: str  # file | manifest | timestamp
    path: str
    result: str  # ok | mismatch | missing
    detail: str = ""


@dataclass
class ExportResult:
    path: str
    capture_ids: list[int]
    files: list[str]
    manifest_dates: list[str]
    sha256: str


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


class Evidence:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
        fetcher: Fetcher | None = None,
    ) -> None:
        self.data_dir = Path(data_dir or paths.data_dir())
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [ARCHIVER_MIGRATIONS, MIGRATIONS])
        self._now = now
        self._fetcher = fetcher

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
        return self._fetcher

    def now(self) -> datetime:
        return self._now or utcnow()

    def today(self) -> str:
        return f"{self.now():%Y-%m-%d}"

    def _abs(self, rel: str) -> Path:
        return self.data_dir / rel

    # warc -----------------------------------------------------------------------------

    def warc_sync(self) -> WarcSyncResult:
        """Append a WARC record for every capture without one whose raw file exists."""
        res = WarcSyncResult()
        rows = self.conn.execute(
            "SELECT * FROM captures WHERE warc_record_id IS NULL ORDER BY captured_at, id"
        ).fetchall()
        for row in rows:
            res.scanned += 1
            raw = self._abs(row["raw_path"])
            if not raw.is_file():
                res.skipped_missing += 1
                continue
            try:
                path, rid = warc.append_capture_record(
                    self.data_dir,
                    row["tool"],
                    row["requested_url"],
                    row["final_url"],
                    row["status"],
                    row["headers_json"],
                    raw.read_bytes(),
                    row["captured_at"],
                )
            except Exception as exc:  # noqa: BLE001
                res.failed += 1
                res.errors.append((row["id"], str(exc)))
                continue
            self.conn.execute(
                "UPDATE captures SET warc_path = ?, warc_record_id = ? WHERE id = ?",
                (path, rid, row["id"]),
            )
            res.written += 1
        self.conn.commit()
        return res

    def warc_verify(self, since: str | None = None) -> list[WarcCheck]:
        """Read every referenced WARC record and compare its payload to the captures row."""
        sql = "SELECT * FROM captures WHERE warc_record_id IS NOT NULL"
        args: list[object] = []
        if since:
            cutoff = self.now() - timedelta(seconds=parse_interval(since))
            sql += " AND captured_at >= ?"
            args.append(iso_z(cutoff))
        rows = self.conn.execute(sql + " ORDER BY warc_path, id", args).fetchall()
        by_file: dict[str, list[sqlite3.Row]] = {}
        for r in rows:
            by_file.setdefault(r["warc_path"], []).append(r)
        checks: list[WarcCheck] = []
        for rel, group in by_file.items():
            path = self._abs(rel)
            wanted = {r["warc_record_id"]: r for r in group}
            if not path.is_file():
                checks += [
                    WarcCheck(r["id"], rel, r["warc_record_id"], "missing", "warc file missing")
                    for r in group
                ]
                continue
            seen: dict[str, tuple[str, str | None]] = {}
            try:
                for rid, record in warc.iter_records(path):
                    if rid in wanted:
                        header = record.rec_headers.get_header("WARC-Payload-Digest")
                        seen[rid] = (warc.record_sha256(record), header)
            except Exception as exc:  # noqa: BLE001
                checks += [
                    WarcCheck(r["id"], rel, r["warc_record_id"], "missing", f"unreadable: {exc}")
                    for r in group
                ]
                continue
            for rid, r in wanted.items():
                if rid not in seen:
                    checks.append(WarcCheck(r["id"], rel, rid, "missing", "record not in file"))
                    continue
                digest, header = seen[rid]
                if digest != r["sha256"]:
                    checks.append(
                        WarcCheck(r["id"], rel, rid, "mismatch", f"payload sha256 {digest[:12]}")
                    )
                elif header != "sha256:" + r["sha256"]:
                    checks.append(WarcCheck(r["id"], rel, rid, "mismatch", "digest header"))
                else:
                    checks.append(WarcCheck(r["id"], rel, rid, "ok"))
        checks.sort(key=lambda c: c.capture_id)
        return checks

    # manifests --------------------------------------------------------------------------

    def manifest_dir(self) -> Path:
        return self.data_dir / "manifests"

    def manifest_path(self, date: str) -> Path:
        return self.manifest_dir() / f"{date}.sha256"

    def current_manifest(self, date: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM evidence_manifests WHERE date = ? AND superseded = 0 "
            "ORDER BY id DESC LIMIT 1",
            (date,),
        ).fetchone()

    def files_for_day(self, date: str) -> tuple[list[str], list[str]]:
        """Relative paths of raw, text and WARC files captured on that UTC day."""
        rows = self.conn.execute(
            "SELECT raw_path, text_path, warc_path FROM captures "
            "WHERE substr(captured_at,1,10) = ?",
            (date,),
        ).fetchall()
        rels: set[str] = set()
        for r in rows:
            for key in ("raw_path", "text_path", "warc_path"):
                if r[key]:
                    rels.add(r[key])
        for p in (self.data_dir / "warc").glob(f"*/{date}.warc.gz"):
            rels.add(str(p.relative_to(self.data_dir)))
        present = sorted(p for p in rels if self._abs(p).is_file())
        missing = sorted(p for p in rels if not self._abs(p).is_file())
        return present, missing

    @staticmethod
    def parse_manifest(text: str) -> tuple[list[str], list[tuple[str, str]]]:
        """Split a manifest into (comment lines, [(sha256, path), ...])."""
        comments, entries = [], []
        for line in text.splitlines():
            if not line.strip():
                continue
            if line.startswith("#"):
                comments.append(line)
                continue
            digest, _, rel = line.partition("  ")
            entries.append((digest.strip(), rel.strip()))
        return comments, entries

    def manifest(self, date: str | None = None) -> ManifestResult:
        """Write data/manifests/<date>.sha256 for the day's files. Idempotent; supersedes."""
        date = date or self.today()
        present, missing = self.files_for_day(date)
        body = [f"{sha256_file(self._abs(rel))}  {rel}" for rel in present]
        now = self.now()
        header = (
            f"# ttw-toolkit {core_version} evidence manifest for {date}; "
            f"generated {iso_z(now)}; {len(body)} files; paths relative to the data directory"
        )
        content = "\n".join([header, *body]) + "\n"
        existing = self.current_manifest(date)
        path = self.manifest_path(date)
        superseded_path: str | None = None
        if existing is not None and self._abs(existing["path"]).is_file():
            _, old_entries = self.parse_manifest(
                self._abs(existing["path"]).read_text(encoding="utf-8")
            )
            if [f"{d}  {p}" for d, p in old_entries] == body:
                return ManifestResult(
                    existing["id"],
                    date,
                    existing["path"],
                    existing["sha256"],
                    len(body),
                    False,
                    missing=missing,
                )
            superseded_path = self._supersede(existing, now)
        elif existing is not None:
            self.conn.execute(
                "UPDATE evidence_manifests SET superseded = 1 WHERE id = ?", (existing["id"],)
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        rel = str(path.relative_to(self.data_dir))
        digest = sha256_file(path)
        cur = self.conn.execute(
            "INSERT INTO evidence_manifests(date, path, sha256, generated_at, superseded) "
            "VALUES (?,?,?,?,0)",
            (date, rel, digest, iso_z(now)),
        )
        self.conn.commit()
        return ManifestResult(
            int(cur.lastrowid), date, rel, digest, len(body), True, superseded_path, missing
        )

    def _supersede(self, row: sqlite3.Row, now: datetime) -> str:
        """Rename the old manifest and its tokens with a .superseded-<time> suffix."""
        suffix = f".superseded-{now:%Y%m%dT%H%M%SZ}"
        old = self._abs(row["path"])
        new = old.with_name(old.name + suffix)
        old.rename(new)
        new_rel = str(new.relative_to(self.data_dir))
        self.conn.execute(
            "UPDATE evidence_manifests SET superseded = 1, path = ? WHERE id = ?",
            (new_rel, row["id"]),
        )
        for ts in self.conn.execute(
            "SELECT id, token_path FROM evidence_timestamps WHERE manifest_id = ?", (row["id"],)
        ).fetchall():
            if not ts["token_path"]:
                continue
            tok = self._abs(ts["token_path"])
            if tok.is_file():
                ext = tok.name[len(old.name) :]
                moved = old.with_name(old.name + suffix + ext)
                tok.rename(moved)
                self.conn.execute(
                    "UPDATE evidence_timestamps SET token_path = ? WHERE id = ?",
                    (str(moved.relative_to(self.data_dir)), ts["id"]),
                )
        for ext in (".tsq", ".ots"):
            side = old.with_name(old.name + ext)
            if side.is_file():
                side.rename(old.with_name(old.name + suffix + ext))
        return new_rel

    def manifests(self, date: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM evidence_manifests"
        args: tuple = ()
        if date:
            sql += " WHERE date = ?"
            args = (date,)
        return self.conn.execute(sql + " ORDER BY date, id", args).fetchall()

    # timestamps -------------------------------------------------------------------------

    def timestamps(self, manifest_id: int | None = None) -> list[sqlite3.Row]:
        sql = """SELECT t.*, m.date, m.path AS manifest_path FROM evidence_timestamps t
                 JOIN evidence_manifests m ON m.id = t.manifest_id"""
        args: tuple = ()
        if manifest_id is not None:
            sql += " WHERE t.manifest_id = ?"
            args = (manifest_id,)
        return self.conn.execute(sql + " ORDER BY t.id", args).fetchall()

    def _record_timestamp(self, r: TimestampResult) -> TimestampResult:
        cur = self.conn.execute(
            """INSERT INTO evidence_timestamps(manifest_id, method, tsa_url, token_path,
                                               timestamp_utc, verified, error, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                r.manifest_id,
                r.method,
                r.tsa_url,
                r.token_path,
                r.timestamp_utc,
                r.verified,
                r.error,
                iso_z(self.now()),
            ),
        )
        self.conn.commit()
        r.id = int(cur.lastrowid)
        return r

    def _require_manifest(self, date: str) -> tuple[sqlite3.Row, Path, str]:
        row = self.current_manifest(date)
        if row is None:
            raise LookupError(f"no manifest for {date}; run 'ttw-evidence manifest --date {date}'")
        path = self._abs(row["path"])
        if not path.is_file():
            raise LookupError(f"manifest file missing: {row['path']}")
        digest = sha256_file(path)
        if digest != row["sha256"]:
            raise RuntimeError(
                f"manifest {row['path']} changed on disk since it was generated "
                f"(recorded {row['sha256'][:12]}, now {digest[:12]}); regenerate it"
            )
        return row, path, digest

    def timestamp(
        self,
        date: str | None = None,
        tsa_url: str | None = None,
        nonce: int | None = None,
        ots: bool = True,
    ) -> list[TimestampResult]:
        """Obtain trusted timestamps for the day's manifest (RFC 3161, plus ots if present).

        Idempotent: a manifest that already has a verified token of a method is not
        stamped again with that method. Failures are recorded as rows with verified = 0.
        """
        date = date or self.today()
        row, path, digest_hex = self._require_manifest(date)
        results = [self._rfc3161(row, path, digest_hex, tsa_url, nonce)]
        if ots and shutil.which("ots"):
            results.append(self._opentimestamps(row, path))
        return results

    def _rfc3161(
        self,
        row: sqlite3.Row,
        path: Path,
        digest_hex: str,
        tsa_url: str | None,
        nonce: int | None,
    ) -> TimestampResult:
        url = tsa_url or tsa.tsa_url()
        done = self.conn.execute(
            "SELECT * FROM evidence_timestamps WHERE manifest_id = ? AND method = 'rfc3161' "
            "AND verified = 1 ORDER BY id DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        if done is not None:
            return TimestampResult(
                done["id"],
                row["id"],
                "rfc3161",
                done["tsa_url"],
                done["token_path"],
                done["timestamp_utc"],
                True,
                notes=["already timestamped"],
            )
        digest = bytes.fromhex(digest_hex)
        nonce = tsa.new_nonce() if nonce is None else nonce
        request = tsa.build_request(digest, nonce)
        tsq_path = path.with_name(path.name + ".tsq")
        tsq_path.write_bytes(request)
        result = self.fetcher.post(
            url, content=request, headers={"Content-Type": "application/timestamp-query"}
        )
        res = TimestampResult(None, row["id"], "rfc3161", url, None, None, False)
        if result.status is None:
            res.error = f"network: {result.error or result.reason}"
            return self._record_timestamp(res)
        if result.status >= 400 or not result.body:
            res.error = f"HTTP {result.status} from TSA"
            return self._record_timestamp(res)
        try:
            parsed = tsa.parse_response(result.body)
        except Exception as exc:  # noqa: BLE001
            res.error = f"unparseable TSA response: {exc}"
            return self._record_timestamp(res)
        if parsed.token is None:
            res.error = f"TSA {parsed.status_text}: {parsed.failure}"
            return self._record_timestamp(res)
        tsr_path = path.with_name(path.name + ".tsr")
        tsr_path.write_bytes(result.body)
        res.token_path = str(tsr_path.relative_to(self.data_dir))
        signer, notes = tsa.ensure_certificates(self.fetcher, self.manifest_dir() / "tsa", url)
        res.notes = notes
        cert = signer.read_bytes() if signer else None
        if cert is None:
            res.notes.append("verified against the certificate embedded in the token only")
        try:
            when = tsa.verify_token(parsed.token, digest, cert, nonce)
        except Exception as exc:  # noqa: BLE001
            res.error = f"token failed verification: {exc}"
            res.timestamp_utc = tsa.token_time(parsed.token)
            return self._record_timestamp(res)
        res.timestamp_utc = iso_z(when)
        res.verified = True
        return self._record_timestamp(res)

    def _opentimestamps(self, row: sqlite3.Row, path: Path) -> TimestampResult:
        ots_path = path.with_name(path.name + ".ots")
        res = TimestampResult(
            None,
            row["id"],
            "opentimestamps",
            None,
            str(ots_path.relative_to(self.data_dir)),
            None,
            False,
        )
        if ots_path.is_file():
            res.notes.append("already stamped")
            return res
        try:
            proc = subprocess.run(
                ["ots", "stamp", str(path)], capture_output=True, text=True, timeout=120
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            res.error = f"ots: {exc}"
            return self._record_timestamp(res)
        if proc.returncode != 0 or not ots_path.is_file():
            res.error = f"ots stamp failed: {(proc.stderr or proc.stdout).strip()[:300]}"
            return self._record_timestamp(res)
        res.notes.append("pending Bitcoin attestation; upgrade later with 'ots upgrade'")
        return self._record_timestamp(res)

    # verify -----------------------------------------------------------------------------

    def verify(self, date: str | None = None) -> list[VerifyLine]:
        """Recompute every manifest hash and check the RFC 3161 token against the manifest."""
        date = date or self.today()
        row = self.current_manifest(date)
        if row is None:
            raise LookupError(f"no manifest for {date}")
        lines: list[VerifyLine] = []
        mpath = self._abs(row["path"])
        if not mpath.is_file():
            return [VerifyLine("manifest", row["path"], "missing")]
        _, entries = self.parse_manifest(mpath.read_text(encoding="utf-8"))
        for digest, rel in entries:
            p = self._abs(rel)
            if not p.is_file():
                lines.append(VerifyLine("file", rel, "missing"))
            elif sha256_file(p) != digest:
                lines.append(VerifyLine("file", rel, "mismatch", "sha256 differs"))
            else:
                lines.append(VerifyLine("file", rel, "ok"))
        mdigest = sha256_file(mpath)
        if mdigest != row["sha256"]:
            lines.append(VerifyLine("manifest", row["path"], "mismatch", "manifest file changed"))
        else:
            lines.append(VerifyLine("manifest", row["path"], "ok"))
        signer = self.manifest_dir() / "tsa" / "tsa.crt"
        cert = signer.read_bytes() if signer.is_file() else None
        for ts in self.timestamps(row["id"]):
            if not ts["token_path"]:
                lines.append(
                    VerifyLine("timestamp", ts["method"], "missing", ts["error"] or "no token")
                )
                continue
            tpath = self._abs(ts["token_path"])
            if not tpath.is_file():
                lines.append(VerifyLine("timestamp", ts["token_path"], "missing"))
                continue
            if ts["method"] != "rfc3161":
                lines.append(
                    VerifyLine(
                        "timestamp", ts["token_path"], "ok", "present; check with 'ots verify'"
                    )
                )
                continue
            try:
                token = tsa.token_from_tsr(tpath.read_bytes())
                when = tsa.verify_token(token, bytes.fromhex(mdigest), cert)
            except Exception as exc:  # noqa: BLE001
                lines.append(VerifyLine("timestamp", ts["token_path"], "mismatch", str(exc)))
                continue
            detail = f"{iso_z(when)} by {ts['tsa_url']}"
            if cert is None:
                detail += " (embedded certificate only)"
            if not ts["verified"]:
                # stored earlier as unverified (for example before EC signatures were
                # supported); the token checks out now, so the row says so
                self.conn.execute(
                    "UPDATE evidence_timestamps SET verified = 1, error = NULL, "
                    "timestamp_utc = ? WHERE id = ?",
                    (iso_z(when), ts["id"]),
                )
                self.conn.commit()
                detail += "; row marked verified"
            lines.append(VerifyLine("timestamp", ts["token_path"], "ok", detail))
        return lines

    # export -----------------------------------------------------------------------------

    def select_captures(
        self,
        url: str | int | None = None,
        tool: str | None = None,
        since: str | None = None,
        capture_ids: list[int] | None = None,
        story: str | None = None,
    ) -> list[sqlite3.Row]:
        ids: set[int] = set(capture_ids or [])
        if url is not None:
            ids |= self._captures_for_tracked(url)
        if tool is not None:
            sql = "SELECT id FROM captures WHERE tool = ?"
            args: list[object] = [tool]
            if since:
                sql += " AND captured_at >= ?"
                args.append(iso_z(self.now() - timedelta(seconds=parse_interval(since))))
            ids |= {r[0] for r in self.conn.execute(sql, args)}
        if story is not None:
            ids |= self._captures_for_story(story)
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        return self.conn.execute(
            f"SELECT * FROM captures WHERE id IN ({marks}) ORDER BY id", sorted(ids)
        ).fetchall()

    def _captures_for_tracked(self, ref: str | int) -> set[int]:
        if isinstance(ref, int) or str(ref).isdigit():
            row = self.conn.execute(
                "SELECT id FROM tracked_urls WHERE id = ?", (int(ref),)
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT id FROM tracked_urls WHERE url = ?", (str(ref),)
            ).fetchone()
        if row is None:
            raise LookupError(f"not a tracked URL: {ref}")
        return {
            r[0]
            for r in self.conn.execute(
                "SELECT capture_id FROM archiver_captures WHERE tracked_id = ?", (row[0],)
            )
        }

    def _captures_for_story(self, slug: str) -> set[int]:
        if not (_table_exists(self.conn, "stories") and _table_exists(self.conn, "story_links")):
            raise LookupError(STORY_MISSING)
        story = self.conn.execute("SELECT id FROM stories WHERE slug = ?", (slug,)).fetchone()
        if story is None:
            raise LookupError(f"no story with slug {slug!r}")
        ids: set[int] = set()
        for link in self.conn.execute(
            "SELECT kind, ref FROM story_links WHERE story_id = ? AND kind IN "
            "('capture', 'tracked_url')",
            (story[0],),
        ):
            if link["kind"] == "capture":
                ids.add(int(link["ref"]))
            else:
                ids |= self._captures_for_tracked(link["ref"])
        return ids

    def export(
        self,
        out: Path | str,
        url: str | int | None = None,
        tool: str | None = None,
        since: str | None = None,
        capture_ids: list[int] | None = None,
        story: str | None = None,
    ) -> ExportResult:
        """Write a zip bundle of the selected captures with their WARC records and proofs."""
        rows = self.select_captures(url, tool, since, capture_ids, story)
        if not rows:
            raise LookupError("no captures selected")
        now = self.now()
        files: dict[str, bytes] = {}
        for r in rows:
            for key in ("raw_path", "text_path"):
                rel = r[key]
                if rel and self._abs(rel).is_file() and rel not in files:
                    files[rel] = self._abs(rel).read_bytes()
        files["bundle.warc.gz"] = self._bundle_warc(rows)
        files["captures.csv"] = self._captures_csv(rows)
        dates = sorted({r["captured_at"][:10] for r in rows})
        proof_dates: list[str] = []
        for date in dates:
            m = self.current_manifest(date)
            if m is None or not self._abs(m["path"]).is_file():
                continue
            proof_dates.append(date)
            mpath = self._abs(m["path"])
            files[f"manifests/{mpath.name}"] = mpath.read_bytes()
            for ext in (".tsq", ".tsr", ".ots"):
                side = mpath.with_name(mpath.name + ext)
                if side.is_file():
                    files[f"manifests/{side.name}"] = side.read_bytes()
        for cert in sorted((self.manifest_dir() / "tsa").glob("*")):
            if cert.is_file():
                files[f"manifests/tsa/{cert.name}"] = cert.read_bytes()
        files["README.md"] = self._bundle_readme(rows, proof_dates, now).encode("utf-8")
        manifest_lines = [
            f"{hashlib.sha256(files[name]).hexdigest()}  {name}" for name in sorted(files)
        ]
        files["manifest.sha256"] = ("\n".join(manifest_lines) + "\n").encode("utf-8")
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        stamp = (now.year, now.month, now.day, now.hour, now.minute, now.second)
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(files):
                info = zipfile.ZipInfo(name, date_time=stamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, files[name])
        return ExportResult(
            str(out), [r["id"] for r in rows], sorted(files), proof_dates, sha256_file(out)
        )

    def _bundle_warc(self, rows: list[sqlite3.Row]) -> bytes:
        from warcio.warcwriter import WARCWriter

        buf = io.BytesIO()
        writer = WARCWriter(buf, gzip=True)
        info = writer.create_warcinfo_record(
            "bundle.warc.gz",
            {
                "software": f"ttw-toolkit/{core_version} ttw-evidence/{__version__}",
                "description": "records copied from the toolkit's daily WARC files; "
                "payloads are stored decoded (see WARC-X-TTW-Note)",
            },
        )
        # deterministic bundle: the warcinfo id derives from the capture ids, its date is now()
        ids = ",".join(str(r["id"]) for r in rows)
        info.rec_headers.replace_header(
            "WARC-Record-ID", f"<urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'ttw-evidence:' + ids)}>"
        )
        info.rec_headers.replace_header("WARC-Date", self.now().strftime("%Y-%m-%dT%H:%M:%SZ"))
        writer.write_record(info)
        wanted: dict[str, set[str]] = {}
        for r in rows:
            if r["warc_path"] and r["warc_record_id"]:
                wanted.setdefault(r["warc_path"], set()).add(r["warc_record_id"])
        for rel in sorted(wanted):
            path = self._abs(rel)
            if not path.is_file():
                continue
            for rid, record in warc.iter_records(path):
                if rid in wanted[rel]:
                    record.rec_headers.remove_header("WARC-Block-Digest")
                    writer.write_record(record)
        return buf.getvalue()

    @staticmethod
    def _captures_csv(rows: list[sqlite3.Row]) -> bytes:
        out = io.StringIO()
        w = csv.writer(out, lineterminator="\n")
        w.writerow(CAPTURE_COLUMNS)
        for r in rows:
            w.writerow([r[c] if c in r.keys() else "" for c in CAPTURE_COLUMNS])
        return out.getvalue().encode("utf-8")

    def _bundle_readme(self, rows: list[sqlite3.Row], dates: list[str], now: datetime) -> str:
        lines = [
            "# Evidence bundle",
            "",
            f"- Generated: {iso_z(now)} (UTC) by ttw-toolkit {core_version}, "
            f"ttw-evidence {__version__}",
            f"- Captures: {len(rows)} (ids {', '.join(str(r['id']) for r in rows)})",
            f"- Daily manifests with proofs: {', '.join(dates) if dates else '(none)'}",
            "",
            "## Contents",
            "",
            "- `raw/<tool>/<yyyy>/<mm>/<dd>/<sha256>.<ext>`: the body of each capture exactly as",
            "  stored at capture time (HTTP body after transport decoding). Never modified.",
            "- `text/...`: the plain-text extraction of each raw file, where one was made.",
            "- `bundle.warc.gz`: one WARC record per capture, copied from the toolkit's daily",
            "  WARC files. Response records carry the reconstructed HTTP status line and headers;",
            "  content-encoding and transfer-encoding were dropped because the body is stored",
            "  decoded, which the header `WARC-X-TTW-Note: body stored decoded` states on every",
            "  record. `WARC-Payload-Digest` is `sha256:<hex>` of the body and equals the",
            "  `sha256` column in captures.csv.",
            "- `captures.csv`: the database rows for the selected captures (tool, requested and",
            "  final URL, HTTP status, capture time in UTC, sha256, paths, headers as JSON, note,",
            "  WARC path and record id).",
            "- `manifest.sha256`: SHA-256 of every file in this bundle, `sha256sum` format.",
            "- `manifests/<date>.sha256`: the toolkit's daily manifest for each capture day that",
            "  had one, listing every raw, text and WARC file of that day. The raw and text files",
            "  in this bundle appear in it under the same paths. The daily WARC file it lists is",
            "  not included (bundle.warc.gz holds the extracted records instead).",
            "- `manifests/<date>.sha256.tsq` and `.tsr`: the RFC 3161 request and the timestamp",
            "  authority's response for the SHA-256 of that manifest file.",
            "- `manifests/<date>.sha256.ots`: an OpenTimestamps proof, when one was made.",
            "- `manifests/tsa/tsa.crt`, `cacert.pem`: the TSA signer certificate and its CA.",
            "",
            "## How to verify",
            "",
            "```bash",
            "unzip bundle.zip -d bundle && cd bundle",
            "sha256sum -c manifest.sha256                     # every file in the bundle",
            "grep -F raw/ manifests/<date>.sha256 | sha256sum -c --ignore-missing",
            "openssl ts -verify -in manifests/<date>.sha256.tsr \\",
            "  -data manifests/<date>.sha256 -CAfile manifests/tsa/cacert.pem \\",
            "  -untrusted manifests/tsa/tsa.crt                # the trusted timestamp",
            "openssl ts -reply -in manifests/<date>.sha256.tsr -text | grep 'Time stamp'",
            "```",
            "",
            "The chain is: the timestamp proves the manifest existed at that time; the manifest",
            "lists the raw file's SHA-256; the raw file's SHA-256 matches; the WARC record's",
            "payload digest is the same hash. A body that was changed after the timestamp fails",
            "at the second step.",
            "",
            "WARC records can be listed with `warcio index bundle.warc.gz` or replayed with",
            "pywb; bodies are decoded, so a strict replay of transfer encodings is not possible.",
        ]
        return "\n".join(lines) + "\n"


def as_dict(obj) -> dict:
    """dataclass or sqlite3.Row to a plain dict (for JSON output)."""
    if isinstance(obj, sqlite3.Row):
        return dict(obj)
    return asdict(obj)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
