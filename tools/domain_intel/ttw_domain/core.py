"""Domain intelligence Python API. The CLI, the web app and the connector call this.

For every domain under watch a run reads the RDAP record, the DNS records over HTTPS,
the RDAP record of each address the domain resolves to, and the certificate
transparency log, stores each response as a capture, keeps a comparable summary per
lookup per run, and records what changed since the previous run. Over time that is the
hosting history of an outlet, made from this toolkit's own readings. Across the domains
of a case, `shared` lists infrastructure two or more of them have in common: candidates
for a person to look at, not findings.
"""

from __future__ import annotations

import json
import os
import platform as _platform
import sqlite3
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ttw_core import paths, report, store
from ttw_core.fetch import Fetcher, FetchResult, default_fetcher
from ttw_core.timeutil import iso_z, utcnow
from ttw_domain import TOOL, opsec
from ttw_domain import sources as S

MIGRATIONS = Path(__file__).parent / "migrations"
_IN_LABEL = (
    "EXISTS (SELECT 1 FROM domain_labels l WHERE l.domain = d.domain AND l.label = ?)"
)
RDAP_HEADERS = {"Accept": "application/rdap+json"}
DOH_HEADERS = {"accept": "application/dns-json"}
SHARED_KINDS = ("ip", "network", "org", "asn", "nameserver", "registrar", "mx", "cname")


@dataclass
class Lookup:
    """One request: the parsed summary (None on failure), its capture and the error."""

    summary: dict | None
    capture_id: int | None
    result: FetchResult
    error: str | None = None

    @property
    def status(self) -> str:
        if self.summary is not None:
            return "ok"
        return "refused" if self.result.blocked else "error"


@dataclass
class RunSummary:
    domains: int = 0
    lookups: int = 0
    changes: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class AddSummary:
    added: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


