"""Terms per language for a case: storage, deterministic suggestions, OpenCC pairing.

An English headline does not find Chinese or Russian coverage, and the toolkit does not
machine translate. So each case carries terms per language that a person typed or
approved. Only approved terms are searched for and matched.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from ttw_core.langs import (
    RU,
    ZH_HANS,
    ZH_HANT,
    detect_script,
    normalise_lang,
    to_simplified,
    to_traditional,
    to_traditional_tw,
)
from ttw_core.timeutil import iso_z, utcnow
from ttw_trace.claims import Claim
from ttw_trace.outlets import names_by_lang
from ttw_trace.wikidata import Wikidata

SOURCES = ("manual", "wikidata", "alias", "opencc")
KINDS = ("entity", "outlet", "headline", "quote")
WIKIDATA_LABELS = {"ORG", "GPE", "LOC", "PERSON", "EVENT", "PRODUCT", "FAC", "NORP"}
MAX_WIKIDATA_ENTITIES = 15
WIKIDATA_RESULTS = 2  # results proposed per entity; the first is often the wrong one
TARGET_LANGS = (ZH_HANS, ZH_HANT, RU)


@dataclass
class SuggestSummary:
    suggested: int = 0
    new: int = 0
    by_source: dict[str, int] = field(default_factory=dict)
    by_lang: dict[str, int] = field(default_factory=dict)
    entities_looked_up: int = 0
    requests: int = 0
    no_match: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def script_fits(lang: str, term: str) -> bool:
    """A Russian term is Cyrillic or Latin, a Chinese term has Chinese characters or is
    Latin (CNN): catches a term filed under the wrong language."""
    script = detect_script(term)
    if lang == RU:
        return script in ("Cyrl", "Latn", "mixed")
    if lang in (ZH_HANS, ZH_HANT):
        return script in ("Hans", "Hant", "Latn", "mixed")
    return True


class TermStore:
    """Terms of one case in one table (trace_terms or cite_terms)."""

    def __init__(
        self, conn: sqlite3.Connection, table: str, case_id: int, now: datetime | None = None
    ) -> None:
        if table not in ("trace_terms", "cite_terms"):
            raise ValueError(f"unknown terms table {table!r}")
        self.conn = conn
        self.table = table
        self.case_id = case_id
        self._now = now

    def _stamp(self) -> str:
        return iso_z(self._now or utcnow())

    def get(self, term_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            f"SELECT * FROM {self.table} WHERE id = ? AND case_id = ?", (term_id, self.case_id)
        ).fetchone()

    def _find(self, lang: str, term: str) -> sqlite3.Row | None:
        return self.conn.execute(
            f"SELECT * FROM {self.table} WHERE case_id = ? AND lang = ? AND term = ?",
            (self.case_id, lang, term),
        ).fetchone()

    def list(
        self,
        lang: str | None = None,
        approved: bool | None = None,
        kind: str | None = None,
        include_removed: bool = False,
    ) -> list[sqlite3.Row]:
        sql = f"SELECT * FROM {self.table} WHERE case_id = ?"
        args: list[object] = [self.case_id]
        if lang:
            sql += " AND lang = ?"
            args.append(normalise_lang(lang))
        if approved is not None:
            sql += " AND approved = ?"
            args.append(int(approved))
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        if not include_removed:
            sql += " AND removed_at IS NULL"
        sql += " ORDER BY lang, kind, id"
        return self.conn.execute(sql, args).fetchall()

    def add(
        self,
        lang: str,
        term: str,
        source: str = "manual",
        approved: bool | None = None,
        kind: str = "entity",
        entity: str | None = None,
        wikidata_id: str | None = None,
        note: str | None = None,
    ) -> tuple[sqlite3.Row, bool]:
        """Store a term (idempotent on language and term). Manual terms are approved as
        typed; suggestions wait for approval. Returns (row, created)."""
        code = normalise_lang(lang)
        term = " ".join((term or "").split())
        if not code:
            raise ValueError("a language is needed, for example ru, zh-Hans or zh-Hant")
        if not term:
            raise ValueError("an empty term cannot be stored")
        if source not in SOURCES:
            raise ValueError(f"source is one of {', '.join(SOURCES)}")
        if kind not in KINDS:
            raise ValueError(f"kind is one of {', '.join(KINDS)}")
        if not script_fits(code, term):
            raise ValueError(f"{term!r} is not written in the script of {code}")
        if approved is None:
            approved = source == "manual"
        existing = self._find(code, term)
        if existing is not None:
            if existing["removed_at"] is not None and source == "manual":
                self.conn.execute(
                    f"UPDATE {self.table} SET removed_at = NULL, approved = 1, source = 'manual' "
                    "WHERE id = ?",
                    (existing["id"],),
                )
                self.conn.commit()
                existing = self.get(existing["id"])
                self._pair(existing)
            return existing, False
        cur = self.conn.execute(
            f"""INSERT INTO {self.table}(case_id, lang, term, source, approved, kind, entity,
                    wikidata_id, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                self.case_id,
                code,
                term,
                source,
                int(bool(approved)),
                kind,
                (entity or "").strip().lower() or None,
                wikidata_id,
                note,
                self._stamp(),
            ),
        )
        self.conn.commit()
        row = self.get(int(cur.lastrowid))
        if approved:
            self._pair(row)
        return row, True

    def approve(self, term_id: int) -> sqlite3.Row:
        row = self.get(term_id)
        if row is None:
            raise LookupError(f"no term {term_id} in this case")
        self.conn.execute(
            f"UPDATE {self.table} SET approved = 1, removed_at = NULL WHERE id = ?", (term_id,)
        )
        self.conn.commit()
        row = self.get(term_id)
        self._pair(row)
        return row

    def remove(self, term_id: int) -> sqlite3.Row:
        """Reject a term. The row stays, marked removed and unapproved, so the record
        shows what was proposed and turned down."""
        row = self.get(term_id)
        if row is None:
            raise LookupError(f"no term {term_id} in this case")
        self.conn.execute(
            f"UPDATE {self.table} SET approved = 0, removed_at = ? WHERE id = ?",
            (self._stamp(), term_id),
        )
        self.conn.commit()
        return self.get(term_id)

    def _pair(self, row: sqlite3.Row) -> list[sqlite3.Row]:
        """Every approved Chinese term gets its form in the other script, source opencc,
        approved with it. Simplified terms also get the Taiwan vocabulary form when
        OpenCC knows one (人工智能 and 人工智慧)."""
        if row["lang"] == ZH_HANS:
            forms = [
                (ZH_HANT, to_traditional(row["term"])),
                (ZH_HANT, to_traditional_tw(row["term"])),
            ]
        elif row["lang"] == ZH_HANT:
            forms = [(ZH_HANS, to_simplified(row["term"]))]
        else:
            return []
        made = []
        for lang, term in forms:
            if not term or self._find(lang, term) is not None:
                continue
            self.conn.execute(
                f"""INSERT INTO {self.table}(case_id, lang, term, source, approved, kind, entity,
                        wikidata_id, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.case_id,
                    lang,
                    term,
                    "opencc",
                    1,
                    row["kind"],
                    row["entity"] or row["term"].lower(),
                    row["wikidata_id"],
                    f"converted from {row['lang']} term {row['id']} ({row['term']})",
                    self._stamp(),
                ),
            )
            made.append(self._find(lang, term))
        if made and not row["entity"]:
            self.conn.execute(
                f"UPDATE {self.table} SET entity = ? WHERE id = ?",
                (row["term"].lower(), row["id"]),
            )
        self.conn.commit()
        return made

    # reading for search and matching ---------------------------------------------------

    def approved(self, lang: str, kind: str | None = None) -> list[str]:
        return [r["term"] for r in self.list(lang=lang, approved=True, kind=kind)]

    def entity_map(self) -> dict[str, dict[str, list[str]]]:
        """{entity key: {lang: [approved forms]}} from approved entity and outlet terms.
        A term without an entity key is its own entity."""
        out: dict[str, dict[str, list[str]]] = {}
        for r in self.list(approved=True):
            if r["kind"] not in ("entity", "outlet"):
                continue
            key = r["entity"] or r["term"].lower()
            forms = out.setdefault(key, {}).setdefault(r["lang"], [])
            if r["term"] not in forms:
                forms.append(r["term"])
        return out

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for r in self.list(include_removed=True):
            c = out.setdefault(r["lang"], {"approved": 0, "pending": 0, "removed": 0})
            if r["removed_at"]:
                c["removed"] += 1
            elif r["approved"]:
                c["approved"] += 1
            else:
                c["pending"] += 1
        return out

    # suggestions -----------------------------------------------------------------------

    def suggest(
        self,
        origin_urls: list[str],
        claims: list[Claim],
        wikidata: Wikidata | None = None,
        max_entities: int = MAX_WIKIDATA_ENTITIES,
    ) -> SuggestSummary:
        """Deterministic proposals, stored unapproved: outlet names per language from the
        alias table, and Wikidata labels for the origin's most frequent named entities.
        The first results of each search are proposed with their id and description, so
        a person can see and reject a wrong match."""
        s = SuggestSummary()

        def propose(lang, term, source, kind, entity, qid=None, note=None) -> None:
            if not script_fits(lang, term):
                return
            s.suggested += 1
            _, created = self.add(
                lang,
                term,
                source=source,
                approved=False,
                kind=kind,
                entity=entity,
                wikidata_id=qid,
                note=note,
            )
            if created:
                s.new += 1
                s.by_source[source] = s.by_source.get(source, 0) + 1
                s.by_lang[lang] = s.by_lang.get(lang, 0) + 1

        for url in origin_urls:
            by = names_by_lang(url)
            key = (by.get("en") or [url])[0].lower()
            for lang in TARGET_LANGS:
                for name in by.get(lang, []):
                    propose(lang, name, "alias", "outlet", key, note=f"outlet name for {url}")
        if wikidata is None:
            return s
        freq: dict[str, int] = {}
        surface: dict[str, dict[str, int]] = {}
        for c in claims:
            seen: set[str] = set()
            for e in c.entities:
                if e.label not in WIKIDATA_LABELS or len(e.norm) < 3:
                    continue
                forms = surface.setdefault(e.norm, {})
                forms[e.text] = forms.get(e.text, 0) + 1
                if e.norm not in seen:
                    seen.add(e.norm)
                    freq[e.norm] = freq.get(e.norm, 0) + 1
        order = sorted(freq, key=lambda n: (-freq[n], n))[:max_entities]
        found: dict[str, tuple[str, str]] = {}  # qid -> (entity key, description)
        for norm in order:
            # the normalised form is the better search key ("united states", not "US")
            items = wikidata.search(norm)
            s.entities_looked_up += 1
            if not items:
                s.no_match.append(norm)
                continue
            for item in items[:WIKIDATA_RESULTS]:
                found.setdefault(item.id, (norm, item.description))
        for item in wikidata.labels(list(found)):
            key, description = found.get(item.id, (item.english.lower(), item.description))
            note = f"{item.id} {item.english}: {item.description or description}".strip()
            for lang in TARGET_LANGS:
                for term in item.forms.get(lang, []):
                    propose(lang, term, "wikidata", "entity", key, qid=item.id, note=note)
        s.requests = wikidata.requests
        s.errors = list(wikidata.errors)
        return s
