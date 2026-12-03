"""Citation tracer Python API. The CLI, the web app and the MCP server call this class."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ttw_archiver.core import Archiver
from ttw_story.stories import Stories
from ttw_trace.claims import Claim, extract_claims
from ttw_trace.claims import analyse as nlp_sentences
from ttw_trace.heuristics import is_wire
from ttw_trace.providers.gdelt import HOST as GDELT_HOST
from ttw_trace.providers.gdelt import INTERVAL_SECONDS as GDELT_INTERVAL
from ttw_trace.relevance import DEFAULT_MIN_RELEVANCE, OriginProfile, assess
from ttw_trace.similarity import DEFAULT_THRESHOLD, group_duplicates, to_hex

from ttw_cite import MIGRATIONS, TOOL
from ttw_cite.analyse import (
    CONFIDENCE,
    KIND_ATTRIBUTION,
    KIND_HEADLINE,
    KIND_LINK,
    KIND_RETELL,
    KINDS,
    Edge,
    Target,
    clip,
    compute_generations,
    find_attributions,
    find_headlines,
    find_links,
    find_retell,
    find_urls_in_text,
    page_title,
    parse_html,
    signature,
)
from ttw_cite.outlets import aliases_for, outlet_name
from ttw_cite.providers.base import Candidate, OriginInfo, Provider, dedupe
from ttw_cite.providers.brave import BraveProvider
from ttw_cite.providers.gdelt import GdeltProvider
from ttw_cite.providers.google_cse import GoogleCseProvider
from ttw_cite.providers.local import LocalProvider
from ttw_cite.providers.outlinks import extract_outlinks
from ttw_cite.urls import bare_key, domain_of, is_social, normalise, same_page
from ttw_core import paths, report, store
from ttw_core.fetch import Fetcher, FetchResult, SharedRateLimiter
from ttw_core.timeutil import iso_z, utcnow
from ttw_core.timeutil import normalise as norm_time

DISCLAIMER = (
    "Citation edges are confirmed from captured HTML and text; retellings without "
    "attribution are candidates for human verification, not findings."
)
ORIGIN_IMPORT_HINT = (
    "The origin could not be fetched. Open it in a browser, save it as HTML (complete page),"
    " then run\n  ttw-cite new {slug} --title ... --origin {url} --import <saved.html>"
)
CANDIDATE_IMPORT_HINT = (
    "Manual capture: open the page in a browser, save it as HTML (complete page), then run\n"
    "  ttw-cite import {slug} {url} <saved.html>"
)
PROVIDER_NAMES = ("gdelt", "local", "brave", "google_cse")
DEFAULT_PROVIDERS = ("gdelt", "local", "brave", "google_cse")
STATUS_FOUND, STATUS_CAPTURED, STATUS_REFUSED, STATUS_ERROR, STATUS_EXCLUDED = (
    "found",
    "captured",
    "refused",
    "error",
    "excluded",
)
EDGE_COLUMNS = [
    "candidate_id",
    "candidate_url",
    "candidate_outlet",
    "generation",
    "target_kind",
    "target_id",
    "target_url",
    "kind",
    "confidence",
    "evidence",
]
_DASHES = chr(0x2013) + chr(0x2014)  # en and em dash, kept out of the source as literals
_TITLE_SUFFIX = re.compile(r"\s+[|" + _DASHES + r"-]\s+[^|" + _DASHES + r"-]{1,40}$")


class OriginRefused(RuntimeError):
    def __init__(self, case: sqlite3.Row, url: str, instruction: str) -> None:
        super().__init__(instruction)
        self.case = case
        self.url = url
        self.instruction = instruction


@dataclass
class DiscoverSummary:
    candidates_found: int = 0
    new: int = 0
    per_provider: dict[str, int] = field(default_factory=dict)
    searches: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class CaptureSummary:
    captured: int = 0
    refused: int = 0
    errors: int = 0
    skipped: int = 0
    instructions: list[str] = field(default_factory=list)


@dataclass
class AnalyseSummary:
    analysed: int = 0
    linked: int = 0
    headline: int = 0
    attributed: int = 0
    retold: int = 0
    excluded: int = 0
    orphans: int = 0
    duplicate_groups: int = 0
    max_generation: int = 0
    story_links: int = 0
    story_slug: str | None = None


@dataclass
class GroupSummary:
    group: int
    representative_id: int
    member_ids: list[int]
    outlets: list[str]
    is_wire: bool
    label: str


def default_fetcher() -> Fetcher:
    return Fetcher(limiter=SharedRateLimiter(host_intervals={GDELT_HOST: GDELT_INTERVAL}))


def extract_headline(raw_html: bytes | str | None, text: str) -> str | None:
    """og:title, else <title> without a trailing ' | Site' segment, else the first line."""
    tree = parse_html(raw_html) if raw_html else None
    if tree is not None:
        for xp in ('//meta[@property="og:title"]/@content', "//title/text()"):
            vals = tree.xpath(xp)
            if vals and str(vals[0]).strip():
                title = " ".join(str(vals[0]).split())
                return _TITLE_SUFFIX.sub("", title) or title
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:200]
    return None


def extract_published(raw_html: bytes | str | None) -> str | None:
    tree = parse_html(raw_html) if raw_html else None
    if tree is None:
        return None
    for xp in (
        '//meta[@property="article:published_time"]/@content',
        '//meta[@name="article:published_time"]/@content',
        '//meta[@property="article:published"]/@content',
        '//meta[@itemprop="datePublished"]/@content',
        '//meta[@name="pubdate"]/@content',
        '//meta[@name="publishdate"]/@content',
        '//meta[@name="date"]/@content',
        '//meta[@name="DC.date.issued"]/@content',
        '//meta[@name="parsely-pub-date"]/@content',
        '//meta[@name="sailthru.date"]/@content',
        '//meta[@property="og:published_time"]/@content',
        "//time[@datetime]/@datetime",
    ):
        vals = tree.xpath(xp)
        if vals:
            when = norm_time(str(vals[0]).strip())
            if when:
                return when
    raw = raw_html.decode("utf-8", "replace") if isinstance(raw_html, bytes) else raw_html
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', raw)
    return norm_time(m.group(1)) if m else None


class CitationTracer:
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
                LocalProvider(self.conn, self.data_dir),
                BraveProvider(self.fetcher),
                GoogleCseProvider(self.fetcher),
            ]
        for p in self._providers:
            if getattr(p, "sink", None) is None and p.name != "local":
                p.sink = self._store_api_capture
        return self._providers

    def now(self) -> datetime:
        return self._now or utcnow()

    def providers_status(self) -> list[tuple[str, bool, str]]:
        return [(p.name, *p.available()) for p in self.providers]

    # cases -----------------------------------------------------------------------------

    def case(self, slug: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM cite_cases WHERE slug = ?", (slug,)).fetchone()

    def _require(self, slug: str) -> sqlite3.Row:
        row = self.case(slug)
        if row is None:
            raise LookupError(
                f"no case {slug!r}. Use 'ttw-cite new {slug} --title ... --origin URL'."
            )
        return row

    def cases(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT c.*,
                      (SELECT COUNT(*) FROM cite_origins o WHERE o.case_id = c.id) AS n_origins,
                      (SELECT COUNT(*) FROM cite_candidates k
                        WHERE k.case_id = c.id) AS n_candidates,
                      (SELECT COUNT(DISTINCT e.candidate_id) FROM cite_edges e
                        WHERE e.case_id = c.id) AS n_confirmed,
                      (SELECT MAX(k.generation) FROM cite_candidates k
                        WHERE k.case_id = c.id) AS max_generation
               FROM cite_cases c ORDER BY c.id"""
        ).fetchall()

    def new_case(
        self,
        slug: str,
        title: str,
        origins: list[str],
        import_file: Path | str | None = None,
        notes: str | None = None,
    ) -> sqlite3.Row:
        """Register a case (idempotent on slug) and capture its origins through the
        archiver. import_file is a browser-saved copy of the first origin."""
        slug = slug.strip()
        if not slug or "/" in slug or " " in slug:
            raise ValueError("A slug is one word without slashes, for example ai-ship-cite.")
        if not title or not title.strip():
            raise ValueError("A title is needed.")
        origins = [u.strip() for u in origins if u and u.strip()]
        if not origins:
            raise ValueError("At least one origin URL is needed.")
        for u in origins:
            if not u.startswith(("http://", "https://")):
                raise ValueError(f"not an http(s) URL: {u}")
        case = self.case(slug)
        if case is None:
            self.conn.execute(
                "INSERT INTO cite_cases(slug, title, created_at, notes) VALUES (?,?,?,?)",
                (slug, title.strip(), iso_z(self.now()), (notes or "").strip() or None),
            )
            self.conn.commit()
        for i, url in enumerate(origins):
            self.add_origin(slug, url, import_file=import_file if i == 0 else None)
        return self.case(slug)

    # origins ---------------------------------------------------------------------------

    def origins(self, slug: str) -> list[sqlite3.Row]:
        case = self._require(slug)
        return self.conn.execute(
            """SELECT o.*, c.captured_at, c.text_path, c.raw_path, c.lang
               FROM cite_origins o LEFT JOIN captures c ON c.id = o.capture_id
               WHERE o.case_id = ? ORDER BY o.id""",
            (case["id"],),
        ).fetchall()

    def _origin_by_norm(self, case_id: int, url_norm: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM cite_origins WHERE case_id = ? AND url_norm = ?", (case_id, url_norm)
        ).fetchone()

    def _latest_text_capture(self, tracked_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            """SELECT c.* FROM captures c JOIN archiver_captures ac ON ac.capture_id = c.id
               WHERE ac.tracked_id = ? AND c.text_path IS NOT NULL
               ORDER BY c.captured_at DESC, c.id DESC LIMIT 1""",
            (tracked_id,),
        ).fetchone()

    def add_origin(
        self,
        slug: str,
        url: str,
        outlet_aliases: list[str] | None = None,
        import_file: Path | str | None = None,
        browser: bool = False,
    ) -> sqlite3.Row:
        """Add an origin (idempotent on normalised URL), capture it and extract its outlet,
        headline and publish time. Extra outlet names extend the attribution matcher."""
        case = self._require(slug)
        url = url.strip()
        url_norm = normalise(url)
        existing = self._origin_by_norm(case["id"], url_norm)
        aliases = [a.strip() for a in (outlet_aliases or []) if a and a.strip()]
        if existing is not None:
            if aliases:
                have = json.loads(existing["outlet_aliases"] or "[]")
                merged = have + [a for a in aliases if a not in have]
                self.conn.execute(
                    "UPDATE cite_origins SET outlet_aliases = ? WHERE id = ?",
                    (json.dumps(merged, ensure_ascii=False), existing["id"]),
                )
                self.conn.commit()
            if existing["capture_id"] is not None and import_file is None:
                # no re-fetch: refresh the headline and publish time from the stored capture
                cap = store.get_capture(self.conn, existing["capture_id"])
                raw, text = self._read_raw(cap), self._read_text(cap)
                self.conn.execute(
                    "UPDATE cite_origins SET headline = ?, published_at = ? WHERE id = ?",
                    (extract_headline(raw, text), extract_published(raw), existing["id"]),
                )
                self.conn.commit()
                return self._origin_by_norm(case["id"], url_norm)
        # the same page may already be a candidate of this case; an origin wins
        self.conn.execute(
            "DELETE FROM cite_edges WHERE candidate_id IN "
            "(SELECT id FROM cite_candidates WHERE case_id = ? AND url_norm = ?)",
            (case["id"], url_norm),
        )
        self.conn.execute(
            "DELETE FROM cite_candidates WHERE case_id = ? AND url_norm = ?", (case["id"], url_norm)
        )
        tracked_existing = self.arch.resolve(url)
        label = None if tracked_existing is not None and tracked_existing["label"] else slug
        tracked = self.arch.track(url, label=label)
        if import_file is not None:
            outcome = self.arch.import_file(import_file, url, label=label)
            capture_id = outcome.capture_id
        else:
            outcome = self.arch.capture(tracked, browser=browser or None)
            capture_id = outcome.capture_id
            if not outcome.fetched:
                prev = self._latest_text_capture(tracked["id"])
                if prev is None:
                    if existing is None:
                        self.conn.execute(
                            """INSERT INTO cite_origins(case_id, url, url_norm, tracked_id,
                                   outlet, outlet_aliases, added_at) VALUES (?,?,?,?,?,?,?)""",
                            (
                                case["id"],
                                url,
                                url_norm,
                                tracked["id"],
                                outlet_name(url),
                                json.dumps(aliases, ensure_ascii=False),
                                iso_z(self.now()),
                            ),
                        )
                        self.conn.commit()
                    raise OriginRefused(case, url, ORIGIN_IMPORT_HINT.format(url=url, slug=slug))
                capture_id = prev["id"]
        cap = store.get_capture(self.conn, capture_id)
        raw = self._read_raw(cap)
        text = self._read_text(cap)
        headline = extract_headline(raw, text)
        published = extract_published(raw)
        if existing is None:
            self.conn.execute(
                """INSERT INTO cite_origins(case_id, url, url_norm, tracked_id, capture_id,
                       outlet, headline, published_at, outlet_aliases, added_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    case["id"],
                    url,
                    url_norm,
                    tracked["id"],
                    capture_id,
                    outlet_name(url),
                    headline,
                    published,
                    json.dumps(aliases, ensure_ascii=False),
                    iso_z(self.now()),
                ),
            )
        else:
            self.conn.execute(
                """UPDATE cite_origins SET tracked_id = ?, capture_id = ?, outlet = ?, headline = ?,
                       published_at = ? WHERE id = ?""",
                (tracked["id"], capture_id, outlet_name(url), headline, published, existing["id"]),
            )
        self.conn.commit()
        return self._origin_by_norm(case["id"], url_norm)

    def _origin_infos(self, slug: str) -> list[OriginInfo]:
        out = []
        for o in self.origins(slug):
            text = self._read_text_path(o["text_path"])
            entities = self._top_entities(o, text)
            out.append(
                OriginInfo(
                    id=o["id"],
                    url=o["url"],
                    url_norm=o["url_norm"],
                    outlet=o["outlet"],
                    aliases=aliases_for(o["url"], json.loads(o["outlet_aliases"] or "[]")),
                    headline=o["headline"],
                    entities=entities,
                    text=text,
                )
            )
        return out

    def _claims(self, origin: sqlite3.Row, text: str) -> list[Claim]:
        if not text:
            return []
        return extract_claims(text, origin["lang"] or "en")

    def _top_entities(self, origin: sqlite3.Row, text: str, limit: int = 6) -> list[str]:
        """Most frequent named entities of the origin as surface forms, for queries."""
        claims = self._claims(origin, text)
        profile = OriginProfile.build(claims, text, origin["url"])
        surface: dict[str, Counter] = {}
        for c in claims:
            for e in c.entities:
                if e.norm in profile.entities:
                    surface.setdefault(e.norm, Counter())[e.text] += 1
        out = []
        for norm in profile.top:
            if norm == profile.outlet or norm in ("cnn",) and origin["outlet"] == "CNN":
                continue
            forms = surface.get(norm)
            if forms:
                out.append(forms.most_common(1)[0][0])
            if len(out) >= limit:
                break
        return out

    # candidates ------------------------------------------------------------------------

    def candidates(self, slug: str) -> list[sqlite3.Row]:
        """Candidate rows joined with their capture state, edge kinds and generation."""
        case = self._require(slug)
        return self.conn.execute(
            """SELECT k.*, c.status AS capture_status, c.note AS capture_note,
                      c.text_path AS capture_text_path, c.raw_path AS capture_raw_path,
                      c.captured_at,
                      (SELECT GROUP_CONCAT(DISTINCT e.kind) FROM cite_edges e
                        WHERE e.candidate_id = k.id) AS kinds,
                      (SELECT COUNT(*) FROM cite_edges e WHERE e.candidate_id = k.id) AS n_edges
               FROM cite_candidates k LEFT JOIN captures c ON c.id = k.capture_id
               WHERE k.case_id = ?
               ORDER BY k.first_seen_utc IS NULL, k.first_seen_utc, k.id""",
            (case["id"],),
        ).fetchall()

    def _candidate_by_norm(self, case_id: int, url_norm: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM cite_candidates WHERE case_id = ? AND url_norm = ?", (case_id, url_norm)
        ).fetchone()

    def _add_candidate(self, case: sqlite3.Row, c: Candidate, depth: int = 0) -> bool:
        """Insert a candidate if new (never an origin, never a social post); refresh the
        first-seen time when an earlier one arrives. Returns True when a row was created."""
        url_norm = normalise(c.url)
        if not url_norm or is_social(c.url):
            return False
        if self._is_origin_page(case["id"], c.url):
            return False
        existing = self._candidate_by_norm(case["id"], url_norm)
        if existing is None:
            outlet = c.outlet or domain_of(c.url)
            wire, _ = is_wire(title=c.title, outlet=outlet)
            self.conn.execute(
                """INSERT INTO cite_candidates(case_id, url, url_norm, outlet, title, lang, country,
                       first_seen_utc, source_provider, discovery_query, status, is_wire,
                       outlink_depth, added_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    case["id"],
                    c.url,
                    url_norm,
                    outlet,
                    c.title,
                    c.lang,
                    c.country,
                    c.first_seen_utc,
                    c.provider,
                    c.query,
                    STATUS_FOUND,
                    int(wire),
                    depth,
                    iso_z(self.now()),
                ),
            )
            self.conn.commit()
            return True
        if c.first_seen_utc and (
            existing["first_seen_utc"] is None or c.first_seen_utc < existing["first_seen_utc"]
        ):
            self.conn.execute(
                "UPDATE cite_candidates SET first_seen_utc = ? WHERE id = ?",
                (c.first_seen_utc, existing["id"]),
            )
        if not existing["title"] and c.title:
            self.conn.execute(
                "UPDATE cite_candidates SET title = ? WHERE id = ?", (c.title, existing["id"])
            )
        self.conn.commit()
        return False

    def _is_origin_page(self, case_id: int, url: str) -> bool:
        """An origin, or the same article under another subdomain or query string."""
        rows = self.conn.execute(
            "SELECT url FROM cite_origins WHERE case_id = ?", (case_id,)
        ).fetchall()
        return any(same_page(url, o["url"]) for o in rows)

    def add_candidate(self, slug: str, url: str, note: str | None = None) -> sqlite3.Row:
        """Register a candidate found by hand (provider 'manual'). Idempotent on URL."""
        case = self._require(slug)
        url = url.strip()
        url_norm = normalise(url)
        if not url.startswith(("http://", "https://")) or not url_norm:
            raise ValueError(f"not an http(s) URL: {url}")
        if self._is_origin_page(case["id"], url):
            raise ValueError("that URL is an origin of this case")
        created = self._add_candidate(
            case,
            Candidate(url=url, provider="manual", query=(note or "").strip() or "added by hand"),
        )
        row = self._candidate_by_norm(case["id"], url_norm)
        if not created and note:
            self.conn.execute("UPDATE cite_candidates SET note = ? WHERE id = ?", (note, row["id"]))
            self.conn.commit()
            row = self._candidate_by_norm(case["id"], url_norm)
        return row

    # discovery -------------------------------------------------------------------------

    def _store_api_capture(self, result: FetchResult, note: str) -> int:
        """Store a provider API response as a raw capture (no text extraction)."""
        ext = store.ext_for(result.content_type, result.final_url)
        if ext == "bin":
            ext = "json"
        raw_abs = store.raw_path_for(TOOL, result.sha256, ext, result.captured_at, self.data_dir)
        store.write_raw(raw_abs, result.body)
        return store.insert_capture(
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
            data_dir=self.data_dir,
        )

    def searches(self, slug: str) -> list[sqlite3.Row]:
        case = self._require(slug)
        return self.conn.execute(
            "SELECT * FROM cite_searches WHERE case_id = ? ORDER BY id", (case["id"],)
        ).fetchall()

    def discover(
        self,
        slug: str,
        days: int = 14,
        langs: list[str] | None = None,
        providers: list[str] | None = None,
        outlinks_depth: int = 1,
    ) -> DiscoverSummary:
        """Run the selected providers over the case's origins, then follow the outbound
        links of confirmed citers up to outlinks_depth rounds deep."""
        case = self._require(slug)
        langs = [x.strip() for x in (langs or ["en"]) if x.strip()] or ["en"]
        wanted = [p.strip() for p in (providers or list(DEFAULT_PROVIDERS)) if p.strip()]
        unknown = [p for p in wanted if p not in PROVIDER_NAMES]
        summary = DiscoverSummary()
        summary.errors += [f"unknown provider {p!r}" for p in unknown]
        infos = self._origin_infos(slug)
        if not any(i.text for i in infos):
            summary.errors.append("no origin has captured text yet; add or import an origin first")
        ran_at = iso_z(self.now())
        loaded = {p.name for p in self.providers}
        for name in wanted:
            if name in PROVIDER_NAMES and name not in loaded:
                summary.errors.append(f"{name}: skipped (provider not loaded)")
                summary.per_provider[name] = 0
        for p in self.providers:
            if p.name not in wanted:
                continue
            ok, why = p.available()
            if not ok:
                summary.errors.append(f"{p.name}: skipped ({why})")
                summary.per_provider[p.name] = 0
                continue
            outcome = p.discover(infos, days, langs, self.now())
            summary.errors.extend(outcome.errors)
            for s in outcome.searches:
                self.conn.execute(
                    """INSERT INTO cite_searches(case_id, provider, query, ran_at, capture_id, hits,
                           error) VALUES (?,?,?,?,?,?,?)""",
                    (case["id"], s.provider, s.query, ran_at, s.capture_id, s.hits, s.error),
                )
                summary.searches += 1
            self.conn.commit()
            found = dedupe(outcome.candidates)
            summary.per_provider[p.name] = len(found)
            summary.candidates_found += len(found)
            for c in found:
                if self._add_candidate(case, c):
                    summary.new += 1
        if outlinks_depth > 0:
            n_found, n_new = self._discover_outlinks(case, infos, outlinks_depth)
            summary.per_provider["outlinks"] = n_found
            summary.candidates_found += n_found
            summary.new += n_new
        return summary

    def _discover_outlinks(
        self, case: sqlite3.Row, infos: list[OriginInfo], max_depth: int
    ) -> tuple[int, int]:
        """Outbound story links of every confirmed citer whose own depth is below max_depth."""
        found = new = 0
        rows = self.conn.execute(
            """SELECT k.*, c.raw_path AS capture_raw_path, c.final_url
               FROM cite_candidates k JOIN captures c ON c.id = k.capture_id
               WHERE k.case_id = ? AND k.outlink_depth < ?
                 AND EXISTS (SELECT 1 FROM cite_edges e WHERE e.candidate_id = k.id)
               ORDER BY k.id""",
            (case["id"], max_depth),
        ).fetchall()
        for k in rows:
            raw = self._read_raw_path(k["capture_raw_path"])
            if not raw:
                continue
            links = extract_outlinks(raw, k["final_url"] or k["url"], infos)
            found += len(links)
            for link in links:
                c = Candidate(
                    url=link.url,
                    provider="outlinks",
                    query=f"outlink from candidate {k['id']} ({k['outlet']}): {link.anchor[:80]}",
                )
                if self._add_candidate(case, c, depth=k["outlink_depth"] + 1):
                    new += 1
            self.conn.execute(
                """INSERT INTO cite_searches(case_id, provider, query, ran_at, hits)
                   VALUES (?,?,?,?,?)""",
                (
                    case["id"],
                    "outlinks",
                    f"outlinks of candidate {k['id']} ({k['outlet']})",
                    iso_z(self.now()),
                    len(links),
                ),
            )
        self.conn.commit()
        return found, new

    # capture ---------------------------------------------------------------------------

    def _set_capture(
        self, cand: sqlite3.Row, tracked_id: int, capture_id: int, status: str
    ) -> None:
        self.conn.execute(
            """UPDATE cite_candidates SET tracked_id = ?, capture_id = ?, status = ?,
                   exclude_reason = NULL WHERE id = ?""",
            (tracked_id, capture_id, status, cand["id"]),
        )
        self.conn.commit()

    def capture(self, slug: str, limit: int | None = None, browser: bool = False) -> CaptureSummary:
        """Capture every found candidate through the archiver. A URL the archiver already
        holds with extracted text is reused instead of fetched again. Resumable.
        browser=True renders each page in a headless browser (DOM plus screenshot)."""
        case = self._require(slug)
        if browser:
            # checked once: a browser that cannot run must not be recorded as one failed
            # capture per pending item, which would mark every one of them as done
            self.arch.browser.require()
        summary = CaptureSummary()
        pending = []
        for k in self.candidates(slug):
            if k["status"] == STATUS_FOUND:
                pending.append(k)
            else:
                summary.skipped += 1
        if limit is not None:
            pending = pending[:limit]
        for k in pending:
            existing = self.arch.resolve(k["url"])
            label = None if existing is not None and existing["label"] else case["slug"]
            tracked = self.arch.track(k["url"], label=label)
            prev = self._latest_text_capture(tracked["id"])
            if prev is not None:
                self._set_capture(k, tracked["id"], prev["id"], STATUS_CAPTURED)
                summary.captured += 1
                summary.instructions.append(
                    f"reused archiver capture {prev['id']} ({prev['captured_at']}) for {k['url']}"
                )
                continue
            outcome = self.arch.capture(tracked, browser=browser or None)
            if outcome.fetched:
                self._set_capture(k, tracked["id"], outcome.capture_id, STATUS_CAPTURED)
                summary.captured += 1
            elif outcome.kind == "refusal":
                self._set_capture(k, tracked["id"], outcome.capture_id, STATUS_REFUSED)
                summary.refused += 1
                summary.instructions.append(CANDIDATE_IMPORT_HINT.format(slug=slug, url=k["url"]))
            else:
                self._set_capture(k, tracked["id"], outcome.capture_id, STATUS_ERROR)
                summary.errors += 1
        return summary

    def import_candidate(self, slug: str, url: str, file: Path | str) -> sqlite3.Row:
        """Enter a browser-saved copy of a candidate (registered by hand if unknown)."""
        case = self._require(slug)
        cand = self.add_candidate(slug, url)
        existing = self.arch.resolve(url)
        label = None if existing is not None and existing["label"] else case["slug"]
        outcome = self.arch.import_file(file, url, label=label)
        self._set_capture(cand, outcome.tracked_id, outcome.capture_id, STATUS_CAPTURED)
        return self.conn.execute(
            "SELECT * FROM cite_candidates WHERE id = ?", (cand["id"],)
        ).fetchone()

    # files -----------------------------------------------------------------------------

    def _read_text_path(self, text_path: str | None) -> str:
        if not text_path:
            return ""
        try:
            return (self.data_dir / text_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _read_raw_path(self, raw_path: str | None) -> bytes:
        if not raw_path:
            return b""
        try:
            return (self.data_dir / raw_path).read_bytes()
        except OSError:
            return b""

    def _read_text(self, capture: sqlite3.Row | None) -> str:
        return self._read_text_path(capture["text_path"]) if capture else ""

    def _read_raw(self, capture: sqlite3.Row | None) -> bytes:
        return self._read_raw_path(capture["raw_path"]) if capture else b""

    # analysis --------------------------------------------------------------------------

    def analyse(
        self,
        slug: str,
        min_relevance: int = DEFAULT_MIN_RELEVANCE,
        dup_threshold: float = DEFAULT_THRESHOLD,
    ) -> AnalyseSummary:
        """Confirm citations for every captured candidate, build edges, generations and
        duplicate groups. Deterministic: the previous edges of the case are replaced."""
        case = self._require(slug)
        summary = AnalyseSummary()
        origins = self.origins(slug)
        if not origins:
            raise LookupError("the case has no origin")
        created = iso_z(self.now())
        self.conn.execute("DELETE FROM cite_edges WHERE case_id = ?", (case["id"],))
        self.conn.execute(
            """UPDATE cite_candidates SET generation = NULL, orphan = 0, exclude_reason = NULL,
                   dup_group = NULL, dup_of = NULL, minhash = NULL, relevance_shared = NULL,
                   relevant = NULL, status = CASE WHEN status = ? THEN ? ELSE status END
               WHERE case_id = ?""",
            (STATUS_EXCLUDED, STATUS_CAPTURED, case["id"]),
        )
        self.conn.commit()

        origin_text = {o["id"]: self._read_text_path(o["text_path"]) for o in origins}
        origin_targets = [
            Target(
                "origin",
                o["id"],
                o["url"],
                aliases_for(o["url"], json.loads(o["outlet_aliases"] or "[]")),
                o["headline"],
                origin_text[o["id"]],
            )
            for o in origins
        ]
        origin_sigs = {o["id"]: signature(origin_text[o["id"]]) for o in origins}
        profiles = []
        for o in origins:
            text = origin_text[o["id"]]
            if text:
                profiles.append((o, OriginProfile.build(self._claims(o, text), text, o["url"])))

        cands = [k for k in self.candidates(slug) if k["capture_text_path"]]
        texts = {k["id"]: self._read_text_path(k["capture_text_path"]) for k in cands}
        raws = {k["id"]: self._read_raw_path(k["capture_raw_path"]) for k in cands}
        sigs = {k["id"]: signature(texts[k["id"]]) for k in cands}
        for k in cands:
            self.conn.execute(
                "UPDATE cite_candidates SET minhash = ? WHERE id = ?",
                (to_hex(sigs[k["id"]]), k["id"]),
            )
        cand_targets = [
            Target(
                "candidate",
                k["id"],
                k["url"],
                aliases_for(k["url"]),
                k["title"],
                texts[k["id"]],
            )
            for k in cands
        ]

        # Pass 1: link, headline and attribution edges against origins and other candidates.
        edges: dict[int, list[Edge]] = {k["id"]: [] for k in cands}
        for k in cands:
            others = [t for t in cand_targets if t.id != k["id"]]
            targets = origin_targets + others
            page_url = k["url"]
            text = texts[k["id"]]
            title = page_title(parse_html(raws[k["id"]]))
            found = find_links(raws[k["id"]], page_url, targets)
            have = {(e.target_kind, e.target_id) for e in found}
            found += [
                e
                for e in find_urls_in_text(text, page_url, targets)
                if (e.target_kind, e.target_id) not in have
            ]
            found += find_headlines(text, title, origin_targets)
            found += find_attributions(text, targets, page_url)
            edges[k["id"]] = found
            # wire flag and relevance for every captured candidate
            wire = bool(k["is_wire"])
            if not wire:
                wire, _ = is_wire(text=text, title=k["title"] or title, outlet=k["outlet"])
            rel_shared, relevant = None, None
            if profiles:
                best = None
                for o, profile in profiles:
                    r = assess(
                        profile,
                        text,
                        nlp_sentences(text, k["lang"] or o["lang"] or "en"),
                        min_relevance,
                        require_anchor=False,
                    )
                    if best is None or r.shared > best.shared:
                        best = r
                rel_shared, relevant = best.shared, int(best.relevant)
            self.conn.execute(
                """UPDATE cite_candidates SET is_wire = ?, relevance_shared = ?, relevant = ?,
                       title = COALESCE(title, ?) WHERE id = ?""",
                (int(wire), rel_shared, relevant, title, k["id"]),
            )

        # Pass 2: duplicate groups; copies inherit the representative's edges.
        items = [(k["id"], k["first_seen_utc"], sigs[k["id"]]) for k in cands]
        groups = group_duplicates(items, dup_threshold)
        for n, g in enumerate(groups, start=1):
            rep_edges = edges[g.representative]
            for m in g.members:
                self.conn.execute(
                    "UPDATE cite_candidates SET dup_group = ?, dup_of = ? WHERE id = ?",
                    (n, None if m == g.representative else g.representative, m),
                )
                if m == g.representative:
                    continue
                have = {(e.target_kind, e.target_id, e.kind) for e in edges[m]}
                for e in rep_edges:
                    if (e.target_kind, e.target_id, e.kind) not in have:
                        edges[m].append(
                            Edge(
                                e.target_kind,
                                e.target_id,
                                e.kind,
                                f"inherited from duplicate representative {g.representative} "
                                f"(estimated Jaccard {g.similarity[m]:.2f}): "
                                f"{clip(e.evidence, 160)}",
                                e.confidence,
                            )
                        )
                if edges[m]:
                    self.conn.execute(
                        "UPDATE cite_candidates SET status = ?, exclude_reason = NULL WHERE id = ?",
                        (STATUS_CAPTURED, m),
                    )
        summary.duplicate_groups = len(groups)

        # Pass 3: retellings attach to the most similar confirmed page.
        confirmed = {kid for kid, es in edges.items() if es}
        pool = [(t, origin_sigs[t.id]) for t in origin_targets] + [
            (t, sigs[t.id]) for t in cand_targets if t.id in confirmed
        ]
        for k in cands:
            if edges[k["id"]]:
                continue
            row = self.conn.execute(
                "SELECT relevant, relevance_shared FROM cite_candidates WHERE id = ?", (k["id"],)
            ).fetchone()
            r = find_retell(texts[k["id"]], sigs[k["id"]], pool)
            if row["relevant"] and r.target is not None:
                edges[k["id"]].append(
                    Edge(r.target.kind, r.target.id, KIND_RETELL, r.detail, CONFIDENCE[KIND_RETELL])
                )
            else:
                gate = "passes" if row["relevant"] else "below"
                why = (
                    f"keyword coincidence: {row['relevance_shared'] or 0} shared origin entities "
                    f"({gate} the gate of {min_relevance}); no link, headline or attribution; "
                    f"{r.detail}"
                )
                self.conn.execute(
                    "UPDATE cite_candidates SET status = ?, exclude_reason = ? WHERE id = ?",
                    (STATUS_EXCLUDED, why, k["id"]),
                )
                summary.excluded += 1

        # Store edges, then generations.
        for kid, es in edges.items():
            for e in es:
                self.conn.execute(
                    """INSERT OR IGNORE INTO cite_edges(case_id, candidate_id, target_kind,
                           target_id, kind, evidence, confidence, created_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (
                        case["id"],
                        kid,
                        e.target_kind,
                        e.target_id,
                        e.kind,
                        e.evidence,
                        e.confidence,
                        created,
                    ),
                )
        by_cand = {kid: [(e.target_kind, e.target_id) for e in es] for kid, es in edges.items()}
        gens, orphans = compute_generations(by_cand, {o["id"] for o in origins})
        for kid, g in gens.items():
            self.conn.execute(
                "UPDATE cite_candidates SET generation = ?, orphan = ? WHERE id = ?",
                (g, int(kid in orphans), kid),
            )
        self.conn.commit()
        summary.excluded = self.conn.execute(
            "SELECT COUNT(*) FROM cite_candidates WHERE case_id = ? AND status = ?",
            (case["id"], STATUS_EXCLUDED),
        ).fetchone()[0]
        summary.analysed = len(cands)
        kinds_per = {kid: {e.kind for e in es} for kid, es in edges.items()}
        summary.linked = sum(1 for s in kinds_per.values() if KIND_LINK in s)
        summary.headline = sum(1 for s in kinds_per.values() if KIND_HEADLINE in s)
        summary.attributed = sum(1 for s in kinds_per.values() if KIND_ATTRIBUTION in s)
        summary.retold = sum(1 for s in kinds_per.values() if KIND_RETELL in s)
        summary.orphans = len(orphans)
        summary.max_generation = max((g for g in gens.values() if g is not None), default=0)
        summary.story_slug, summary.story_links = self._link_story(slug)
        return summary

    def _link_story(self, slug: str) -> tuple[str | None, int]:
        """When a story with the same slug exists, link origins and confirmed citers into
        it as tracked_url links with source auto."""
        st = Stories(conn=self.conn, data_dir=self.data_dir, now=self._now)
        if st.get(slug) is None:
            return None, 0
        n = 0
        for o in self.origins(slug):
            if o["tracked_id"]:
                _, created = st.link(
                    slug,
                    "tracked_url",
                    str(o["tracked_id"]),
                    note="citation-tracer origin",
                    source="auto",
                )
                n += int(created)
        for k in self.candidates(slug):
            if k["tracked_id"] and k["n_edges"]:
                _, created = st.link(
                    slug,
                    "tracked_url",
                    str(k["tracked_id"]),
                    note=f"citation-tracer generation {k['generation']} ({k['kinds']})",
                    source="auto",
                )
                n += int(created)
        return slug, n

    # reading the result ----------------------------------------------------------------

    def edges(self, slug: str) -> list[sqlite3.Row]:
        case = self._require(slug)
        return self.conn.execute(
            """SELECT e.*, k.url AS candidate_url, k.outlet AS candidate_outlet,
                      k.generation AS candidate_generation,
                      CASE e.target_kind WHEN 'origin'
                           THEN (SELECT o.url FROM cite_origins o WHERE o.id = e.target_id)
                           ELSE (SELECT t.url FROM cite_candidates t WHERE t.id = e.target_id) END
                        AS target_url,
                      CASE e.target_kind WHEN 'origin'
                           THEN (SELECT o.outlet FROM cite_origins o WHERE o.id = e.target_id)
                           ELSE (SELECT t.outlet FROM cite_candidates t
                                 WHERE t.id = e.target_id) END AS target_outlet
               FROM cite_edges e JOIN cite_candidates k ON k.id = e.candidate_id
               WHERE e.case_id = ?
               ORDER BY k.generation IS NULL, k.generation, k.id, e.kind, e.id""",
            (case["id"],),
        ).fetchall()

    def generations(self, slug: str) -> dict[int, list[sqlite3.Row]]:
        """Candidates with a generation, grouped: {1: [...], 2: [...]}. Origins are not
        included (they are generation 0 by definition; see origins())."""
        out: dict[int, list[sqlite3.Row]] = {}
        for k in self.candidates(slug):
            if k["generation"] is not None:
                out.setdefault(int(k["generation"]), []).append(k)
        return dict(sorted(out.items()))

    def duplicate_groups(self, slug: str) -> list[GroupSummary]:
        members: dict[int, list[sqlite3.Row]] = {}
        for k in self.candidates(slug):
            if k["dup_group"] is not None:
                members.setdefault(k["dup_group"], []).append(k)
        out = []
        for n in sorted(members):
            rows = members[n]
            rep = next((k for k in rows if k["dup_of"] is None), rows[0])
            outlets = sorted({k["outlet"] or "" for k in rows})
            wire = any(k["is_wire"] for k in rows)
            who = "wire copy" if wire else "same text"
            if len(outlets) > 1:
                label = f"{who} carried by {len(outlets)} outlets"
                if len(rows) > len(outlets):
                    label += f" ({len(rows)} URLs)"
            else:
                label = f"{who} at {len(rows)} URLs on {outlets[0] or 'unknown outlet'}"
            out.append(GroupSummary(n, rep["id"], [k["id"] for k in rows], outlets, wire, label))
        return out

    def _tree_lines(self, slug: str) -> list[str]:
        origins = self.origins(slug)
        cands = self.candidates(slug)
        by_id = {k["id"]: k for k in cands}
        edges = self.edges(slug)
        children: dict[tuple[str, int], list[tuple[sqlite3.Row, list[sqlite3.Row]]]] = {}
        for k in cands:
            if k["generation"] is None or k["dup_of"] is not None:
                continue
            mine = [e for e in edges if e["candidate_id"] == k["id"]]
            parents = {
                (e["target_kind"], e["target_id"])
                for e in mine
                if (e["target_kind"] == "origin")
                or (
                    by_id.get(e["target_id"]) is not None
                    and by_id[e["target_id"]]["generation"] == k["generation"] - 1
                )
            }
            for p in parents:
                children.setdefault(p, []).append((k, mine))
        groups = {g.representative_id: g for g in self.duplicate_groups(slug)}
        lines: list[str] = []

        def entry(k: sqlite3.Row, mine: list[sqlite3.Row], parent: tuple[str, int]) -> str:
            kinds = sorted(
                {e["kind"] for e in mine if (e["target_kind"], e["target_id"]) == parent}
            )
            bits = [
                f"**{k['outlet']}**",
                f"gen {k['generation']}",
                k["first_seen_utc"] or "first seen unknown",
                ", ".join(kinds),
            ]
            if k["is_wire"]:
                bits.append("wire")
            if k["id"] in groups:
                bits.append(groups[k["id"]].label)
            return f"{' | '.join(bits)}: <{k['url']}>"

        def walk(parent: tuple[str, int], indent: int, seen: set[int]) -> None:
            for k, mine in sorted(
                children.get(parent, []),
                key=lambda km: (km[0]["first_seen_utc"] or "9", km[0]["id"]),
            ):
                if k["id"] in seen:
                    lines.append("  " * indent + f"- (also) {entry(k, mine, parent)}")
                    continue
                seen.add(k["id"])
                lines.append("  " * indent + f"- {entry(k, mine, parent)}")
                walk(("candidate", k["id"]), indent + 1, seen)

        seen: set[int] = set()
        for o in origins:
            lines.append(
                f"- **{o['outlet']}** | gen 0 | "
                f"{o['published_at'] or 'publish time unknown'}: <{o['url']}>"
            )
            if o["headline"]:
                lines.append(f"  {clip(o['headline'], 160)}")
            walk(("origin", o["id"]), 1, seen)
        return lines

    def graph_markdown(self, slug: str) -> str:
        """Generation tree, edge table and Mermaid source."""
        case = self._require(slug)
        origins = self.origins(slug)
        cands = self.candidates(slug)
        edges = self.edges(slug)
        body = [f"**{DISCLAIMER}**", "", "## Generation tree", ""]
        body += self._tree_lines(slug) or ["No origins."]
        orphans = [k for k in cands if k["orphan"]]
        if orphans:
            body += ["", "Orphans (edges only to pages with no path to an origin):", ""]
            body += [f"- {k['outlet']}: <{k['url']}>" for k in orphans]
        body += ["", "## Edges", ""]
        if edges:
            body.append(
                report.table(
                    ["candidate", "outlet", "gen", "kind", "target", "confidence", "evidence"],
                    [
                        [
                            e["candidate_id"],
                            e["candidate_outlet"],
                            "" if e["candidate_generation"] is None else e["candidate_generation"],
                            e["kind"],
                            f"{e['target_kind']} {e['target_id']} ({e['target_outlet']})",
                            f"{e['confidence']:.1f}",
                            clip(e["evidence"], 200),
                        ]
                        for e in edges
                    ],
                )
            )
        else:
            body.append("No edges yet. Run 'ttw-cite capture' then 'ttw-cite analyse'.")
        body += ["", "## Mermaid", ""]
        m = ["graph LR"]
        for o in origins:
            m.append(f'  O{o["id"]}["{_mm(o["outlet"] or o["url"])} (gen 0)"]')
        shown = {k["id"] for k in cands if k["n_edges"]}
        for k in cands:
            if k["id"] in shown:
                g = "?" if k["generation"] is None else k["generation"]
                m.append(f'  C{k["id"]}["{_mm(k["outlet"] or k["url"])} (gen {g})"]')
        for e in edges:
            tgt = ("O" if e["target_kind"] == "origin" else "C") + str(e["target_id"])
            m.append(f"  C{e['candidate_id']} -->|{e['kind']}| {tgt}")
        body.append(report.code_block("\n".join(m), "mermaid"))
        return "\n".join(body) + f"\n\nCase {case['slug']}: {case['title']}\n"

    def edge_rows(self, slug: str) -> list[dict]:
        return [
            {
                "candidate_id": e["candidate_id"],
                "candidate_url": e["candidate_url"],
                "candidate_outlet": e["candidate_outlet"] or "",
                "generation": ""
                if e["candidate_generation"] is None
                else e["candidate_generation"],
                "target_kind": e["target_kind"],
                "target_id": e["target_id"],
                "target_url": e["target_url"] or "",
                "kind": e["kind"],
                "confidence": e["confidence"],
                "evidence": e["evidence"] or "",
            }
            for e in self.edges(slug)
        ]

    def write_graph(self, slug: str) -> tuple[Path, Path]:
        case = self._require(slug)
        md_path = report.write_report(
            TOOL,
            f"{slug}-graph",
            f"Citation graph: {case['title']}",
            self.graph_markdown(slug),
            params={"slug": slug, "origins": [o["url"] for o in self.origins(slug)]},
            counts=self._counts(slug),
            run_at=self.now(),
            data_dir=self.data_dir,
        )
        csv_path = md_path.with_name(md_path.stem.replace("-graph", "-edges") + ".csv")
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=EDGE_COLUMNS)
            w.writeheader()
            w.writerows(self.edge_rows(slug))
        return md_path, csv_path

    def _counts(self, slug: str) -> dict:
        cands = self.candidates(slug)
        edges = self.edges(slug)
        kinds = Counter()
        for ks in [k["kinds"] or "" for k in cands]:
            for kind in ks.split(","):
                if kind:
                    kinds[kind] += 1
        status = Counter(k["status"] for k in cands)
        return {
            "origins": len(self.origins(slug)),
            "candidates": len(cands),
            "captured": status.get(STATUS_CAPTURED, 0),
            "refused": status.get(STATUS_REFUSED, 0),
            "errors": status.get(STATUS_ERROR, 0),
            "not yet captured": status.get(STATUS_FOUND, 0),
            "excluded": status.get(STATUS_EXCLUDED, 0),
            "confirmed citers": sum(1 for k in cands if k["n_edges"]),
            "edges": len(edges),
            **{f"confirmed by {kind}": kinds.get(kind, 0) for kind in KINDS},
            "orphans": sum(1 for k in cands if k["orphan"]),
            "duplicate groups": len(self.duplicate_groups(slug)),
            "max generation": max((k["generation"] or 0 for k in cands), default=0),
        }

    def report_markdown(self, slug: str) -> tuple[str, dict, dict]:
        case = self._require(slug)
        origins = self.origins(slug)
        cands = self.candidates(slug)
        body: list[str] = [f"**{DISCLAIMER}**", ""]
        body += ["## Origins (generation 0)", ""]
        for o in origins:
            body.append(f"- **{o['outlet']}**: <{o['url']}>")
            body.append(f"  - headline: {o['headline'] or '(none extracted)'}")
            body.append(
                f"  - published: {o['published_at'] or 'unknown'}; archiver capture "
                f"{o['capture_id'] or 'none'} ({o['captured_at'] or 'not captured'})"
            )
            aliases = json.loads(o["outlet_aliases"] or "[]")
            if aliases:
                body.append(f"  - extra outlet names: {', '.join(aliases)}")
        body.append("")
        body += ["## Providers", ""]
        for name, ok, reason in self.providers_status():
            body.append(f"- {name}: {'available' if ok else 'unavailable'} ({reason})")
        body.append(
            "- Google, Bing and DuckDuckGo result pages are never scraped; "
            "only the APIs above are used."
        )
        body.append("")
        searches = self.searches(slug)
        body += ["## Search log", ""]
        if searches:
            body.append(
                report.table(
                    ["ran at (UTC)", "provider", "request", "hits", "capture", "error"],
                    [
                        [
                            s["ran_at"],
                            s["provider"],
                            clip(s["query"], 160),
                            s["hits"],
                            s["capture_id"] or "",
                            s["error"] or "",
                        ]
                        for s in searches
                    ],
                )
            )
        else:
            body.append("No discovery run yet.")
        body.append("")
        per_provider = Counter(k["source_provider"] for k in cands)
        body += ["## Candidates by provider", ""]
        body.append(report.table(["provider", "candidates"], sorted(per_provider.items())))
        body.append("")
        body += [self.graph_markdown(slug).split("\n## Mermaid")[0].split("\n", 2)[2], ""]
        body += ["## Candidates", ""]
        if cands:
            body.append(
                report.table(
                    [
                        "id",
                        "outlet",
                        "gen",
                        "status",
                        "kinds",
                        "relevance",
                        "wire",
                        "group",
                        "provider",
                        "first seen (UTC)",
                        "url",
                    ],
                    [
                        [
                            k["id"],
                            k["outlet"],
                            "" if k["generation"] is None else k["generation"],
                            k["status"] + (" (orphan)" if k["orphan"] else ""),
                            k["kinds"] or "",
                            ""
                            if k["relevance_shared"] is None
                            else f"{k['relevance_shared']} ({'yes' if k['relevant'] else 'no'})",
                            "yes" if k["is_wire"] else "",
                            ""
                            if k["dup_group"] is None
                            else (
                                f"{k['dup_group']}"
                                + (f" copy of {k['dup_of']}" if k["dup_of"] else "")
                            ),
                            k["source_provider"],
                            k["first_seen_utc"] or "",
                            k["url"],
                        ]
                        for k in cands
                    ],
                )
            )
        else:
            body.append("No candidates yet. Run 'ttw-cite discover'.")
        body.append("")
        groups = self.duplicate_groups(slug)
        body += ["## Duplicate groups", ""]
        if groups:
            by_id = {k["id"]: k for k in cands}
            for g in groups:
                body.append(f"- Group {g.group}: {g.label}")
                for m in g.member_ids:
                    k = by_id[m]
                    role = (
                        "representative"
                        if m == g.representative_id
                        else f"copy of {g.representative_id}"
                    )
                    body.append(f"  - candidate {m} {k['outlet']} ({role}): <{k['url']}>")
        else:
            body.append("None.")
        body.append("")
        excluded = [k for k in cands if k["status"] == STATUS_EXCLUDED]
        body += ["## Excluded", ""]
        body.append(
            "Captured pages that link to, quote, attribute or retell none of the origins or "
            "confirmed citers. Listed so nothing is silently dropped."
        )
        body.append("")
        if excluded:
            body.append(
                report.table(
                    ["id", "outlet", "reason", "url"],
                    [
                        [k["id"], k["outlet"], clip(k["exclude_reason"], 300), k["url"]]
                        for k in excluded
                    ],
                )
            )
        else:
            body.append("None.")
        body.append("")
        refused = [k for k in cands if k["status"] in (STATUS_REFUSED, STATUS_ERROR)]
        body += ["## Refusals and errors", ""]
        if refused:
            for k in refused:
                body.append(
                    f"- {k['outlet']} ({k['status']}): {k['capture_note'] or ''} <{k['url']}>"
                )
                if k["status"] == STATUS_REFUSED:
                    body.append(
                        "  "
                        + CANDIDATE_IMPORT_HINT.format(slug=slug, url=k["url"]).replace(
                            "\n", "\n  "
                        )
                    )
        else:
            body.append("None.")
        body.append("")
        st = Stories(conn=self.conn, data_dir=self.data_dir, now=self._now)
        body += ["## Story", ""]
        if st.get(slug) is not None:
            n = sum(
                1
                for x in st.links(slug, "tracked_url")
                if (x.get("note") or "").startswith("citation-tracer")
            )
            body.append(
                f"Story `{slug}` exists; {n} tracked URLs (origins and confirmed citers) are "
                "linked into it with source auto by 'ttw-cite analyse'."
            )
        else:
            body.append(
                f"No story with slug `{slug}`; create one with 'ttw-story new {slug} "
                "--title ...' and rerun analyse to link origins and citers into it."
            )
        params = {
            "slug": slug,
            "title": case["title"],
            "origins": [o["url"] for o in origins],
            "note": DISCLAIMER,
        }
        return "\n".join(body), params, self._counts(slug)

    def write_report(self, slug: str) -> Path:
        case = self._require(slug)
        body, params, counts = self.report_markdown(slug)
        return report.write_report(
            TOOL,
            slug,
            f"Citation trace: {case['title']}",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )


def _mm(text: str) -> str:
    return text.replace('"', "'").replace("[", "(").replace("]", ")")[:60]


__all__ = [
    "AnalyseSummary",
    "CaptureSummary",
    "CitationTracer",
    "DISCLAIMER",
    "DiscoverSummary",
    "OriginRefused",
    "KIND_ATTRIBUTION",
    "KIND_HEADLINE",
    "KIND_LINK",
    "KIND_RETELL",
    "bare_key",
]
