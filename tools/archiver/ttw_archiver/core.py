"""Archiver Python API. The CLI and other tools (official-watch) call this, never a subprocess."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from ttw_archiver import TOOL
from ttw_archiver import wayback as wb
from ttw_archiver.textdiff import CHANGE_THRESHOLD, compare
from ttw_core import extract, paths, report, store
from ttw_core.browser import BrowserFetcher, RenderResult
from ttw_core.browser import availability as browser_availability
from ttw_core.fetch import Fetcher, FetchResult, default_fetcher
from ttw_core.timeutil import is_due, iso_z, normalise, now_iso, parse_interval, utcnow

MIGRATIONS = Path(__file__).parent / "migrations"

MANUAL_IMPORT_HINT = (
    "Manual capture: open the page in a browser, save it as HTML (complete page), then run\n"
    "  ttw-archive import <saved.html> --url {url}"
)
BROWSER_HINT = (
    "Thin text ({chars} chars): the page may render client-side. A headless browser capture "
    "stores the rendered DOM and a screenshot:\n  ttw-archive capture {ref} --browser"
)
# archiver_captures.kind values that carry the page as served or rendered (not a refusal,
# an error, or the screenshot that accompanies a browser capture).
FETCH_KINDS = ("fetch", "browser")
THIN_TEXT_CHARS = 200


@dataclass
class CaptureOutcome:
    tracked_id: int
    url: str
    capture_id: int
    kind: str  # fetch | refusal | error | manual_import
    status: int | None
    sha256: str
    note: str | None
    diff_id: int | None = None
    changed: bool | None = None
    instruction: str | None = None
    text_chars: int | None = None
    screenshot_capture_id: int | None = None

    @property
    def blocked(self) -> bool:
        return self.kind == "refusal"

    @property
    def fetched(self) -> bool:
        """True for a capture that holds the page (plain fetch or browser render)."""
        return self.kind in FETCH_KINDS


class Archiver:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        fetcher: Fetcher | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
        sleep: Callable[[float], None] = time.sleep,
        browser: BrowserFetcher | None = None,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._fetcher = fetcher
        self._browser = browser
        self._now = now
        self._sleep = sleep  # SPN2 job polling waits go through this (tests pass a no-op)

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
        return self._fetcher

    @property
    def browser(self) -> BrowserFetcher:
        """The headless browser, sharing the fetcher's robots cache and rate limiter."""
        if self._browser is None:
            self._browser = BrowserFetcher(fetcher=self.fetcher, now=self.now)
        return self._browser

    def now(self) -> datetime:
        return self._now or utcnow()

    # tracked urls ---------------------------------------------------------------

    def resolve(self, ref: str | int) -> sqlite3.Row | None:
        """Find a tracked URL by numeric id or exact URL."""
        if isinstance(ref, int) or str(ref).isdigit():
            return self.conn.execute(
                "SELECT * FROM tracked_urls WHERE id = ?", (int(ref),)
            ).fetchone()
        return self.conn.execute("SELECT * FROM tracked_urls WHERE url = ?", (str(ref),)).fetchone()

    def require(self, ref: str | int) -> sqlite3.Row:
        row = self.resolve(ref)
        if row is None:
            raise LookupError(f"not tracked: {ref}. Use 'ttw-archive add <url>' first.")
        return row

    def track(
        self,
        url: str,
        label: str | None = None,
        every: str | int | None = None,
        browser: bool | None = None,
    ) -> sqlite3.Row:
        """Insert or update a tracked URL. Idempotent on URL. browser=True makes every
        capture of it a headless browser render (for client-side sites); None leaves the
        setting as it is."""
        interval = parse_interval(every) if isinstance(every, str) else every
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            raise ValueError(f"only http and https addresses can be tracked: {url!r}")
        existing = self.resolve(url)
        if existing is None:
            self.conn.execute(
                "INSERT INTO tracked_urls(url, label, interval_seconds, created_at, browser) "
                "VALUES (?,?,?,?,?)",
                (url, label, interval, iso_z(self.now()), int(bool(browser))),
            )
        else:
            if label is not None:
                self.conn.execute(
                    "UPDATE tracked_urls SET label = ? WHERE id = ?", (label, existing["id"])
                )
            if interval is not None:
                self.conn.execute(
                    "UPDATE tracked_urls SET interval_seconds = ? WHERE id = ?",
                    (interval, existing["id"]),
                )
            if browser is not None:
                self.conn.execute(
                    "UPDATE tracked_urls SET browser = ? WHERE id = ?",
                    (int(browser), existing["id"]),
                )
        self.conn.commit()
        return self.resolve(url)

    def add(
        self,
        url: str,
        label: str | None = None,
        every: str | None = None,
        browser: bool = False,
    ) -> tuple[sqlite3.Row, CaptureOutcome, wb.Snapshot | None]:
        """Register (idempotent), capture now, record the earliest existing Wayback snapshot.
        browser=True renders in a headless browser now and on every scheduled capture."""
        tracked = self.track(url, label, every, browser=True if browser else None)
        outcome = self.capture(tracked, browser=browser or None)
        earliest = self.wayback_earliest(tracked)
        return tracked, outcome, earliest

    def list_tracked(self, changed_only: bool = False) -> list[sqlite3.Row]:
        sql = """
            SELECT t.*,
                   (SELECT COUNT(*) FROM archiver_captures ac
                     WHERE ac.tracked_id = t.id AND ac.kind != 'screenshot') AS n_captures,
                   (SELECT COUNT(*) FROM text_diffs d
                     WHERE d.tracked_id = t.id AND d.changed = 1) AS n_changed,
                   (SELECT c.status FROM archiver_captures ac
                     JOIN captures c ON c.id = ac.capture_id
                     WHERE ac.tracked_id = t.id AND ac.kind != 'screenshot'
                     ORDER BY c.id DESC LIMIT 1) AS last_status,
                   (SELECT ac.kind FROM archiver_captures ac
                     WHERE ac.tracked_id = t.id AND ac.kind != 'screenshot'
                     ORDER BY ac.capture_id DESC LIMIT 1) AS last_kind
            FROM tracked_urls t ORDER BY t.id
        """
        rows = self.conn.execute(sql).fetchall()
        if changed_only:
            rows = [r for r in rows if r["n_changed"]]
        return rows

    def due(self, now: datetime | None = None) -> list[sqlite3.Row]:
        now = now or self.now()
        return [
            r
            for r in self.conn.execute("SELECT * FROM tracked_urls ORDER BY id")
            if is_due(r["last_capture_at"], r["interval_seconds"], now)
        ]

    def run(self, now: datetime | None = None) -> list[CaptureOutcome]:
        return [self.capture(t) for t in self.due(now)]

    # captures ---------------------------------------------------------------------

    def captures_for(self, tracked_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT c.*, ac.kind, ac.parent_capture_id FROM captures c
               JOIN archiver_captures ac ON ac.capture_id = c.id
               WHERE ac.tracked_id = ? ORDER BY c.captured_at, c.id""",
            (tracked_id,),
        ).fetchall()

    def _previous_text_capture(
        self, tracked_id: int, before_capture_id: int | None = None
    ) -> sqlite3.Row | None:
        sql = """SELECT c.* FROM captures c JOIN archiver_captures ac ON ac.capture_id = c.id
                 WHERE ac.tracked_id = ? AND c.text_path IS NOT NULL"""
        args: list[object] = [tracked_id]
        if before_capture_id is not None:
            # "before" in capture time, so a backdated manual import slots into the timeline
            sql += """ AND (c.captured_at, c.id) < (
                (SELECT captured_at FROM captures WHERE id = ?), ?)"""
            args += [before_capture_id, before_capture_id]
        sql += " ORDER BY c.captured_at DESC, c.id DESC LIMIT 1"
        return self.conn.execute(sql, args).fetchone()

    def _store(
        self,
        tracked: sqlite3.Row,
        *,
        body: bytes,
        sha256: str,
        captured_at: str,
        requested_url: str,
        final_url: str,
        status: int | None,
        headers_json: str | None,
        ext: str,
        content_type: str | None,
        kind: str,
        note: str | None,
        extract_text: bool,
        parent_capture_id: int | None = None,
    ) -> CaptureOutcome:
        raw_abs = store.raw_path_for(TOOL, sha256, ext, captured_at, self.data_dir)
        store.write_raw(raw_abs, body)
        raw_rel = str(raw_abs.relative_to(self.data_dir))
        text_rel = None
        lang = None
        text = None
        if extract_text and body:
            ex = extract.extract(body, url=final_url, content_type=content_type)
            text, lang = ex.text, ex.lang
            text_abs = store.text_path_for(raw_abs)
            store.write_text(text_abs, text)
            text_rel = str(text_abs.relative_to(self.data_dir))
        capture_id = store.insert_capture(
            self.conn,
            store.CaptureRow(
                tool=TOOL,
                requested_url=requested_url,
                final_url=final_url,
                status=status,
                captured_at=captured_at,
                sha256=sha256,
                raw_path=raw_rel,
                text_path=text_rel,
                lang=lang,
                headers_json=headers_json,
                note=note,
            ),
        )
        self.conn.execute(
            "INSERT INTO archiver_captures(capture_id, tracked_id, kind, parent_capture_id) "
            "VALUES (?,?,?,?)",
            (capture_id, tracked["id"], kind, parent_capture_id),
        )
        if kind not in ("manual_import", "screenshot"):
            # Manual imports may be backdated and are not scheduled work, so they leave
            # the schedule alone; otherwise an old archive copy would make the URL due.
            # A screenshot shares its browser capture's timestamp, which already counted.
            self.conn.execute(
                "UPDATE tracked_urls SET last_capture_at = ? WHERE id = ?",
                (captured_at, tracked["id"]),
            )
        self.conn.commit()
        outcome = CaptureOutcome(
            tracked_id=tracked["id"],
            url=tracked["url"],
            capture_id=capture_id,
            kind=kind,
            status=status,
            sha256=sha256,
            note=note,
            text_chars=len(text) if text is not None else None,
        )
        if text is not None:
            prev = self._previous_text_capture(tracked["id"], capture_id)
            if prev is not None:
                d = self.diff(tracked, prev["id"], capture_id)
                outcome.diff_id, outcome.changed = d["id"], bool(d["changed"])
        return outcome

    def capture(self, ref: sqlite3.Row | str | int, browser: bool | None = None) -> CaptureOutcome:
        """Capture now. browser=None follows the tracked URL's setting; True renders in a
        headless browser for this capture only; False forces a plain fetch."""
        tracked = ref if isinstance(ref, sqlite3.Row) else self.require(ref)
        use_browser = bool(tracked["browser"]) if browser is None else browser
        if use_browser:
            return self._capture_browser(tracked)
        url = tracked["url"]
        result: FetchResult = self.fetcher.get(url)
        if result.refused or result.blocked:
            kind, note = "refusal", f"refused: {result.reason}"
            instruction = MANUAL_IMPORT_HINT.format(url=url)
            extract_text = False
        elif result.ok:
            kind, note, instruction, extract_text = "fetch", None, None, True
        else:
            kind = "error"
            note = f"error: {result.error or result.reason or ('HTTP ' + str(result.status))}"
            instruction = None
            extract_text = False
        outcome = self._store(
            tracked,
            body=result.body,
            sha256=result.sha256,
            captured_at=result.captured_at,
            requested_url=result.requested_url,
            final_url=result.final_url,
            status=result.status,
            headers_json=store.headers_to_json(result.headers) if result.headers else None,
            ext=store.ext_for(result.content_type, result.final_url),
            content_type=result.content_type,
            kind=kind,
            note=note,
            extract_text=extract_text,
        )
        outcome.instruction = instruction
        if (
            kind == "fetch"
            and outcome.text_chars is not None
            and outcome.text_chars < THIN_TEXT_CHARS
            and browser_availability().ok
        ):
            outcome.instruction = BROWSER_HINT.format(chars=outcome.text_chars, ref=tracked["id"])
        return outcome

    def _capture_browser(self, tracked: sqlite3.Row) -> CaptureOutcome:
        """Render the page in a headless browser: the DOM as rendered becomes a capture of
        kind browser (text extracted and diffed like a fetch); the full-page PNG becomes a
        second capture of kind screenshot, linked by parent_capture_id. Refusals and engine
        failures are recorded like their plain-fetch counterparts."""
        url = tracked["url"]
        r: RenderResult = self.browser.render(url)
        if r.refused or r.blocked:
            kind, note = "refusal", f"refused: {r.reason} (browser)"
            instruction = MANUAL_IMPORT_HINT.format(url=url)
            extract_text = False
        elif r.ok:
            kind, note, instruction, extract_text = "browser", f"browser: {r.engine}", None, True
            if r.warning:
                note += f"; {r.warning}"
        else:
            kind = "error"
            note = f"error: {r.error or r.reason or ('HTTP ' + str(r.status))} (browser)"
            instruction = None
            extract_text = bool(r.body) and r.status is not None and 200 <= r.status < 300
        outcome = self._store(
            tracked,
            body=r.body,
            sha256=r.sha256,
            captured_at=r.captured_at,
            requested_url=r.requested_url,
            final_url=r.final_url,
            status=r.status,
            headers_json=store.headers_to_json(r.headers) if r.headers else None,
            ext="html",
            content_type=r.content_type,
            kind=kind,
            note=note,
            extract_text=extract_text,
        )
        outcome.instruction = instruction
        if r.screenshot:
            shot = self._store(
                tracked,
                body=r.screenshot,
                sha256=store.sha256_hex(r.screenshot),
                captured_at=r.captured_at,
                requested_url=r.requested_url,
                final_url=r.final_url,
                status=None,
                headers_json=store.headers_to_json({"content-type": "image/png"}),
                ext="png",
                content_type="image/png",
                kind="screenshot",
                note=f"screenshot of capture {outcome.capture_id}: full page, {r.engine}",
                extract_text=False,
                parent_capture_id=outcome.capture_id,
            )
            outcome.screenshot_capture_id = shot.capture_id
        return outcome

    def record_result(
        self, url: str, result: FetchResult, label: str | None = None
    ) -> CaptureOutcome:
        """Enter a FetchResult another tool already obtained into the archive chain.

        Used by official-watch so that every new official item is archived without a
        second request. The URL is tracked (without a schedule) if it is not already.
        """
        tracked = self.track(url, label=label)
        if result.refused or result.blocked:
            kind, note, extract_text = "refusal", f"refused: {result.reason}", False
        elif result.ok:
            kind, note, extract_text = "fetch", None, True
        else:
            kind = "error"
            note = f"error: {result.error or result.reason or ('HTTP ' + str(result.status))}"
            extract_text = False
        return self._store(
            tracked,
            body=result.body,
            sha256=result.sha256,
            captured_at=result.captured_at,
            requested_url=result.requested_url,
            final_url=result.final_url,
            status=result.status,
            headers_json=store.headers_to_json(result.headers) if result.headers else None,
            ext=store.ext_for(result.content_type, result.final_url),
            content_type=result.content_type,
            kind=kind,
            note=note,
            extract_text=extract_text,
        )

    def import_file(
        self,
        path: Path | str,
        url: str,
        captured_at: str | None = None,
        label: str | None = None,
    ) -> CaptureOutcome:
        """Enter a browser-saved copy into the evidence chain with note manual_import."""
        path = Path(path)
        # every stored time is ISO 8601 UTC with Z: comparisons across tools rely on it
        stamp = normalise(captured_at) if captured_at else now_iso()
        if stamp is None:
            raise ValueError(f"not a date or time: {captured_at!r}")
        body = path.read_bytes()
        sha256 = store.sha256_hex(body)
        tracked = self.track(url, label=label)
        dup = self.conn.execute(
            """SELECT c.id FROM captures c JOIN archiver_captures ac ON ac.capture_id = c.id
               WHERE ac.tracked_id = ? AND c.sha256 = ? AND ac.kind = 'manual_import'""",
            (tracked["id"], sha256),
        ).fetchone()
        if dup is not None:
            return CaptureOutcome(
                tracked_id=tracked["id"],
                url=url,
                capture_id=dup["id"],
                kind="manual_import",
                status=None,
                sha256=sha256,
                note=f"already imported as capture {dup['id']} (same sha256); nothing stored",
            )
        ext = path.suffix.lstrip(".").lower() or "html"
        content_type = "text/html" if ext in ("html", "htm", "mhtml") else None
        return self._store(
            tracked,
            body=body,
            sha256=sha256,
            captured_at=stamp,
            requested_url=url,
            final_url=url,
            status=None,
            headers_json=None,
            ext=ext,
            content_type=content_type,
            kind="manual_import",
            note=f"manual_import: {path.name}",
            extract_text=True,
        )

    # diffs --------------------------------------------------------------------------

    def _read_text(self, capture: sqlite3.Row) -> str:
        if not capture["text_path"]:
            return ""
        return (self.data_dir / capture["text_path"]).read_text(encoding="utf-8")

    def diff(
        self,
        ref: sqlite3.Row | str | int,
        from_id: int | None = None,
        to_id: int | None = None,
        threshold: int = CHANGE_THRESHOLD,
    ) -> sqlite3.Row:
        """Compare two captures' extracted text. Default: previous text capture vs latest.

        Idempotent: an existing text_diffs row for the pair is returned as is.
        """
        tracked = ref if isinstance(ref, sqlite3.Row) else self.require(ref)
        if to_id is None:
            latest = self._previous_text_capture(tracked["id"])
            if latest is None:
                raise LookupError("no capture with extracted text yet")
            to_id = latest["id"]
        if from_id is None:
            prev = self._previous_text_capture(tracked["id"], to_id)
            if prev is None:
                raise LookupError("only one capture with text; nothing to compare against")
            from_id = prev["id"]
        existing = self.conn.execute(
            "SELECT * FROM text_diffs WHERE from_capture = ? AND to_capture = ?", (from_id, to_id)
        ).fetchone()
        if existing is not None:
            return existing
        a = store.get_capture(self.conn, from_id)
        b = store.get_capture(self.conn, to_id)
        if a is None or b is None:
            raise LookupError(f"capture not found: {from_id if a is None else to_id}")
        result = compare(
            self._read_text(a),
            self._read_text(b),
            from_label=f"capture {from_id} ({a['captured_at']})",
            to_label=f"capture {to_id} ({b['captured_at']})",
            threshold=threshold,
        )
        cur = self.conn.execute(
            """INSERT INTO text_diffs(tracked_id, from_capture, to_capture, changed, added_chars,
                                      removed_chars, unified_diff, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                tracked["id"],
                from_id,
                to_id,
                result.changed,
                result.added_chars,
                result.removed_chars,
                result.unified_diff,
                iso_z(self.now()),
            ),
        )
        self.conn.commit()
        return self.conn.execute(
            "SELECT * FROM text_diffs WHERE id = ?", (cur.lastrowid,)
        ).fetchone()

    def diffs_for(self, tracked_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM text_diffs WHERE tracked_id = ? ORDER BY to_capture, from_capture",
            (tracked_id,),
        ).fetchall()

    # wayback ------------------------------------------------------------------------

    def _record_snapshot(
        self, tracked_id: int, snap: wb.Snapshot, kind: str, capture_id: int | None = None
    ) -> None:
        self.conn.execute(
            """INSERT OR IGNORE INTO wayback_snapshots
               (tracked_id, capture_id, archive_url, archived_at, kind, created_at)
               VALUES (?,?,?,?,?,?)""",
            (tracked_id, capture_id, snap.archive_url, snap.archived_at, kind, iso_z(self.now())),
        )
        self.conn.commit()

    def wayback_earliest(self, ref: sqlite3.Row | str | int) -> wb.Snapshot | None:
        tracked = ref if isinstance(ref, sqlite3.Row) else self.require(ref)
        snap, _ = wb.earliest_snapshot(self.fetcher, tracked["url"])
        if snap is not None:
            self._record_snapshot(tracked["id"], snap, "earliest")
        return snap

    def wayback_save(self, ref: sqlite3.Row | str | int) -> tuple[wb.Snapshot | None, FetchResult]:
        """Submit the URL to Save Page Now and link the snapshot to the latest capture."""
        tracked = ref if isinstance(ref, sqlite3.Row) else self.require(ref)
        latest = self.conn.execute(
            "SELECT capture_id FROM archiver_captures WHERE tracked_id = ? "
            "AND kind != 'screenshot' ORDER BY capture_id DESC LIMIT 1",
            (tracked["id"],),
        ).fetchone()
        outcome = wb.save_page_now(self.fetcher, tracked["url"], sleep=self._sleep)
        snap, result = outcome.snapshot, outcome.result
        self.conn.execute(
            """INSERT INTO wayback_attempts(tracked_id, attempted_at, status, ok, detail)
               VALUES (?,?,?,?,?)""",
            (tracked["id"], result.captured_at, result.status, snap is not None, outcome.detail),
        )
        self.conn.commit()
        if snap is not None:
            self._record_snapshot(
                tracked["id"], snap, "saved", latest["capture_id"] if latest else None
            )
        return snap, result

    def attempts_for(self, tracked_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM wayback_attempts WHERE tracked_id = ? ORDER BY attempted_at, id",
            (tracked_id,),
        ).fetchall()

    def snapshots_for(self, tracked_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM wayback_snapshots WHERE tracked_id = ? ORDER BY archived_at, id",
            (tracked_id,),
        ).fetchall()

    # report ---------------------------------------------------------------------------

    def report_markdown(self, ref: sqlite3.Row | str | int) -> tuple[str, dict, dict]:
        tracked = ref if isinstance(ref, sqlite3.Row) else self.require(ref)
        caps = self.captures_for(tracked["id"])
        diffs = self.diffs_for(tracked["id"])
        snaps = self.snapshots_for(tracked["id"])
        attempts = self.attempts_for(tracked["id"])
        changed_by_to = {d["to_capture"]: bool(d["changed"]) for d in diffs}

        rows = []
        for c in caps:
            if c["id"] in changed_by_to:
                changed = "yes" if changed_by_to[c["id"]] else "no"
            elif c["text_path"]:
                changed = "first"
            else:
                changed = "n/a"
            rows.append(
                [
                    c["id"],
                    c["captured_at"],
                    c["status"] if c["status"] is not None else "-",
                    c["sha256"][:12],
                    c["kind"],
                    changed,
                    c["note"] or "",
                ]
            )
        body = [
            "## Captures",
            "",
            report.table(
                ["id", "captured (UTC)", "status", "sha256", "kind", "changed", "note"], rows
            ),
            "",
        ]

        body += ["## Text diffs", ""]
        if not diffs:
            body.append("No diffs yet (fewer than two captures with extracted text).")
            body.append("")
        for d in diffs:
            flag = "CHANGED" if d["changed"] else "no material change"
            body.append(
                f"### Capture {d['from_capture']} to {d['to_capture']}: {flag} "
                f"(+{d['added_chars']} / -{d['removed_chars']} chars)"
            )
            body.append("")
            body.append(report.code_block(d["unified_diff"] or "(identical text)", "diff"))
            body.append("")

        body += ["## Wayback snapshots", ""]
        if not snaps:
            body.append("None recorded.")
        for s in snaps:
            when = s["archived_at"] or "unknown time"
            body.append(f"- {s['kind']}: {when}, <{s['archive_url']}>")
        body.append("")
        failed = [a for a in attempts if not a["ok"]]
        if failed:
            body += ["### Failed Save Page Now submissions", ""]
            for a in failed:
                status = a["status"] if a["status"] is not None else "no response"
                body.append(f"- {a['attempted_at']}: status {status}, {a['detail']}")
            body.append("")

        params = {
            "url": tracked["url"],
            "label": tracked["label"],
            "interval": tracked["interval_seconds"] and f"{tracked['interval_seconds']}s",
            "tracked since": tracked["created_at"],
        }
        counts = {
            "captures": sum(1 for c in caps if c["kind"] != "screenshot"),
            "screenshots": sum(1 for c in caps if c["kind"] == "screenshot"),
            "diffs": len(diffs),
            "material changes": sum(1 for d in diffs if d["changed"]),
            "wayback snapshots": len(snaps),
            "failed wayback submissions": sum(1 for a in attempts if not a["ok"]),
        }
        return "\n".join(body), params, counts

    def write_report(self, ref: sqlite3.Row | str | int) -> Path:
        tracked = ref if isinstance(ref, sqlite3.Row) else self.require(ref)
        body, params, counts = self.report_markdown(tracked)
        slug = tracked["label"] or tracked["url"].split("//", 1)[-1]
        return report.write_report(
            TOOL,
            slug,
            f"Archive timeline: {tracked['label'] or tracked['url']}",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )
