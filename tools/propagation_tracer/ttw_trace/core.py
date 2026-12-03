"""Tracer Python API. The CLI and the web app call this class in-process."""

from __future__ import annotations

import csv
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from ttw_archiver.core import Archiver

from ttw_core import paths, report, store
from ttw_core.fetch import Fetcher, FetchResult, SharedRateLimiter
from ttw_core.timeutil import iso_z, utcnow
from ttw_trace import TOOL
from ttw_trace.claims import Claim, analyse, extract_claims
from ttw_trace.heuristics import is_wire
from ttw_trace.ledger import (
    KIND_ADDITION,
    KIND_ATTRIBUTION,
    KIND_DUPLICATE,
    KIND_MANUAL,
    KIND_NOT_RELEVANT,
    KIND_OMISSION,
    KIND_QUOTE,
    compare,
    needs_manual_comparison,
)
from ttw_trace.providers.base import Hit, Provider
from ttw_trace.providers.gdelt import HOST as GDELT_HOST
from ttw_trace.providers.gdelt import INTERVAL_SECONDS as GDELT_INTERVAL
from ttw_trace.providers.gdelt import GdeltProvider
from ttw_trace.providers.mediacloud import MediaCloudProvider
from ttw_trace.providers.newsapi import NewsApiProvider
from ttw_trace.relevance import DEFAULT_MIN_RELEVANCE, OriginProfile, assess
from ttw_trace.similarity import (
    DEFAULT_THRESHOLD,
    DuplicateGroup,
    group_duplicates,
    minhash,
    to_hex,
)

MIGRATIONS = Path(__file__).parent / "migrations"

DISCLAIMER = "This ledger is a candidate list for human verification, not a finding."

ORIGIN_IMPORT_HINT = (
    "The origin could not be fetched. Open it in a browser, save it as HTML (complete page),"
    " then run\n  ttw-trace new {url} --slug {slug} --import <saved.html>"
)
PICKUP_IMPORT_HINT = (
    "Manual capture: open the page in a browser, save it as HTML (complete page), then run\n"
    "  ttw-trace import {slug} {url} <saved.html>"
)

LEDGER_KINDS = (KIND_ADDITION, KIND_OMISSION, KIND_ATTRIBUTION, KIND_QUOTE, KIND_MANUAL)
EXCLUSION_KINDS = (KIND_NOT_RELEVANT, KIND_DUPLICATE)
TIMELINE_COLUMNS = [
    "first_seen_utc",
    "hour_utc",
    "lang",
    "country",
    "outlet",
    "url",
    "is_wire",
    "captured",
    "relevant",
    "dup_group",
    "dup_of",
]


class OriginRefused(RuntimeError):
    """The origin could not be captured; carries the manual import instruction."""

    def __init__(self, case: sqlite3.Row, instruction: str) -> None:
        super().__init__(instruction)
        self.case = case
        self.instruction = instruction


@dataclass
class SearchSummary:
    hits: int = 0
    new_pickups: int = 0
    per_provider: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


@dataclass
class CaptureSummary:
    captured: int = 0
    refused: int = 0
    errors: int = 0
    skipped: int = 0
    instructions: list[str] = field(default_factory=list)


@dataclass
class LedgerSummary:
    pickups_compared: int = 0
    additions: int = 0
    omissions: int = 0
    attribution_changes: int = 0
    quotes_not_in_origin: int = 0
    manual_comparison_required: int = 0
    recurring_additions: list[tuple[str, int]] = field(default_factory=list)
    not_relevant: int = 0
    duplicate_groups: int = 0
    duplicates: int = 0
    representatives: int = 0


@dataclass
class GroupSummary:
    """A duplicate group as the report shows it."""

    group: int
    representative_id: int
    representative_outlet: str
    member_ids: list[int]
    outlets: list[str]
    is_wire: bool
    agency: str | None
    label: str


def _url_key(url: str) -> str:
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    path = parts.path.rstrip("/")
    return f"{host}{path}" + (f"?{parts.query}" if parts.query else "")


def default_fetcher() -> Fetcher:
    return Fetcher(limiter=SharedRateLimiter(host_intervals={GDELT_HOST: GDELT_INTERVAL}))


