"""Official-watch Python API. The CLI and the web app call this class in-process."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ttw_core import extract, paths, report, store
from ttw_core.fetch import Fetcher, FetchResult, default_fetcher
from ttw_core.timeutil import is_due, iso_z, parse_dt, parse_interval, utcnow
from ttw_watch import TOOL
from ttw_watch import parse as P
from ttw_watch import sources as S

try:
    from ttw_archiver.core import Archiver
except ImportError:  # the archiver is optional; watching works without it
    Archiver = None  # type: ignore[assignment,misc]

MIGRATIONS = Path(__file__).parent / "migrations"

# An item with no counterpart in the other edition is an edition gap once either
# 24 hours have passed since we first saw it, or 48 hours since its publication
# date (so a backfilled index on the first run is judged immediately).
PAIR_WINDOW_SECONDS = 86400
PAIR_PUBLISHED_GRACE_SECONDS = 2 * 86400


@dataclass
class Source:
    name: str
    url: str
    type: str
    lang: str
    pair_key: str | None
    selector: str | None
    interval_seconds: int
    enabled: bool
    verified: bool
    last_run_at: str | None
    last_status: int | None
    last_error: str | None


@dataclass
class RunSummary:
    run_id: int
    new_items: list[sqlite3.Row] = field(default_factory=list)
    alerts: list[sqlite3.Row] = field(default_factory=list)
    failures: list[tuple[str, str]] = field(default_factory=list)
    archived: int = 0
    skipped_not_due: list[str] = field(default_factory=list)
    sources_run: list[str] = field(default_factory=list)
    archiver_available: bool = False

    @property
    def quiet(self) -> bool:
        """True when there is nothing a human needs to see."""
        return not (self.new_items or self.alerts or self.failures)


@dataclass
class Gap:
    item: sqlite3.Row
    missing_in_lang: str
    reason: str


@dataclass
class PairResult:
    pair_key: str
    gaps: list[Gap] = field(default_factory=list)
    pending: list[Gap] = field(default_factory=list)
    unparsed: list[sqlite3.Row] = field(default_factory=list)
    matched: int = 0
    skipped_outside_overlap: int = 0
    langs: list[str] = field(default_factory=list)
    overlap_start: str | None = None
    overlap: dict[str, str] = field(default_factory=dict)  # per presser type


class OfficialWatch:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        fetcher: Fetcher | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
        shipped_sources: Path = S.SHIPPED,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._fetcher = fetcher
        self._now = now
        self._shipped = shipped_sources
        self._archiver: object | None = None
        self._archiver_checked = False

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
        return self._fetcher

    def now(self) -> datetime:
        return self._now or utcnow()

    # sources ------------------------------------------------------------------------

    def _specs(self) -> list[S.SourceSpec]:
        return S.load(self.data_dir, self._shipped).specs

    def _sync_sources(self, specs: list[S.SourceSpec]) -> None:
        for spec in specs:
            self.conn.execute(
                "INSERT INTO watch_sources(name, enabled) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET enabled = excluded.enabled",
                (spec.name, spec.enabled),
            )
        self.conn.commit()

    def _merge(self, spec: S.SourceSpec, row: sqlite3.Row | None) -> Source:
        return Source(
            name=spec.name,
            url=spec.url,
            type=spec.type,
            lang=spec.lang,
            pair_key=spec.pair_key,
            selector=spec.selector,
            interval_seconds=spec.interval_seconds,
            enabled=spec.enabled,
            verified=bool(row["verified"]) if row else False,
            last_run_at=row["last_run_at"] if row else None,
            last_status=row["last_status"] if row else None,
            last_error=row["last_error"] if row else None,
        )

    def sources(self) -> list[Source]:
        specs = self._specs()
        self._sync_sources(specs)
        state = {r["name"]: r for r in self.conn.execute("SELECT * FROM watch_sources")}
        return [self._merge(spec, state.get(spec.name)) for spec in specs]

    def source(self, name: str) -> Source:
        for src in self.sources():
            if src.name == name:
                return src
        raise LookupError(f"no source named {name!r}; see 'ttw-watch sources list'")

    def add_source(
        self,
        name: str,
        url: str,
        type: str,
        lang: str,
        pair_key: str | None = None,
        selector: str | None = None,
        every: str = "30m",
    ) -> Source:
        """Add (or replace, by name) a source in the operator copy of sources.yaml."""
        if type not in S.TYPES:
            raise ValueError(f"type must be one of {S.TYPES}")
        if lang not in S.LANGS:
            raise ValueError(f"lang must be one of {S.LANGS}")
        if type == "html-index" and not selector:
            raise ValueError("html-index sources need --selector (CSS or XPath)")
        spec = S.SourceSpec(
            name=name,
            url=url,
            type=type,
            lang=lang,
            pair_key=pair_key or None,
            selector=selector or None,
            interval_seconds=parse_interval(every),
        )
        specs = [s for s in self._specs() if s.name != name] + [spec]
        S.save(self.data_dir, specs)
        return self.source(name)

    def set_enabled(self, name: str, enabled: bool) -> None:
        specs = self._specs()
        if name not in {s.name for s in specs}:
            raise LookupError(f"no source named {name!r}")
        for s in specs:
            if s.name == name:
                s.enabled = enabled
        S.save(self.data_dir, specs)
        self._sync_sources(specs)

    # captures ------------------------------------------------------------------------

    def _last_capture_sha(self, url: str) -> str | None:
        row = self.conn.execute(
            "SELECT sha256 FROM captures WHERE tool = ? AND requested_url = ? "
            "ORDER BY id DESC LIMIT 1",
            (TOOL, url),
        ).fetchone()
        return row["sha256"] if row else None

    def _capture(
        self, result: FetchResult, note: str | None, extract_text: bool
    ) -> tuple[int, extract.Extracted | None]:
        """Store a FetchResult as evidence: raw bytes, text, captures row."""
        ext = store.ext_for(result.content_type, result.final_url)
        raw_abs = store.raw_path_for(TOOL, result.sha256, ext, result.captured_at, self.data_dir)
        store.write_raw(raw_abs, result.body)
        text_rel = None
        ex = None
        if extract_text and result.body:
            ex = extract.extract(
                result.body, url=result.final_url, content_type=result.content_type
            )
            text_abs = store.text_path_for(raw_abs)
            store.write_text(text_abs, ex.text)
            text_rel = str(text_abs.relative_to(self.data_dir))
        capture_id = store.insert_capture(
            self.conn,
            store.CaptureRow(
                tool=TOOL,
                requested_url=result.requested_url,
                final_url=result.final_url,
                status=result.status,
                captured_at=result.captured_at,
                sha256=result.sha256,
                raw_path=str(raw_abs.relative_to(self.data_dir)),
                text_path=text_rel,
                lang=ex.lang if ex else None,
                headers_json=store.headers_to_json(result.headers) if result.headers else None,
                note=note,
            ),
        )
        return capture_id, ex

    # archiver ---------------------------------------------------------------------------

    def archiver(self):
        """The archiver API when the ttw-archiver package is installed, else None."""
        if not self._archiver_checked:
            self._archiver_checked = True
            if Archiver is not None:
                self._archiver = Archiver(
                    conn=self.conn, fetcher=self.fetcher, data_dir=self.data_dir, now=self._now
                )
        return self._archiver

    # run ---------------------------------------------------------------------------------

    @staticmethod
    def _failure_text(result: FetchResult) -> str:
        if result.refused:
            return f"refused: {result.reason}"
        if result.status is None:
            return f"network error: {result.error or result.reason}"
        return f"HTTP {result.status}" + (f": {result.reason}" if result.reason else "")

    def run(self, source_names: list[str] | None = None, force: bool = False) -> RunSummary:
        """Poll every enabled source that is due (or all, with force) and capture new items."""
        started = self.now()
        cur = self.conn.execute("INSERT INTO watch_runs(started_at) VALUES (?)", (iso_z(started),))
        self.conn.commit()
        summary = RunSummary(run_id=int(cur.lastrowid))
        summary.archiver_available = self.archiver() is not None
        all_sources = self.sources()
        if source_names:
            known = {s.name for s in all_sources}
            missing = [n for n in source_names if n not in known]
            if missing:
                raise LookupError(f"unknown source(s): {', '.join(missing)}")
            chosen = [s for s in all_sources if s.name in source_names]
        else:
            chosen = [s for s in all_sources if s.enabled]
        for src in chosen:
            if not force and not is_due(src.last_run_at, src.interval_seconds, started):
                summary.skipped_not_due.append(src.name)
                continue
            summary.sources_run.append(src.name)
            self._poll(src, summary)
        self.conn.execute(
            "UPDATE watch_runs SET finished_at = ?, new_items = ?, alerts = ?, failures_json = ? "
            "WHERE id = ?",
            (
                iso_z(self.now()),
                len(summary.new_items),
                len(summary.alerts),
                json.dumps(summary.failures, ensure_ascii=False),
                summary.run_id,
            ),
        )
        self.conn.commit()
        return summary

    def _set_source_state(
        self, name: str, status: int | None, error: str | None, verified: bool | None = None
    ) -> None:
        self.conn.execute(
            "UPDATE watch_sources SET last_run_at = ?, last_status = ?, last_error = ?, "
            "verified = CASE WHEN ? IS NULL THEN verified ELSE ? END WHERE name = ?",
            (iso_z(self.now()), status, error, verified, verified, name),
        )
        self.conn.commit()

    def _poll(self, src: Source, summary: RunSummary) -> None:
        result = self.fetcher.get(src.url)
        changed = result.sha256 != self._last_capture_sha(src.url)
        if not result.ok:
            error = self._failure_text(result)
            if result.status is not None and changed:
                self._capture(result, note=f"index fetch failed: {error}", extract_text=False)
            self._set_source_state(src.name, result.status, error)
            summary.failures.append((src.name, error))
            return
        try:
            items = P.parse_index(src.type, result.body, result.final_url, src.selector)
        except ValueError as exc:
            error = f"parse error: {exc}"
            self._set_source_state(src.name, result.status, error)
            summary.failures.append((src.name, error))
            return
        if not items:
            error = "index fetched (HTTP 200) but no items matched; check the selector"
            if changed:
                self._capture(result, note=f"index: {error}", extract_text=False)
            self._set_source_state(src.name, result.status, error)
            summary.failures.append((src.name, error))
            return
        if changed:
            self._capture(
                result, note=f"index for {src.name}: {len(items)} items", extract_text=False
            )
        self._set_source_state(src.name, result.status, None, verified=True)
        for item in items:
            existing = self.conn.execute(
                "SELECT id, status FROM watch_items WHERE url = ?", (item.url,)
            ).fetchone()
            if existing is not None and existing["status"] != "error":
                continue
            self._take_item(src, item, existing, summary)

    def _take_item(
        self,
        src: Source,
        item: P.IndexItem,
        existing: sqlite3.Row | None,
        summary: RunSummary,
    ) -> None:
        result = self.fetcher.get(item.url)
        if result.ok:
            status, note = "captured", f"item from {src.name}"
        elif result.blocked:
            status, note = "refused", f"item from {src.name}: refused: {result.reason}"
        else:
            status, note = "error", f"item from {src.name}: {self._failure_text(result)}"
        capture_id, ex = self._capture(result, note=note, extract_text=result.ok)
        title = item.title or (ex.title if ex else None)
        published = item.published_at
        if published is None and result.ok:
            published = P.date_in_page(result.body[:60000].decode("utf-8", "ignore"))
        first_seen = iso_z(self.now())
        if existing is None:
            cur = self.conn.execute(
                """INSERT INTO watch_items(source, url, title, lang, pair_key, published_at,
                                           first_seen_at, capture_id, status)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    src.name,
                    item.url,
                    title,
                    src.lang,
                    src.pair_key,
                    published,
                    first_seen,
                    capture_id,
                    status,
                ),
            )
            item_id = int(cur.lastrowid)
        else:
            item_id = int(existing["id"])
            self.conn.execute(
                "UPDATE watch_items SET title = COALESCE(?, title), published_at = "
                "COALESCE(?, published_at), capture_id = ?, status = ? WHERE id = ?",
                (title, published, capture_id, status, item_id),
            )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM watch_items WHERE id = ?", (item_id,)).fetchone()
        if existing is None:
            summary.new_items.append(row)
        summary.alerts.extend(self._scan(row, ex.text if ex else ""))
        arch = self.archiver()
        if arch is not None and result.status is not None:
            arch.record_result(item.url, result, label=src.name)
            summary.archived += 1

    # alerts -------------------------------------------------------------------------------

    def _scan(self, item: sqlite3.Row, text: str) -> list[sqlite3.Row]:
        hits: list[sqlite3.Row] = []
        for rule in self.alerts():
            if not P.rule_applies(rule["lang"], item["lang"]):
                continue
            sentence = P.find_match(rule["pattern"], item["title"], text)
            if sentence is None:
                continue
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO watch_alerts(item_id, rule_id, sentence, created_at) "
                "VALUES (?,?,?,?)",
                (item["id"], rule["id"], sentence[:1000], iso_z(self.now())),
            )
            if cur.rowcount:
                hits.append(self._alert_row(int(cur.lastrowid)))
        self.conn.commit()
        return hits

    _ALERT_SQL = """
        SELECT a.id, a.item_id, a.rule_id, a.sentence, a.created_at,
               r.pattern, r.lang AS rule_lang,
               i.title, i.url, i.source, i.lang, i.first_seen_at, i.published_at
        FROM watch_alerts a
        JOIN watch_alert_rules r ON r.id = a.rule_id
        JOIN watch_items i ON i.id = a.item_id
    """

    def _alert_row(self, alert_id: int) -> sqlite3.Row:
        return self.conn.execute(self._ALERT_SQL + " WHERE a.id = ?", (alert_id,)).fetchone()

    def add_alert(self, pattern: str, lang: str = "any") -> sqlite3.Row:
        """Register a keyword or /regex/ rule. Idempotent on (pattern, lang)."""
        pattern = pattern.strip()
        if not pattern:
            raise ValueError("empty pattern")
        if lang not in S.LANGS:
            raise ValueError(f"lang must be one of {S.LANGS}")
        P.compile_rule(pattern)  # raises re.error for a bad regex
        self.conn.execute(
            "INSERT OR IGNORE INTO watch_alert_rules(pattern, lang, created_at) VALUES (?,?,?)",
            (pattern, lang, iso_z(self.now())),
        )
        self.conn.commit()
        return self.conn.execute(
            "SELECT * FROM watch_alert_rules WHERE pattern = ? AND lang = ?", (pattern, lang)
        ).fetchone()

    def alerts(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM watch_alert_rules ORDER BY id").fetchall()

    def remove_alert(self, rule_id: int) -> None:
        self.conn.execute("DELETE FROM watch_alerts WHERE rule_id = ?", (rule_id,))
        self.conn.execute("DELETE FROM watch_alert_rules WHERE id = ?", (rule_id,))
        self.conn.commit()

    # queries -------------------------------------------------------------------------------

    def _since(self, since_seconds: int | None) -> str | None:
        if since_seconds is None:
            return None
        return iso_z(self.now() - timedelta(seconds=since_seconds))

    def items(
        self, source: str | None = None, since_seconds: int | None = None, limit: int = 200
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM watch_items WHERE 1=1"
        args: list[object] = []
        if source:
            sql += " AND source = ?"
            args.append(source)
        since = self._since(since_seconds)
        if since:
            sql += " AND first_seen_at >= ?"
            args.append(since)
        sql += " ORDER BY first_seen_at DESC, COALESCE(published_at, '') DESC, id DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def alert_hits(self, since_seconds: int | None = None, limit: int = 200) -> list[sqlite3.Row]:
        sql = self._ALERT_SQL
        args: list[object] = []
        since = self._since(since_seconds)
        if since:
            sql += " WHERE a.created_at >= ?"
            args.append(since)
        sql += " ORDER BY a.created_at DESC, a.id DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def failures(self, since_seconds: int | None = None) -> list[sqlite3.Row]:
        """One row per (run, source) failure, from watch_runs.failures_json."""
        sql = """
            SELECT r.id AS run_id, r.started_at,
                   json_extract(f.value, '$[0]') AS source,
                   json_extract(f.value, '$[1]') AS error
            FROM watch_runs r, json_each(r.failures_json) f
        """
        args: list[object] = []
        since = self._since(since_seconds)
        if since:
            sql += " WHERE r.started_at >= ?"
            args.append(since)
        sql += " ORDER BY r.started_at DESC, r.id DESC"
        return self.conn.execute(sql, args).fetchall()

    def pairs(self) -> list[str]:
        keys = {s.pair_key for s in self.sources() if s.pair_key}
        keys |= {
            r["pair_key"]
            for r in self.conn.execute(
                "SELECT DISTINCT pair_key FROM watch_items WHERE pair_key IS NOT NULL"
            )
        }
        return sorted(keys)

    # pair check -------------------------------------------------------------------------------

    def pair_check(self, pair_key: str) -> PairResult:
        """Items in one language edition with no same-date, same-type item in the other."""
        rows = self.conn.execute(
            "SELECT * FROM watch_items WHERE pair_key = ? ORDER BY first_seen_at, id", (pair_key,)
        ).fetchall()
        langs = sorted({r["lang"] for r in rows if r["lang"]})
        res = PairResult(pair_key=pair_key, langs=langs)
        if len(langs) != 2:
            return res
        keyed: dict[str, list[tuple[sqlite3.Row, P.PresserKey]]] = {lang: [] for lang in langs}
        for r in rows:
            k = P.presser_key(r["title"], r["url"], r["lang"])
            if not k.complete:
                res.unparsed.append(r)
                continue
            keyed[r["lang"]].append((r, k))
        # Only judge (type, date) combinations both editions are known to cover: an
        # index that lists 20 items against one that lists 15 must not produce 5 false
        # gaps, and a type that only one edition lists at all is not comparable.
        now = self.now()
        kinds = {k.kind for lang in langs for _, k in keyed[lang]}
        for kind in sorted(kinds):
            mins = []
            for lang in langs:
                dates = [k.date for _, k in keyed[lang] if k.kind == kind]
                if dates:
                    mins.append(min(dates))
            if len(mins) == 2:
                res.overlap[kind] = max(mins).isoformat()
        res.overlap_start = min(res.overlap.values()) if res.overlap else None
        for lang in langs:
            other = [x for x in langs if x != lang][0]
            other_keys = {k for _, k in keyed[other]}
            for row, k in keyed[lang]:
                start = res.overlap.get(k.kind)
                if start is None or k.date.isoformat() < start:
                    res.skipped_outside_overlap += 1
                    continue
                if k in other_keys:
                    res.matched += 1
                    continue
                seen = parse_dt(row["first_seen_at"]) or now
                age_seen = now - seen
                pub = parse_dt(row["published_at"])
                age_pub = (now - pub) if pub else None
                base = f"no {other} item of type '{k.kind}' dated {k.date.isoformat()}"
                if age_seen >= timedelta(seconds=PAIR_WINDOW_SECONDS):
                    reason = f"{base}; {_hours(age_seen)} after first seen (24h window elapsed)"
                    res.gaps.append(Gap(item=row, missing_in_lang=other, reason=reason))
                elif age_pub is not None and age_pub >= timedelta(
                    seconds=PAIR_PUBLISHED_GRACE_SECONDS
                ):
                    reason = f"{base}; published {_hours(age_pub)} ago (more than 48h)"
                    res.gaps.append(Gap(item=row, missing_in_lang=other, reason=reason))
                else:
                    reason = f"{base} yet; first seen {_hours(age_seen)} ago, 24h window still open"
                    res.pending.append(Gap(item=row, missing_in_lang=other, reason=reason))
        res.gaps.sort(key=lambda g: (g.item["published_at"] or "", g.item["id"]), reverse=True)
        return res

    # digest -----------------------------------------------------------------------------------

    def digest_markdown(self, since_seconds: int = 86400) -> tuple[str, dict, dict]:
        since = self._since(since_seconds)
        new_items = self.items(since_seconds=since_seconds, limit=10000)
        hits = self.alert_hits(since_seconds=since_seconds, limit=10000)
        failures = self.failures(since_seconds=since_seconds)
        sources = self.sources()
        pair_results = [self.pair_check(k) for k in self.pairs()]
        body: list[str] = []

        body += ["## New items by source", ""]
        if not new_items:
            body.append("No new items in the window.")
        by_source: dict[str, list[sqlite3.Row]] = {}
        for r in new_items:
            by_source.setdefault(r["source"], []).append(r)
        for name, rows in by_source.items():
            lang = rows[0]["lang"] or "?"
            body.append(f"### {name} ({lang}): {len(rows)} new")
            body.append("")
            rows.sort(
                key=lambda r: (r["published_at"] or r["first_seen_at"], r["id"]), reverse=True
            )
            for r in rows:
                flag = "" if r["status"] == "captured" else f" [{r['status']}]"
                body.append(
                    f"- {r['first_seen_at']} {r['title'] or '(untitled)'}{flag} <{r['url']}>"
                )
            body.append("")
        if new_items and not by_source:
            body.append("")

        body += ["", "## Alert hits", ""]
        if not hits:
            body.append("No alert rules matched in the window.")
        for h in hits:
            body.append(
                f"- `{h['pattern']}` ({h['rule_lang']}) in {h['source']}: "
                f"{h['title'] or '(untitled)'} <{h['url']}>"
            )
            body.append(f"  > {h['sentence'] or '(matched in title)'}")
        body.append("")

        body += ["## Edition gaps", ""]
        if not pair_results:
            body.append("No paired sources configured.")
        for pr in pair_results:
            body.append(f"### pair `{pr.pair_key}` ({', '.join(pr.langs) or 'one edition only'})")
            body.append("")
            body.extend(self._pair_lines(pr))
            body.append("")

        body += ["## Sources that failed to fetch", ""]
        if not failures:
            body.append("No fetch failures in the window.")
        for f in failures:
            body.append(f"- {f['started_at']} {f['source']}: {f['error']}")
        body.append("")
        body += ["## Source status", ""]
        body.append(
            report.table(
                ["source", "lang", "enabled", "verified", "last run (UTC)", "status", "error"],
                [
                    [
                        s.name,
                        s.lang,
                        "yes" if s.enabled else "no",
                        "yes" if s.verified else "no",
                        s.last_run_at or "-",
                        s.last_status if s.last_status is not None else "-",
                        s.last_error or "",
                    ]
                    for s in sources
                ],
            )
        )
        params = {"window": f"last {since_seconds}s, from {since}"}
        counts = {
            "new items": len(new_items),
            "alert hits": len(hits),
            "edition gaps": sum(len(pr.gaps) for pr in pair_results),
            "pending pairs": sum(len(pr.pending) for pr in pair_results),
            "fetch failures": len(failures),
            "sources": len(sources),
        }
        return "\n".join(body), params, counts

    @staticmethod
    def _pair_lines(pr: PairResult) -> list[str]:
        out: list[str] = []
        if len(pr.langs) != 2:
            out.append("Needs items from two language editions before it can be checked.")
            return out
        out.append(
            f"Compared from {pr.overlap_start} ({_overlap_text(pr)}): {pr.matched} matched, "
            f"{len(pr.gaps)} gaps, {len(pr.pending)} pending, "
            f"{pr.skipped_outside_overlap} older than the overlap, {len(pr.unparsed)} unparsed."
        )
        out.append("")
        if not pr.gaps:
            out.append("No confirmed edition gaps.")
        for g in pr.gaps:
            out.append(
                f"- GAP missing in {g.missing_in_lang}: {g.item['title']} "
                f"({g.item['lang']}, first seen {g.item['first_seen_at']}) <{g.item['url']}>"
            )
            out.append(f"  {g.reason}")
        for g in pr.pending:
            out.append(
                f"- pending, not yet in {g.missing_in_lang}: {g.item['title']} "
                f"({g.item['lang']}) <{g.item['url']}>"
            )
            out.append(f"  {g.reason}")
        for r in pr.unparsed:
            out.append(f"- unparsed (no date or type in title/url): {r['title']} <{r['url']}>")
        return out

    def write_digest(self, since_seconds: int = 86400) -> Path:
        body, params, counts = self.digest_markdown(since_seconds)
        return report.write_report(
            TOOL,
            "digest",
            "Official watch digest",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )


def _overlap_text(pr: PairResult) -> str:
    return ", ".join(f"{k} from {v}" for k, v in sorted(pr.overlap.items())) or "no common type"


def _hours(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    if hours < 48:
        return f"{hours:.0f}h"
    return f"{hours / 24:.0f}d"