class DomainIntel:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        fetcher: Fetcher | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
        resolvers: Callable[[], list[dict]] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._fetcher = fetcher
        self._now = now
        self._resolvers = resolvers
        self.env = env if env is not None else os.environ

    @property
    def fetcher(self) -> Fetcher:
        if self._fetcher is None:
            self._fetcher = default_fetcher()
        return self._fetcher

    def now(self) -> datetime:
        return self._now or utcnow()

    # requests with evidence -----------------------------------------------------------------

    def _capture(self, result: FetchResult, note: str, text: str | None) -> int:
        ext = store.ext_for(result.content_type, result.final_url)
        if ext == "bin" and result.body[:1] in (b"{", b"["):
            ext = "json"
        raw_abs = store.raw_path_for(TOOL, result.sha256, ext, result.captured_at, self.data_dir)
        store.write_raw(raw_abs, result.body)
        text_rel = None
        if text:
            text_abs = store.text_path_for(raw_abs)
            store.write_text(text_abs, text)
            text_rel = str(text_abs.relative_to(self.data_dir))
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
                text_path=text_rel,
                lang=None,
                headers_json=store.headers_to_json(result.headers) if result.headers else None,
                note=note,
            ),
        )

    def get(
        self,
        url: str,
        note: str,
        parse: Callable[[Any], dict],
        headers: dict | None = None,
        text: bool = False,
    ) -> Lookup:
        """GET a source URL, parse the body (JSON unless text) into a summary, capture it.

        robots.txt is not consulted: these are APIs answering direct queries, as with
        the Bluesky AppView. A refusal, a network failure or an unparseable body gives a
        Lookup with summary None and the reason; the response is captured either way.
        """
        result = self.fetcher.get(url, check_robots=False, headers=headers)
        summary = None
        error = None
        if result.ok:
            try:
                body = result.body.decode("utf-8", "replace")
                data = body if text else json.loads(body)
                summary = parse(data)
            except S.LookupFailed as exc:
                error = str(exc)
            except (ValueError, TypeError, AttributeError, KeyError) as exc:
                error = f"unparseable response: {type(exc).__name__}: {exc}"
        elif result.blocked:
            error = f"refused: {result.reason or result.error or result.status}"
        elif result.status is None:
            error = result.error or result.reason or "network error"
        elif result.status == 404:
            error = "not found (no record)"
        else:
            error = f"HTTP {result.status}"
        source, _, target = note.partition(" ")
        rendered = S.render_summary(source, target, summary, error)
        capture_id = self._capture(result, note, rendered)
        return Lookup(summary, capture_id, result, error)

    # watchlist ------------------------------------------------------------------------------

    def add(self, text: str, label: str | None = None) -> sqlite3.Row:
        """Add a domain (bare name or URL, reduced to its registrable domain). Idempotent.
        A label attaches the domain to that label as well as any it already has, so an
        outlet that appears in two cases is in both."""
        domain = S.normalise_domain(text)
        now = iso_z(self.now())
        self.conn.execute(
            "INSERT OR IGNORE INTO domain_domains(domain, label, added_at) VALUES (?,?,?)",
            (domain, label, now),
        )
        if label:
            self.conn.execute(
                "INSERT OR IGNORE INTO domain_labels(domain, label, added_at) VALUES (?,?,?)",
                (domain, label, now),
            )
            self.conn.execute(
                """UPDATE domain_domains SET label =
                     (SELECT group_concat(label, ', ') FROM
                        (SELECT label FROM domain_labels WHERE domain = ? ORDER BY label))
                   WHERE domain = ?""",
                (domain, domain),
            )
        self.conn.commit()
        return self.conn.execute(
            "SELECT * FROM domain_domains WHERE domain = ?", (domain,)
        ).fetchone()

    def add_many(self, urls: list[str], label: str | None) -> AddSummary:
        out = AddSummary()
        for url in urls:
            try:
                domain = S.normalise_domain(url)
            except ValueError:
                out.skipped.append(url)
                continue
            if domain in out.already or domain in out.added:
                continue
            existing = self.conn.execute(
                "SELECT 1 FROM domain_domains WHERE domain = ?", (domain,)
            ).fetchone()
            self.add(domain, label)  # a known domain still joins this label
            (out.already if existing is not None else out.added).append(domain)
        return out

    def _has_table(self, name: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
            ).fetchone()
            is not None
        )

    def add_from_trace(self, slug: str) -> AddSummary:
        """Every domain in a propagation case: the origin and all pickups."""
        if not self._has_table("trace_cases"):
            raise LookupError("no propagation cases in this database")
        case = self.conn.execute("SELECT * FROM trace_cases WHERE slug = ?", (slug,)).fetchone()
        if case is None:
            raise LookupError(f"no propagation case {slug!r}")
        urls = [case["origin_url"]] + [
            r[0]
            for r in self.conn.execute(
                "SELECT url FROM trace_pickups WHERE case_id = ? ORDER BY id", (case["id"],)
            )
        ]
        return self.add_many(urls, f"trace:{slug}")

    def add_from_cite(self, slug: str) -> AddSummary:
        """Every domain in a citation case: origins and candidates (excluded ones too)."""
        if not self._has_table("cite_cases"):
            raise LookupError("no citation cases in this database")
        case = self.conn.execute("SELECT * FROM cite_cases WHERE slug = ?", (slug,)).fetchone()
        if case is None:
            raise LookupError(f"no citation case {slug!r}")
        urls = [
            r[0]
            for r in self.conn.execute(
                "SELECT url FROM cite_origins WHERE case_id = ? ORDER BY id", (case["id"],)
            )
        ] + [
            r[0]
            for r in self.conn.execute(
                "SELECT url FROM cite_candidates WHERE case_id = ? ORDER BY id", (case["id"],)
            )
        ]
        return self.add_many(urls, f"cite:{slug}")

    def add_from_story(self, slug: str) -> AddSummary:
        """Every domain among a story's links (tracked URLs, captures, pickups, items)."""
        from ttw_story.stories import Stories

        stories = Stories(conn=self.conn, data_dir=self.data_dir)
        links = stories.links(slug)
        urls = [x["url"] for x in links if x.get("url", "").startswith("http")]
        return self.add_many(urls, f"story:{slug}")

    def remove(self, text: str) -> bool:
        domain = S.normalise_domain(text)
        cur = self.conn.execute("DELETE FROM domain_domains WHERE domain = ?", (domain,))
        self.conn.execute("DELETE FROM domain_labels WHERE domain = ?", (domain,))
        self.conn.commit()
        return cur.rowcount == 1

    def domains(self, label: str | None = None) -> list[sqlite3.Row]:
        sql = """SELECT d.*,
                   (SELECT COUNT(*) FROM domain_runs r WHERE r.domain = d.domain) AS lookups,
                   (SELECT COUNT(*) FROM domain_changes c WHERE c.domain = d.domain
                      AND c.field != ?) AS changes,
                   (SELECT summary_json FROM domain_runs r WHERE r.domain = d.domain
                      AND r.source = 'rdap' AND r.status = 'ok'
                      ORDER BY ran_at DESC, id DESC LIMIT 1) AS rdap_json,
                   (SELECT summary_json FROM domain_runs r WHERE r.domain = d.domain
                      AND r.source = 'dns' AND r.target = 'A' AND r.status = 'ok'
                      ORDER BY ran_at DESC, id DESC LIMIT 1) AS a_json,
                   (SELECT COUNT(*) FROM domain_runs r WHERE r.domain = d.domain
                      AND r.status != 'ok' AND r.ran_at = d.last_run_at) AS last_errors
                 FROM domain_domains d"""
        args: list[object] = [S.ROTATION_FIELD]
        if label is not None:
            sql += f" WHERE {_IN_LABEL}"
            args.append(label)
        sql += " ORDER BY d.label, d.domain"
        return self.conn.execute(sql, args).fetchall()

    def labels(self) -> list[str]:
        return [
            r[0]
            for r in self.conn.execute(
"SELECT DISTINCT label FROM domain_labels ORDER BY 1"
            )
        ]

    # runs ------------------------------------------------------------------------------------

    def _record(
        self, domain: str, source: str, target: str, ran_at: str, lk: Lookup, summary: RunSummary
    ) -> int:
        previous = self.conn.execute(
            "SELECT summary_json FROM domain_runs WHERE domain = ? AND source = ? AND target = ? "
            "AND status = 'ok' ORDER BY ran_at DESC, id DESC LIMIT 1",
            (domain, source, target),
        ).fetchone()
        cur = self.conn.execute(
            """INSERT INTO domain_runs(domain, source, target, ran_at, status, error, summary_json,
                   capture_id) VALUES (?,?,?,?,?,?,?,?)""",
            (
                domain,
                source,
                target,
                ran_at,
                lk.status,
                lk.error,
                json.dumps(lk.summary, ensure_ascii=False) if lk.summary is not None else None,
                lk.capture_id,
            ),
        )
        run_id = int(cur.lastrowid)
        summary.lookups += 1
        if lk.summary is None:
            summary.errors.append(f"{domain} {source} {target}: {lk.error}")
            self.conn.commit()
            return run_id
        if previous is not None:
            for field_name, old, new in S.diff_summaries(
                source, json.loads(previous["summary_json"]), lk.summary
            ):
                self.conn.execute(
                    """INSERT INTO domain_changes(domain, source, target, field, old_value,
                           new_value, noticed_at, run_id) VALUES (?,?,?,?,?,?,?,?)""",
                    (domain, source, target, field_name, old, new, ran_at, run_id),
                )
                summary.changes += 1
        # committed before the next request goes out: a lookup can wait a long time on
        # the network, and an open write would lock every other process out meanwhile
        self.conn.commit()
        return run_id

    def _network_keys(self, domain: str) -> set[str] | None:
        """Who hosts the domain's current addresses, from the latest good lookups: one
        name per network. None when any current address has no network on record, so a
        comparison would be a guess."""
        latest = self._latest(domain)
        current = _current_addresses(
            {
                t: json.loads(latest[("dns", t)]["summary_json"])
                for t in ("A", "AAAA")
                if ("dns", t) in latest
            }
        )
        keys: set[str] = set()
        for ip in current:
            row = latest.get(("ip", ip))
            if row is None:
                return None
            s = json.loads(row["summary_json"])
            key = s.get("org") or s.get("network") or s.get("handle")
            if not key:
                return None
            keys.add(str(key))
        return keys or None

    def _mark_rotation(self, domain: str, run_ids: list[int], before: set[str] | None) -> int:
        """Address changes of this run that stayed inside the same networks are pool
        rotation (a CDN handing out other addresses), not a hosting move: relabelled so
        they stay on record without counting as a change. Returns how many."""
        after = self._network_keys(domain)
        if before is None or after is None or before != after or not run_ids:
            return 0
        marks = ",".join("?" for _ in run_ids)
        cur = self.conn.execute(
            f"UPDATE domain_changes SET field = ? WHERE domain = ? AND field = 'records' "
            f"AND run_id IN ({marks})",
            (S.ROTATION_FIELD, domain, *run_ids),
        )
        self.conn.commit()
        return cur.rowcount

    def run(
        self,
        domains: list[str] | None = None,
        label: str | None = None,
        ct: bool = True,
    ) -> RunSummary:
        """Look every selected domain up (all of them by default) and record changes.

        Per domain: RDAP, then A, AAAA, NS, MX and TXT plus the CNAME of www., then the
        RDAP network record of each address (at most RDAP_IP_MAX, each address once per
        run), then certificate transparency unless ct is False (crt.sh is slow and
        often answers 502; an error there is recorded and the rest of the run goes on).
        """
        summary = RunSummary()
        if domains:
            selected = list(dict.fromkeys(S.normalise_domain(d) for d in domains))
            for d in selected:
                if (
                    self.conn.execute(
                        "SELECT 1 FROM domain_domains WHERE domain = ?", (d,)
                    ).fetchone()
                    is None
                ):
                    self.add(d, label)
        else:
            selected = [r["domain"] for r in self.domains(label)]
        ip_cache: dict[str, Lookup] = {}
        for domain in selected:
            ran_at = iso_z(self.now())
            hosted_by = self._network_keys(domain)
            lk = self.get(
                S.rdap_domain_url(domain), f"rdap {domain}", S.parse_rdap_domain, RDAP_HEADERS
            )
            self._record(domain, "rdap", domain, ran_at, lk, summary)
            addresses: list[str] = []
            address_runs: list[int] = []
            for rtype in S.DNS_TYPES:
                lk = self.get(
                    S.doh_url(domain, rtype),
                    f"dns {rtype} {domain}",
                    lambda data, t=rtype: S.parse_doh(data, t),
                    DOH_HEADERS,
                )
                run_id = self._record(domain, "dns", rtype, ran_at, lk, summary)
                if rtype in ("A", "AAAA"):
                    address_runs.append(run_id)
                    if lk.summary:
                        addresses += lk.summary["records"]
            lk = self.get(
                S.doh_url("www." + domain, "CNAME"),
                f"dns CNAME www.{domain}",
                lambda data: S.parse_doh(data, "CNAME"),
                DOH_HEADERS,
            )
            self._record(domain, "dns", "CNAME", ran_at, lk, summary)
            for ip in addresses[: S.RDAP_IP_MAX]:
                if ip not in ip_cache:
                    ip_cache[ip] = self.get(
                        S.rdap_ip_url(ip), f"ip {ip}", S.parse_rdap_ip, RDAP_HEADERS
                    )
                self._record(domain, "ip", ip, ran_at, ip_cache[ip], summary)
            if len(addresses) <= S.RDAP_IP_MAX:
                summary.changes -= self._mark_rotation(domain, address_runs, hosted_by)
            if ct:
                lk = self.get(
                    S.ct_url(domain), f"ct {domain}", lambda data, d=domain: S.parse_ct(data, d)
                )
                self._record(domain, "ct", domain, ran_at, lk, summary)
            self.conn.execute(
                "UPDATE domain_domains SET last_run_at = ? WHERE domain = ?", (ran_at, domain)
            )
            self.conn.commit()
            summary.domains += 1
        return summary

    # reading ---------------------------------------------------------------------------------

    def _latest(self, domain: str, ok_only: bool = True) -> dict[tuple[str, str], sqlite3.Row]:
        """Latest run per (source, target), successful ones only unless ok_only is False."""
        rows = self.conn.execute(
            "SELECT * FROM domain_runs WHERE domain = ? ORDER BY ran_at, id", (domain,)
        ).fetchall()
        out: dict[tuple[str, str], sqlite3.Row] = {}
        for r in rows:
            if ok_only and r["status"] != "ok":
                continue
            out[(r["source"], r["target"])] = r
        return out

    def profile(self, text: str) -> dict:
        """Everything known about one domain from its latest successful lookups."""
        domain = S.normalise_domain(text)
        row = self.conn.execute(
            "SELECT * FROM domain_domains WHERE domain = ?", (domain,)
        ).fetchone()
        if row is None:
            raise LookupError(f"{domain} is not under watch; add it first")
        latest = self._latest(domain)
        latest_any = self._latest(domain, ok_only=False)

        def summary_of(key: tuple[str, str]) -> dict | None:
            r = latest.get(key)
            return json.loads(r["summary_json"]) if r is not None else None

        errors = {
            f"{k[0]} {k[1]}": r["error"]
            for k, r in latest_any.items()
            if r["status"] != "ok" and r["ran_at"] == row["last_run_at"]
        }
        dns = {t: summary_of(("dns", t)) for t in (*S.DNS_TYPES, "CNAME")}
        ips = {ip: summary_of(("ip", ip)) for ip in _current_addresses(dns)}
        return {
            "domain": domain,
            "label": row["label"],
            "added_at": row["added_at"],
            "last_run_at": row["last_run_at"],
            "rdap": summary_of(("rdap", domain)),
            "dns": dns,
            "ips": ips,
            "ct": summary_of(("ct", domain)),
            "errors": errors,
            "runs": self.conn.execute(
                "SELECT COUNT(DISTINCT ran_at) FROM domain_runs WHERE domain = ?", (domain,)
            ).fetchone()[0],
            "changes": self.changes(domain=domain),
            "run_times": [
                r[0]
                for r in self.conn.execute(
                    "SELECT DISTINCT ran_at FROM domain_runs WHERE domain = ? ORDER BY ran_at",
                    (domain,),
                )
            ],
        }

    def changes(
        self,
        domain: str | None = None,
        since_seconds: int | None = None,
        label: str | None = None,
        limit: int = 500,
    ) -> list[sqlite3.Row]:
        sql = (
            "SELECT c.* FROM domain_changes c JOIN domain_domains d ON d.domain = c.domain "
            "WHERE 1 = 1"
        )
        args: list[object] = []
        if domain is not None:
            sql += " AND c.domain = ?"
            args.append(S.normalise_domain(domain))
        if label is not None:
            sql += f" AND {_IN_LABEL}"
            args.append(label)
        if since_seconds is not None:
            sql += " AND c.noticed_at >= ?"
            args.append(iso_z(self.now() - timedelta(seconds=since_seconds)))
        sql += " ORDER BY c.noticed_at DESC, c.id DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def shared(self, label: str | None = None, domains: list[str] | None = None) -> list[dict]:
        """Infrastructure two or more of the selected domains have in common, from their
        latest successful lookups: addresses, networks, organisations, AS numbers,
        nameservers, registrars, mail hosts and www CNAME targets."""
        if domains:
            selected = [S.normalise_domain(d) for d in domains]
        else:
            selected = [r["domain"] for r in self.domains(label)]
        index: dict[tuple[str, str], list[str]] = {}

        def note(kind: str, value: str | None, domain: str) -> None:
            if not value:
                return
            index.setdefault((kind, str(value)), [])
            if domain not in index[(kind, str(value))]:
                index[(kind, str(value))].append(domain)

        for domain in selected:
            latest = self._latest(domain)
            current = _current_addresses(
                {
                    t: json.loads(latest[("dns", t)]["summary_json"])
                    for t in ("A", "AAAA")
                    if ("dns", t) in latest
                }
            )
            for key, r in latest.items():
                s = json.loads(r["summary_json"])
                source, target = key
                if source == "ip" and target not in current:
                    continue
                if source == "rdap":
                    note("registrar", s.get("registrar"), domain)
                    for ns in s.get("nameservers") or []:
                        note("nameserver", ns, domain)
                elif source == "dns" and target in ("A", "AAAA"):
                    for ip in s.get("records") or []:
                        note("ip", ip, domain)
                elif source == "dns" and target == "MX":
                    for mx in s.get("records") or []:
                        note("mx", mx.split(" ", 1)[-1], domain)
                elif source == "dns" and target == "CNAME":
                    for c in s.get("records") or []:
                        note("cname", c, domain)
                elif source == "ip":
                    note("network", s.get("network"), domain)
                    note("org", s.get("org"), domain)
                    for asn in s.get("asn") or []:
                        note("asn", asn, domain)
        out = [
            {"kind": kind, "value": value, "domains": sorted(doms)}
            for (kind, value), doms in index.items()
            if len(doms) >= 2
        ]
        out.sort(key=lambda x: (SHARED_KINDS.index(x["kind"]), -len(x["domains"]), x["value"]))
        return out

    # opsec -----------------------------------------------------------------------------------

    def resolvers(self) -> list[dict]:
        if self._resolvers is not None:
            return self._resolvers()
        system = _platform.system().lower()
        try:
            if system == "darwin":
                text = subprocess.run(
                    ["scutil", "--dns"], capture_output=True, text=True, timeout=10
                ).stdout
                return S.parse_resolvers(text, "darwin")
            return S.parse_resolvers(Path("/etc/resolv.conf").read_text(encoding="utf-8"), "linux")
        except (OSError, subprocess.SubprocessError):
            return []

    def opsec_check(
        self, expect: list[str] | None = None, forbid: list[str] | None = None
    ) -> dict:
        result = opsec.run_check(self, expect=expect, forbid=forbid)
        self.conn.execute(
            """INSERT INTO domain_opsec_runs(ran_at, egress_ip, country, network, verdict,
                   result_json) VALUES (?,?,?,?,?,?)""",
            (
                result["ran_at"],
                result["egress"].get("ip"),
                result["egress"].get("country"),
                (result.get("network") or {}).get("org")
                or (result.get("network") or {}).get("network"),
                result["verdict"],
                json.dumps(result, ensure_ascii=False),
            ),
        )
        self.conn.commit()
        return result

    def opsec_runs(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM domain_opsec_runs ORDER BY ran_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()

    # reports ---------------------------------------------------------------------------------

    def report_markdown(
        self, label: str | None = None, domains: list[str] | None = None
    ) -> tuple[str, dict, dict]:
        if domains:
            selected = [S.normalise_domain(d) for d in domains]
        else:
            selected = [r["domain"] for r in self.domains(label)]
        body: list[str] = []
        n_changes = 0
        for domain in selected:
            try:
                p = self.profile(domain)
            except LookupError as exc:
                body += [f"## {domain}", "", str(exc), ""]
                continue
            n_changes += len(p["changes"])
            body += profile_markdown(p)
        shared = self.shared(domains=selected) if len(selected) >= 2 else []
        body += ["## Shared infrastructure", ""]
        if len(selected) < 2:
            body.append("Two or more domains are needed to compare.")
        elif not shared:
            body.append("Nothing in common among the latest lookups.")
        else:
            body.append(
                "Values two or more of these domains have in common. Shared hosting and "
                "DNS providers are common and prove nothing on their own; treat each line "
                "as a prompt to look, not a finding."
            )
            body.append("")
            body.append(
                report.table(
                    ["kind", "value", "domains"],
                    [[x["kind"], x["value"], ", ".join(x["domains"])] for x in shared],
                )
            )
        body.append("")
        params = {"label": label or "(all)", "domains": selected}
        counts = {"domains": len(selected), "changes": n_changes, "shared values": len(shared)}
        return "\n".join(body), params, counts

    def write_report(self, label: str | None = None, domains: list[str] | None = None) -> Path:
        body, params, counts = self.report_markdown(label, domains)
        slug = label or (domains[0] if domains and len(domains) == 1 else "all")
        return report.write_report(
            TOOL,
            f"domains-{slug}",
            f"Domain intel: {label or ', '.join(params['domains']) or 'all domains'}",
            body,
            params=params,
            counts=counts,
            run_at=self.now(),
            data_dir=self.data_dir,
        )


def _current_addresses(dns: dict[str, dict | None]) -> list[str]:
    """The addresses in the latest A and AAAA answers, in that order."""
    out: list[str] = []
    for t in ("A", "AAAA"):
        for ip in (dns.get(t) or {}).get("records") or []:
            if ip not in out:
                out.append(ip)
    return out


def _fmt(value: Any) -> str:
    if value is None or value == [] or value == "":
        return "(none)"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def profile_markdown(p: dict) -> list[str]:
    """Markdown section for one domain profile."""
    out = [f"## {p['domain']}", ""]
    out.append(
        f"Label: {p['label'] or '(none)'}. Runs: {p['runs']}, last {p['last_run_at'] or 'never'}."
    )
    out.append("")
    rows: list[list[object]] = []
    r = p["rdap"] or {}
    rows += [
        ["registrar", _fmt(r.get("registrar"))],
        ["registered", _fmt(r.get("registered"))],
        ["expires", _fmt(r.get("expires"))],
        ["last changed", _fmt(r.get("changed"))],
        ["status", _fmt(r.get("status"))],
        ["registrant", _fmt(r.get("registrant"))],
        ["nameservers (RDAP)", _fmt(r.get("nameservers"))],
        ["DNSSEC", _fmt(r.get("dnssec"))],
    ]
    dns = p["dns"]
    for t in (*S.DNS_TYPES, "CNAME"):
        s = dns.get(t) or {}
        label = "CNAME of www" if t == "CNAME" else t
        value = _fmt(s.get("records")) if s else "(no lookup)"
        if s and s.get("rcode") not in (None, "NOERROR"):
            value = s["rcode"]
        rows.append([label, value])
    for ip, s in p["ips"].items():
        s = s or {}
        rows.append(
            [
                f"network of {ip}",
                f"{_fmt(s.get('org'))}; {_fmt(s.get('network'))} {_fmt(s.get('range'))}; "
                f"country {_fmt(s.get('country'))}; AS {_fmt(s.get('asn'))}",
            ]
        )
    ct = p["ct"]
    if ct:
        rows.append(["certificates (unexpired)", str(ct.get("certificates"))])
        rows.append(["names in certificates", _fmt(ct.get("names"))])
        rows.append(["issuers", _fmt(ct.get("issuers"))])
        rows.append(
            ["certificate dates", f"{_fmt(ct.get('earliest'))} to {_fmt(ct.get('latest'))}"]
        )
    out.append(report.table(["field", "value"], rows))
    out.append("")
    if p["errors"]:
        out.append("Lookups that failed in the latest run:")
        out.append("")
        out += [f"- {k}: {v}" for k, v in p["errors"].items()]
        out.append("")
    out.append("### Changes between runs")
    out.append("")
    if not p["changes"]:
        out.append("- (none yet; changes appear from the second run on)")
    for c in p["changes"]:
        out.append(
            f"- {c['noticed_at']} {c['source']} {c['target']} {c['field']}: "
            f"{c['old_value'] or '(none)'} -> {c['new_value'] or '(none)'}"
        )
    out.append("")
    return out