class Tracer:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        fetcher: Fetcher | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
        providers: list[Provider] | None = None,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._fetcher = fetcher
        self._now = now
        self.arch = Archiver(conn=self.conn, fetcher=fetcher, data_dir=self.data_dir, now=now)
        self._providers = providers
        self._search_case_id: int | None = None
        self._search_langs = ""
        self._search_days = 0

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
            self.arch._fetcher = self._fetcher
        return self._fetcher

    @property
    def providers(self) -> list[Provider]:
        if self._providers is None:
            self._providers = [
                GdeltProvider(self.fetcher),
                NewsApiProvider(self.fetcher),
                MediaCloudProvider(self.fetcher),
            ]
        for p in self._providers:
            if getattr(p, "sink", None) is None:
                p.sink = self._store_api_capture
        return self._providers

    def now(self) -> datetime:
        return self._now or utcnow()

    def providers_status(self) -> list[tuple[str, bool, str]]:
        return [(p.name, *p.available()) for p in self.providers]

    # cases ---------------------------------------------------------------------------

    def case(self, slug: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM trace_cases WHERE slug = ?", (slug,)).fetchone()

    def _require(self, slug: str) -> sqlite3.Row:
        row = self.case(slug)
        if row is None:
            raise LookupError(f"no case {slug!r}. Use 'ttw-trace new <origin_url> --slug {slug}'.")
        return row

    def cases(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT c.*,
                      (SELECT COUNT(*) FROM trace_pickups p WHERE p.case_id = c.id) AS n_pickups,
                      (SELECT COUNT(*) FROM trace_pickups p
                        WHERE p.case_id = c.id AND p.capture_id IS NOT NULL) AS n_captured,
                      (SELECT COUNT(*) FROM trace_claims k WHERE k.case_id = c.id) AS n_claims
               FROM trace_cases c ORDER BY c.id"""
        ).fetchall()

    def new_case(
        self,
        origin_url: str,
        slug: str,
        import_file: Path | None = None,
        browser: bool = False,
    ) -> sqlite3.Row:
        """Register a case (idempotent on slug), capture the origin, extract its claims."""
        case = self.case(slug)
        if case is None:
            self.conn.execute(
                "INSERT INTO trace_cases(slug, origin_url, created_at) VALUES (?,?,?)",
                (slug, origin_url, iso_z(self.now())),
            )
            self.conn.commit()
            case = self.case(slug)
        elif _url_key(case["origin_url"]) != _url_key(origin_url):
            raise ValueError(
                f"case {slug!r} already exists with a different origin: {case['origin_url']}"
            )
        if case["origin_capture_id"] is not None and import_file is None:
            return case
        existing = self.arch.resolve(origin_url)
        label = None if existing is not None and existing["label"] else slug
        tracked = self.arch.track(origin_url, label=label)
        if import_file is not None:
            outcome = self.arch.import_file(import_file, origin_url, label=label)
            capture_id = outcome.capture_id
        else:
            outcome = self.arch.capture(tracked, browser=browser or None)
            capture_id = outcome.capture_id
            if not outcome.fetched:
                prev = self._latest_text_capture(tracked["id"])
                if prev is None:
                    raise OriginRefused(case, ORIGIN_IMPORT_HINT.format(url=origin_url, slug=slug))
                capture_id = prev["id"]
        self._set_origin(case["id"], capture_id)
        return self.case(slug)

    def _latest_text_capture(self, tracked_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            """SELECT c.* FROM captures c JOIN archiver_captures ac ON ac.capture_id = c.id
               WHERE ac.tracked_id = ? AND c.text_path IS NOT NULL
               ORDER BY c.captured_at DESC, c.id DESC LIMIT 1""",
            (tracked_id,),
        ).fetchone()

    def _set_origin(self, case_id: int, capture_id: int) -> None:
        cap = store.get_capture(self.conn, capture_id)
        if cap is None or not cap["text_path"]:
            raise RuntimeError(f"capture {capture_id} has no extracted text")
        lang = cap["lang"] or "en"
        text = self._read_text(cap)
        claims = extract_claims(text, lang)
        self.conn.execute("DELETE FROM trace_claims WHERE case_id = ?", (case_id,))
        self.conn.executemany(
            "INSERT INTO trace_claims(case_id, claim_id, text, entities_json) VALUES (?,?,?,?)",
            [(case_id, c.claim_id, c.text, c.entities_json()) for c in claims],
        )
        self.conn.execute(
            "UPDATE trace_cases SET origin_capture_id = ?, origin_lang = ? WHERE id = ?",
            (capture_id, lang, case_id),
        )
        self.conn.commit()

    def _read_text(self, capture: sqlite3.Row) -> str:
        if not capture["text_path"]:
            return ""
        return (self.data_dir / capture["text_path"]).read_text(encoding="utf-8")

    def origin_text(self, slug: str) -> str:
        case = self._require(slug)
        if case["origin_capture_id"] is None:
            return ""
        cap = store.get_capture(self.conn, case["origin_capture_id"])
        return self._read_text(cap) if cap else ""

    def claims(self, slug: str) -> list[sqlite3.Row]:
        case = self._require(slug)
        return self.conn.execute(
            "SELECT * FROM trace_claims WHERE case_id = ? ORDER BY claim_id", (case["id"],)
        ).fetchall()

    # search ----------------------------------------------------------------------------

    def _store_api_capture(self, result: FetchResult, note: str) -> int:
        """Store a provider API response as a raw capture (no text extraction)."""
        ext = store.ext_for(result.content_type, result.final_url)
        if ext == "bin":
            ext = "json"
        raw_abs = store.raw_path_for(TOOL, result.sha256, ext, result.captured_at, self.data_dir)
        store.write_raw(raw_abs, result.body)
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
                headers_json=store.headers_to_json(result.headers) if result.headers else None,
                note=note,
            ),
        )
        if self._search_case_id is not None:
            provider = note.split(" ", 1)[0]
            self.conn.execute(
                """INSERT INTO trace_searches(case_id, provider, query, langs, days, capture_id,
                                              status, ran_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    self._search_case_id,
                    provider,
                    note,
                    self._search_langs,
                    self._search_days,
                    capture_id,
                    result.status,
                    result.captured_at,
                ),
            )
            self.conn.commit()
        return capture_id

    def search(
        self, slug: str, terms: list[str], langs: list[str] | None = None, days: int = 7
    ) -> SearchSummary:
        case = self._require(slug)
        langs = list(langs or ["en"])
        terms = [t for t in terms if t and t.strip()]
        summary = SearchSummary()
        if not terms:
            summary.errors.append("no search terms given")
            return summary
        self._search_case_id = case["id"]
        self._search_langs = ",".join(langs)
        self._search_days = days
        try:
            for p in self.providers:
                ok, _ = p.available()
                if not ok:
                    continue
                outcome = p.search(terms, langs, days, self.now())
                summary.errors.extend(outcome.errors)
                summary.per_provider[p.name] = len(outcome.hits)
                summary.hits += len(outcome.hits)
                for hit in outcome.hits:
                    if self._add_pickup(case, hit):
                        summary.new_pickups += 1
        finally:
            self._search_case_id = None
        return summary

    def _add_pickup(self, case: sqlite3.Row, hit: Hit) -> bool:
        """Insert a pickup if new; refresh first-seen if an earlier time arrives. Returns
        True when a row was created. The origin URL itself is never a pickup."""
        if _url_key(hit.url) == _url_key(case["origin_url"]):
            return False
        existing = self.conn.execute(
            "SELECT * FROM trace_pickups WHERE case_id = ? AND url = ?", (case["id"], hit.url)
        ).fetchone()
        wire, _ = is_wire(title=hit.title, outlet=hit.outlet)
        if existing is None:
            self.conn.execute(
                """INSERT INTO trace_pickups(case_id, url, title, outlet, lang, lang_rule, country,
                                             first_seen_utc, source_provider, is_wire, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    case["id"],
                    hit.url,
                    hit.title,
                    hit.outlet,
                    hit.lang,
                    hit.lang_rule,
                    hit.country,
                    hit.first_seen_utc,
                    hit.provider,
                    int(wire),
                    iso_z(self.now()),
                ),
            )
            self.conn.commit()
            return True
        if hit.first_seen_utc and (
            existing["first_seen_utc"] is None or hit.first_seen_utc < existing["first_seen_utc"]
        ):
            self.conn.execute(
                "UPDATE trace_pickups SET first_seen_utc = ? WHERE id = ?",
                (hit.first_seen_utc, existing["id"]),
            )
            self.conn.commit()
        return False

    def pickups(self, slug: str) -> list[sqlite3.Row]:
        case = self._require(slug)
        return self.conn.execute(
            """SELECT p.*, c.status AS capture_status, c.note AS capture_note,
                      c.text_path AS capture_text_path, c.captured_at
               FROM trace_pickups p LEFT JOIN captures c ON c.id = p.capture_id
               WHERE p.case_id = ?
               ORDER BY p.first_seen_utc IS NULL, p.first_seen_utc, p.id""",
            (case["id"],),
        ).fetchall()

    def searches(self, slug: str) -> list[sqlite3.Row]:
        case = self._require(slug)
        return self.conn.execute(
            "SELECT * FROM trace_searches WHERE case_id = ? ORDER BY id", (case["id"],)
        ).fetchall()

    # capture ---------------------------------------------------------------------------

    def _after_capture(self, pickup: sqlite3.Row, capture_id: int) -> None:
        cap = store.get_capture(self.conn, capture_id)
        lang = pickup["lang"]
        wire = bool(pickup["is_wire"])
        if cap is not None and cap["text_path"]:
            text = self._read_text(cap)
            if not lang:
                lang = cap["lang"]
            if not wire:
                wire, _ = is_wire(text=text, title=pickup["title"], outlet=pickup["outlet"])
        self.conn.execute(
            "UPDATE trace_pickups SET capture_id = ?, lang = ?, is_wire = ? WHERE id = ?",
            (capture_id, lang, int(wire), pickup["id"]),
        )
        self.conn.commit()

    def capture(self, slug: str, limit: int | None = None, browser: bool = False) -> CaptureSummary:
        """Fetch every pickup without a capture, through the archiver. Resumable.
        browser=True renders each page in a headless browser (DOM plus screenshot)."""
        case = self._require(slug)
        if browser:
            # checked once: a browser that cannot run must not be recorded as one failed
            # capture per pending item, which would mark every one of them as done
            self.arch.browser.require()
        summary = CaptureSummary()
        pending: list[sqlite3.Row] = []
        for p in self.pickups(slug):
            if p["capture_id"] is not None:
                summary.skipped += 1
            else:
                pending.append(p)
        if limit is not None:
            pending = pending[:limit]
        for p in pending:
            existing = self.arch.resolve(p["url"])
            label = None if existing is not None and existing["label"] else case["slug"]
            tracked = self.arch.track(p["url"], label=label)
            outcome = self.arch.capture(tracked, browser=browser or None)
            self._after_capture(p, outcome.capture_id)
            if outcome.fetched:
                summary.captured += 1
            elif outcome.kind == "refusal":
                summary.refused += 1
                summary.instructions.append(
                    PICKUP_IMPORT_HINT.format(slug=case["slug"], url=p["url"])
                )
            else:
                summary.errors += 1
        return summary

    def add_pickup(
        self,
        slug: str,
        url: str,
        first_seen_utc: str | None = None,
        lang: str | None = None,
        country: str | None = None,
    ) -> sqlite3.Row:
        """Register a pickup found by hand (provider 'manual'). Idempotent on URL; an
        existing row keeps its provider and only gains the fields it was missing."""
        case = self._require(slug)
        if _url_key(url) == _url_key(case["origin_url"]):
            raise ValueError("the origin URL cannot be a pickup of itself")
        existing = self.conn.execute(
            "SELECT * FROM trace_pickups WHERE case_id = ? AND url = ?", (case["id"], url)
        ).fetchone()
        if existing is None:
            outlet = _url_key(url).split("/")[0]
            wire, _ = is_wire(outlet=outlet)
            self.conn.execute(
                """INSERT INTO trace_pickups(case_id, url, outlet, lang, country, first_seen_utc,
                                             source_provider, is_wire, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    case["id"],
                    url,
                    outlet,
                    lang,
                    country,
                    first_seen_utc,
                    "manual",
                    int(wire),
                    iso_z(self.now()),
                ),
            )
        else:
            self.conn.execute(
                """UPDATE trace_pickups SET first_seen_utc = COALESCE(first_seen_utc, ?),
                       lang = COALESCE(lang, ?), country = COALESCE(country, ?) WHERE id = ?""",
                (first_seen_utc, lang, country, existing["id"]),
            )
        self.conn.commit()
        return self.conn.execute(
            "SELECT * FROM trace_pickups WHERE case_id = ? AND url = ?", (case["id"], url)
        ).fetchone()

    def import_pickup(self, slug: str, url: str, file: Path) -> sqlite3.Row:
        """Enter a browser-saved copy of a pickup. Registers the pickup if it is unknown."""
        case = self._require(slug)
        pickup = self.add_pickup(slug, url)
        existing = self.arch.resolve(url)
        label = None if existing is not None and existing["label"] else case["slug"]
        outcome = self.arch.import_file(file, url, label=label)
        self._after_capture(pickup, outcome.capture_id)
        return self.conn.execute(
            "SELECT * FROM trace_pickups WHERE id = ?", (pickup["id"],)
        ).fetchone()

    # ledger ----------------------------------------------------------------------------

    def build_ledger(
        self,
        slug: str,
        min_shared_entities: int = 2,
        min_relevance: int = DEFAULT_MIN_RELEVANCE,
        require_anchor: bool = True,
        dup_threshold: float = DEFAULT_THRESHOLD,
    ) -> LedgerSummary:
        """Rebuild the mutation ledger for every captured pickup. Deterministic, so the
        previous ledger for the case is replaced rather than appended to.

        Three passes: duplicate grouping (MinHash over the captured texts; only the
        earliest member of a group is compared), the relevance gate (a pickup that
        shares fewer than min_relevance origin entities, or carries no anchor when
        require_anchor is set, gets one not_relevant row), then the comparisons."""
        case = self._require(slug)
        if case["origin_capture_id"] is None:
            raise LookupError("origin not captured yet; run 'ttw-trace new' (with --import)")
        origin_lang = case["origin_lang"] or "en"
        origin_text = self.origin_text(slug)
        origin_claims = [Claim.from_row(r) for r in self.claims(slug)]
        origin_sentences = analyse(origin_text, origin_lang)
        profile = OriginProfile.build(origin_claims, origin_text, case["origin_url"])
        self.conn.execute(
            "DELETE FROM trace_ledger WHERE pickup_id IN "
            "(SELECT id FROM trace_pickups WHERE case_id = ?)",
            (case["id"],),
        )
        summary = LedgerSummary()
        created = iso_z(self.now())

        # Pass 1: texts, signatures and duplicate groups.
        texts: dict[int, str] = {}
        pickups = [p for p in self.pickups(slug) if p["capture_text_path"]]
        for p in pickups:
            texts[p["id"]] = self._read_text(store.get_capture(self.conn, p["capture_id"]))
        groups = self._group_duplicates(case["id"], pickups, texts, dup_threshold)
        dup_of: dict[int, tuple[int, float, int]] = {}
        for n, g in enumerate(groups, start=1):
            for m in g.members:
                if m != g.representative:
                    dup_of[m] = (g.representative, g.similarity[m], n)
        outlet_of = {p["id"]: p["outlet"] for p in pickups}
        labels = {n: gs.label for n, gs in enumerate(self.duplicate_groups(slug), start=1)}
        summary.duplicate_groups = len(groups)
        summary.duplicates = len(dup_of)
        summary.representatives = len(pickups) - len(dup_of)

        for p in pickups:
            text = texts[p["id"]]
            cross = needs_manual_comparison(origin_lang, p["lang"])
            sentences = analyse(text, p["lang"] or origin_lang)
            # Pass 2: relevance, stored for every pickup with text; the gate applies
            # within the origin language only (cross-language matching is phase 2).
            rel = assess(profile, text, sentences, min_relevance, require_anchor)
            self.conn.execute(
                """UPDATE trace_pickups SET relevance_shared = ?, relevance_score = ?,
                       relevant = ?, relevance_detail = ? WHERE id = ?""",
                (rel.shared, rel.score, None if cross else int(rel.relevant), rel.detail, p["id"]),
            )
            if p["id"] in dup_of:
                rep, sim, n = dup_of[p["id"]]
                entries = [
                    (
                        KIND_DUPLICATE,
                        None,
                        None,
                        f"duplicate of pickup {rep} ({outlet_of[rep]}), estimated Jaccard "
                        f"{sim:.2f}; group {n}: {labels.get(n, '')}",
                        None,
                    )
                ]
            elif not cross and not rel.relevant:
                entries = [(KIND_NOT_RELEVANT, None, None, rel.detail, None)]
                summary.not_relevant += 1
            elif cross:
                summary.pickups_compared += 1
                entries = [
                    (
                        KIND_MANUAL,
                        None,
                        None,
                        f"pickup language {p['lang'] or 'unknown'} differs from origin "
                        f"{origin_lang}; cross-language comparison is phase 2",
                        None,
                    )
                ]
            else:
                # Pass 3: the comparisons, for relevant representatives only.
                summary.pickups_compared += 1
                entries = [
                    (e.kind, e.origin_claim_id, e.pickup_sentence, e.detail, e.entity_norm)
                    for e in compare(
                        origin_claims, origin_sentences, origin_text, sentences, min_shared_entities
                    )
                ]
            self.conn.executemany(
                """INSERT INTO trace_ledger(pickup_id, kind, origin_claim_id, pickup_sentence,
                                            detail, entity_norm, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                [(p["id"], *e, created) for e in entries],
            )
            for kind, *_ in entries:
                if kind == KIND_ADDITION:
                    summary.additions += 1
                elif kind == KIND_OMISSION:
                    summary.omissions += 1
                elif kind == KIND_ATTRIBUTION:
                    summary.attribution_changes += 1
                elif kind == KIND_QUOTE:
                    summary.quotes_not_in_origin += 1
                elif kind == KIND_MANUAL:
                    summary.manual_comparison_required += 1
        self.conn.commit()
        summary.recurring_additions = self.recurring_additions(slug)
        return summary

    def _group_duplicates(
        self,
        case_id: int,
        pickups: list[sqlite3.Row],
        texts: dict[int, str],
        threshold: float,
    ) -> list[DuplicateGroup]:
        """Compute MinHash signatures, group near-identical pickups and store
        minhash, dup_group and dup_of on every pickup of the case."""
        self.conn.execute(
            "UPDATE trace_pickups SET dup_group = NULL, dup_of = NULL, minhash = NULL "
            "WHERE case_id = ?",
            (case_id,),
        )
        items = []
        for p in pickups:
            sig = minhash(texts[p["id"]])
            self.conn.execute(
                "UPDATE trace_pickups SET minhash = ? WHERE id = ?", (to_hex(sig), p["id"])
            )
            items.append((p["id"], p["first_seen_utc"], sig))
        groups = group_duplicates(items, threshold)
        for n, g in enumerate(groups, start=1):
            for m in g.members:
                self.conn.execute(
                    "UPDATE trace_pickups SET dup_group = ?, dup_of = ? WHERE id = ?",
                    (n, None if m == g.representative else g.representative, m),
                )
        self.conn.commit()
        return groups

    def duplicate_groups(self, slug: str) -> list[GroupSummary]:
        """The duplicate groups of a case as stored by the last ledger build, with the
        wire flag and a readable label ("Reuters copy carried by 4 outlets")."""
        members: dict[int, list[sqlite3.Row]] = {}
        for p in self.pickups(slug):
            if p["dup_group"] is not None:
                members.setdefault(p["dup_group"], []).append(p)
        out: list[GroupSummary] = []
        for n in sorted(members):
            rows = members[n]
            rep = next((p for p in rows if p["dup_of"] is None), rows[0])
            outlets = sorted({p["outlet"] or "" for p in rows})
            wire = any(p["is_wire"] for p in rows)
            agency = self._wire_agency(rep) if wire else None
            n_urls = len(rows)
            if wire:
                who = f"{agency or 'wire'} copy"
            else:
                who = "same text"
            if len(outlets) > 1:
                label = f"{who} carried by {len(outlets)} outlets"
                if n_urls > len(outlets):
                    label += f" ({n_urls} URLs)"
            else:
                label = f"{who} at {n_urls} URLs on {outlets[0] or 'unknown outlet'}"
            out.append(
                GroupSummary(
                    group=n,
                    representative_id=rep["id"],
                    representative_outlet=rep["outlet"] or "",
                    member_ids=[p["id"] for p in rows],
                    outlets=outlets,
                    is_wire=wire,
                    agency=agency,
                    label=label,
                )
            )
        return out

    def _wire_agency(self, p: sqlite3.Row) -> str | None:
        text = ""
        if p["capture_id"]:
            text = self._read_text(store.get_capture(self.conn, p["capture_id"]))
        _, reason = is_wire(text=text, title=p["title"], outlet=p["outlet"])
        if not reason:
            return None
        agency = reason.split(": ", 1)[1]
        return agency.capitalize() if agency.islower() else agency

    def relevance(self, slug: str) -> list[sqlite3.Row]:
        """Per-pickup relevance and grouping columns as stored by the last ledger build."""
        case = self._require(slug)
        return self.conn.execute(
            """SELECT id, outlet, url, lang, country, first_seen_utc, is_wire, capture_id,
                      relevance_shared, relevance_score, relevant, relevance_detail,
                      dup_group, dup_of
               FROM trace_pickups WHERE case_id = ?
               ORDER BY first_seen_utc IS NULL, first_seen_utc, id""",
            (case["id"],),
        ).fetchall()

    def recurring_additions(self, slug: str, min_pickups: int = 2) -> list[tuple[str, int]]:
        case = self._require(slug)
        rows = self.conn.execute(
            """SELECT l.entity_norm AS norm, COUNT(DISTINCT l.pickup_id) AS n
               FROM trace_ledger l JOIN trace_pickups p ON p.id = l.pickup_id
               WHERE p.case_id = ? AND l.kind = ? AND l.entity_norm IS NOT NULL
               GROUP BY l.entity_norm HAVING n >= ? ORDER BY n DESC, l.entity_norm""",
            (case["id"], KIND_ADDITION, min_pickups),
        ).fetchall()
        return [(r["norm"], r["n"]) for r in rows]

    def ledger_rows(self, slug: str, pickup_id: int | None = None) -> list[sqlite3.Row]:
        case = self._require(slug)
        sql = """SELECT l.*, p.url, p.outlet, p.lang FROM trace_ledger l
                 JOIN trace_pickups p ON p.id = l.pickup_id WHERE p.case_id = ?"""
        args: list[object] = [case["id"]]
        if pickup_id is not None:
            sql += " AND l.pickup_id = ?"
            args.append(pickup_id)
        sql += " ORDER BY l.pickup_id, l.kind, l.id"
        return self.conn.execute(sql, args).fetchall()

    # timeline --------------------------------------------------------------------------

    @staticmethod
    def _captured_state(p: sqlite3.Row) -> str:
        if p["capture_id"] is None:
            return "no"
        note = p["capture_note"] or ""
        if note.startswith("refused"):
            return "refused"
        if note.startswith("error"):
            return "error"
        return "yes" if p["capture_text_path"] else "no"

    def timeline_rows(self, slug: str) -> list[dict]:
        rows = []
        for p in self.pickups(slug):
            seen = p["first_seen_utc"]
            rows.append(
                {
                    "first_seen_utc": seen or "",
                    "hour_utc": (seen[:13] + ":00Z") if seen else "",
                    "lang": p["lang"] or "",
                    "country": p["country"] or "",
                    "outlet": p["outlet"] or "",
                    "url": p["url"],
                    "is_wire": "yes" if p["is_wire"] else "no",
                    "captured": self._captured_state(p),
                    "relevant": _yes_no(p["relevant"]),
                    "dup_group": "" if p["dup_group"] is None else str(p["dup_group"]),
                    "dup_of": "" if p["dup_of"] is None else str(p["dup_of"]),
                }
            )
        return rows

    def timeline_markdown(self, slug: str) -> str:
        rows = self.timeline_rows(slug)
        body = ["## Pickups by first-seen time", ""]
        if not rows:
            body.append("No pickups yet. Run 'ttw-trace search' first.")
            return "\n".join(body)
        cells = [[r[h] for h in TIMELINE_COLUMNS] for r in rows]
        body.append(report.table(TIMELINE_COLUMNS, cells))
        body += ["", "## Pickups per hour (UTC)", ""]
        per_hour = Counter(r["hour_utc"] or "(no first-seen time)" for r in rows)
        body.append(report.table(["hour_utc", "pickups"], sorted(per_hour.items())))
        return "\n".join(body)

    def write_timeline(self, slug: str) -> tuple[Path, Path]:
        case = self._require(slug)
        rows = self.timeline_rows(slug)
        md_path = report.write_report(
            TOOL,
            f"{slug}-timeline",
            f"Propagation timeline: {slug}",
            self.timeline_markdown(slug),
            params={"origin": case["origin_url"]},
            counts={
                "pickups": len(rows),
                "wire copies": sum(1 for r in rows if r["is_wire"] == "yes"),
                "not relevant": sum(1 for r in rows if r["relevant"] == "no" and not r["dup_of"]),
                "duplicates": sum(1 for r in rows if r["dup_of"]),
            },
            run_at=self.now(),
            data_dir=self.data_dir,
        )
        csv_path = md_path.with_suffix(".csv")
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=TIMELINE_COLUMNS)
            w.writeheader()
            w.writerows(rows)
        return md_path, csv_path

    # report ----------------------------------------------------------------------------

    def report_markdown(self, slug: str) -> tuple[str, dict, dict]:
        case = self._require(slug)
        pickups = self.pickups(slug)
        claims = self.claims(slug)
        ledger = self.ledger_rows(slug)
        by_pickup: dict[int, list[sqlite3.Row]] = {}
        for r in ledger:
            by_pickup.setdefault(r["pickup_id"], []).append(r)

        body: list[str] = [f"**{DISCLAIMER}**", ""]
        body += ["## Origin", ""]
        origin_cap = (
            store.get_capture(self.conn, case["origin_capture_id"])
            if case["origin_capture_id"]
            else None
        )
        body.append(f"- URL: <{case['origin_url']}>")
        if origin_cap is not None:
            body.append(
                f"- Archiver capture {origin_cap['id']}, captured {origin_cap['captured_at']}, "
                f"status {_status_label(origin_cap['status'])}, "
                f"sha256 {origin_cap['sha256'][:12]}, language {case['origin_lang']}"
            )
        else:
            body.append("- Not captured yet.")
        body.append(f"- Claims extracted: {len(claims)}")
        body.append("")

        body += ["## Providers", ""]
        for name, ok, reason in self.providers_status():
            body.append(f"- {name}: {'available' if ok else 'unavailable'} ({reason})")
        body.append("")

        searches = self.searches(slug)
        body += ["## Search log", ""]
        if searches:
            body.append(
                report.table(
                    ["ran at (UTC)", "provider", "request", "status", "capture"],
                    [
                        [s["ran_at"], s["provider"], s["query"], s["status"], s["capture_id"]]
                        for s in searches
                    ],
                )
            )
        else:
            body.append("No searches run yet.")
        body.append("")

        body += ["## Pickups by language and country", ""]
        by_lang = Counter(p["lang"] or "unknown" for p in pickups)
        by_country = Counter(p["country"] or "unknown" for p in pickups)
        body.append(report.table(["language", "pickups"], sorted(by_lang.items())))
        body.append("")
        body.append(
            report.table(
                ["country", "pickups"], sorted(by_country.items(), key=lambda kv: (-kv[1], kv[0]))
            )
        )
        body.append("")
        states = Counter(self._captured_state(p) for p in pickups)
        body.append(
            "Capture state: "
            + ", ".join(f"{k} {v}" for k, v in sorted(states.items()))
            + f"; wire copies flagged: {sum(1 for p in pickups if p['is_wire'])}."
        )
        body.append("")

        body += [self.timeline_markdown(slug), ""]

        body += ["## Excluded from the ledger", ""]
        body.append(
            "Pickups below were captured but not compared with the origin: they share "
            "too few origin entities or carry none of the origin's words, or they repeat "
            "another pickup's text. Duplicate groups keep their earliest member as the "
            "representative."
        )
        body.append("")
        # duplicates are listed with their group below, whatever their own relevance
        not_relevant = [p for p in pickups if p["relevant"] == 0 and p["dup_of"] is None]
        body += ["### Not relevant", ""]
        if not_relevant:
            body.append(
                report.table(
                    ["pickup", "outlet", "shared", "top share", "detail"],
                    [
                        [
                            p["id"],
                            p["outlet"],
                            p["relevance_shared"],
                            _fmt_score(p["relevance_score"]),
                            _clip(p["relevance_detail"], 400),
                        ]
                        for p in not_relevant
                    ],
                )
            )
        else:
            body.append("None.")
        body.append("")
        groups = self.duplicate_groups(slug)
        body += ["### Duplicate groups", ""]
        if groups:
            by_id = {p["id"]: p for p in pickups}
            for g in groups:
                body.append(f"- Group {g.group}: {g.label}")
                for m in g.member_ids:
                    p = by_id[m]
                    role = "representative"
                    if m != g.representative_id:
                        role = f"duplicate of {g.representative_id}"
                    body.append(
                        f"  - pickup {m} {p['outlet']} ({role}, first seen "
                        f"{p['first_seen_utc'] or 'unknown'}): <{p['url']}>"
                    )
        else:
            body.append("None.")
        body.append("")

        body += ["## Mutation ledger", "", DISCLAIMER, ""]
        recurring = self.recurring_additions(slug)
        body += ["### Recurring additions across pickups", ""]
        if recurring:
            forms: dict[str, Counter] = {}
            for r in ledger:
                if r["kind"] == KIND_ADDITION and r["entity_norm"]:
                    forms.setdefault(r["entity_norm"], Counter())[r["detail"]] += 1
            body.append(
                report.table(
                    ["entity (normalised)", "pickups", "surface forms"],
                    [
                        [
                            norm,
                            n,
                            "; ".join(f for f, _ in forms.get(norm, Counter()).most_common(4)),
                        ]
                        for norm, n in recurring
                    ],
                )
            )
        else:
            body.append("No addition appears in two or more pickups.")
        body.append("")

        body += ["### Per-pickup counts", ""]
        body.append(
            "Relevant representatives only; excluded pickups are listed above. "
            "Recurring additions count these pickups only."
        )
        body.append("")
        kinds = list(LEDGER_KINDS)
        rows = []
        compared = {
            pid
            for pid, entries in by_pickup.items()
            if any(e["kind"] not in EXCLUSION_KINDS for e in entries)
        }
        for p in pickups:
            entries = by_pickup.get(p["id"], [])
            if not entries or p["id"] not in compared:
                continue
            c = Counter(e["kind"] for e in entries)
            rows.append([p["id"], p["outlet"], p["lang"], *[c.get(k, 0) for k in kinds]])
        if rows:
            body.append(report.table(["pickup", "outlet", "lang", *kinds], rows))
        else:
            body.append("No ledger rows. Run 'ttw-trace capture' then 'ttw-trace ledger'.")
        body.append("")

        for p in pickups:
            entries = by_pickup.get(p["id"], [])
            if not entries or p["id"] not in compared:
                continue
            body.append(
                f"### Pickup {p['id']}: {p['outlet']} "
                f"({p['lang']}, {p['country'] or 'country unknown'})"
            )
            body.append("")
            body.append(f"<{p['url']}>, first seen {p['first_seen_utc'] or 'unknown'}")
            body.append("")
            body.append(
                report.table(
                    ["kind", "origin claim", "pickup sentence", "detail"],
                    [
                        [
                            e["kind"],
                            e["origin_claim_id"] or "",
                            _clip(e["pickup_sentence"]),
                            _clip(e["detail"]),
                        ]
                        for e in entries
                    ],
                )
            )
            body.append("")

        refused = [p for p in pickups if self._captured_state(p) == "refused"]
        body += ["## Refusals and manual imports needed", ""]
        if refused:
            for p in refused:
                body.append(f"- {p['outlet']}: {p['capture_note']}")
                hint = PICKUP_IMPORT_HINT.format(slug=slug, url=p["url"])
                body.append("  " + hint.replace("\n", "\n  "))
        else:
            body.append("None.")
        body.append("")

        body += ["## Origin claims", ""]
        body.append(
            report.table(
                ["id", "claim", "entities"],
                [
                    [c["claim_id"], _clip(c["text"]), _clip(_entities_brief(c["entities_json"]))]
                    for c in claims
                ],
            )
        )

        params = {
            "slug": slug,
            "origin": case["origin_url"],
            "origin language": case["origin_lang"],
            "note": DISCLAIMER,
        }
        counts = {
            "pickups": len(pickups),
            "captured": states.get("yes", 0),
            "refused": states.get("refused", 0),
            "errors": states.get("error", 0),
            "not yet captured": states.get("no", 0),
            "claims": len(claims),
            "not relevant": len(not_relevant),
            "duplicate groups": len(groups),
            "duplicates": sum(len(g.member_ids) - 1 for g in groups),
            "ledger rows": len(ledger),
            "recurring additions": len(recurring),
        }
        return "\n".join(body), params, counts

    def write_report(self, slug: str) -> Path:
        body, params, counts = self.report_markdown(slug)
        return report.write_report(
            TOOL,
            slug,
            f"Propagation trace: {slug}",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )


def _status_label(status: int | None) -> str:
    return str(status) if status is not None else "manual import"


def _yes_no(flag: int | None) -> str:
    if flag is None:
        return ""
    return "yes" if flag else "no"


def _fmt_score(score: float | None) -> str:
    return "" if score is None else f"{score:.2f}"


def _clip(text: str | None, limit: int = 240) -> str:
    if not text:
        return ""
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _entities_brief(entities_json: str) -> str:
    try:
        ents = json.loads(entities_json)
    except json.JSONDecodeError:
        return ""
    return "; ".join(f"{e['label']} {e['text']}" for e in ents)
