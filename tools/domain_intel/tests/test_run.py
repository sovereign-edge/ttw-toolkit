import json
from datetime import timedelta

import httpx
import pytest
from ttw_domain import sources as S

from ttw_core import store

from .conftest import (
    DESK,
    EXIT_IP,
    IP_A,
    IP_B,
    IP_C,
    MIRROR,
    NOW,
    OTHER,
    desk_routes,
    make_intel,
)


def _count(intel, table, where="1=1"):
    return intel.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]


def test_add_list_remove(intel):
    row = intel.add("https://www.Desk.Example/story", label="trace:ai-ship")
    assert row["domain"] == DESK and row["label"] == "trace:ai-ship" and row["last_run_at"] is None
    assert intel.add(DESK)["label"] == "trace:ai-ship"  # idempotent, label kept
    assert intel.add(DESK, label="x")["label"] == "trace:ai-ship, x"  # a second label is added
    s = intel.add_many(["https://mirror.example/a", "mirror.example", "not a domain", DESK], "cite:c")
    assert s.added == [MIRROR] and s.already == [DESK] and s.skipped == ["not a domain"]
    rows = intel.domains()
    assert [r["domain"] for r in rows] == [MIRROR, DESK] and rows[0]["label"] == "cite:c"
    assert [r["domain"] for r in intel.domains("x")] == [DESK]
    # the outlet that was already under watch for another case is in this case too
    assert [r["domain"] for r in intel.domains("cite:c")] == [MIRROR, DESK]
    assert [r["domain"] for r in intel.domains("trace:ai-ship")] == [DESK]
    assert intel.labels() == ["cite:c", "trace:ai-ship", "x"]
    # every spelling the watchlist accepts is a spelling remove accepts
    assert intel.remove("https://www.mirror.example/") is True and intel.remove(MIRROR) is False
    assert intel.labels() == ["cite:c", "trace:ai-ship", "x"] and [r["domain"] for r in intel.domains("cite:c")] == [DESK]
    with pytest.raises(ValueError):
        intel.add("192.0.2.1")


def test_labels_survive_the_migration(data_dir, routes):
    conn = store.connect(data_dir / "ttw.db")
    first = [p for p in (make_intel.__globals__["DomainIntel"].__init__.__globals__["MIGRATIONS"]).glob("0001*.sql")]
    conn.executescript(first[0].read_text(encoding="utf-8"))
    conn.execute("INSERT INTO domain_domains(domain, label, added_at) VALUES ('desk.example', 'trace:old', '2026-11-01T00:00:00Z')")
    conn.execute("INSERT INTO domain_domains(domain, label, added_at) VALUES ('mirror.example', NULL, '2026-11-01T00:00:00Z')")
    conn.commit()
    conn.close()
    intel = make_intel(data_dir, routes)
    assert intel.labels() == ["trace:old"] and [r["domain"] for r in intel.domains("trace:old")] == [DESK]


def test_a_host_or_url_runs_the_watched_domain(intel):
    s = intel.run(["https://www.desk.example/story", "WWW.DESK.EXAMPLE"], ct=False)
    assert s.domains == 1 and s.lookups == 9
    assert {r[0] for r in intel.conn.execute("SELECT DISTINCT domain FROM domain_runs")} == {DESK}
    row = intel.domains()[0]
    assert row["domain"] == DESK and row["last_run_at"] == "2026-11-05T09:00:00Z" and row["lookups"] == 9
    assert intel.profile("https://www.desk.example/other")["domain"] == DESK
    assert intel.changes(domain="www.desk.example") == []


def test_a_resolver_failure_is_not_recorded_as_every_record_vanishing(data_dir, routes):
    intel = make_intel(data_dir, routes)
    intel.run([DESK], ct=False)
    routes[S.doh_url(DESK, "A")] = httpx.Response(200, json={"Status": 2}, headers={"content-type": "application/dns-json"})
    later = make_intel(data_dir, routes, now=NOW + timedelta(days=1))
    s = later.run([DESK], ct=False)
    assert s.changes == 0 and s.errors == [f"{DESK} dns A: the resolver answered SERVFAIL"]
    assert later.profile(DESK)["dns"]["A"]["records"] == [IP_A, IP_B]  # the last good answer stands
    routes.update(desk_routes())
    back = make_intel(data_dir, routes, now=NOW + timedelta(days=2))
    assert back.run([DESK], ct=False).changes == 0 and back.changes(domain=DESK) == []


def test_only_the_latest_run_counts_as_failing_now(data_dir, routes):
    intel = make_intel(data_dir, routes)
    intel.run([MIRROR])  # crt.sh answers 502 in the fixture
    assert intel.profile(MIRROR)["errors"] == {f"ct {MIRROR}": "HTTP 502"}
    later = make_intel(data_dir, routes, now=NOW + timedelta(days=5))
    assert later.run([MIRROR], ct=False).errors == []
    assert later.profile(MIRROR)["errors"] == {}


def test_addresses_moving_inside_the_same_network_are_rotation(data_dir, routes):
    pool = "192.0.2.77"
    routes[S.rdap_ip_url(pool)] = routes[S.rdap_ip_url(IP_A)]  # same network as IP_A
    routes[S.doh_url(MIRROR, "A")] = routes[S.doh_url(MIRROR, "A")]
    intel = make_intel(data_dir, routes)
    intel.run([MIRROR], ct=False)  # MIRROR resolves to IP_A only
    routes[S.doh_url(MIRROR, "A")] = httpx.Response(
        200, json={"Status": 0, "Answer": [{"name": MIRROR, "type": 1, "TTL": 60, "data": pool}]},
        headers={"content-type": "application/dns-json"},
    )
    later = make_intel(data_dir, routes, now=NOW + timedelta(days=1))
    assert later.run([MIRROR], ct=False).changes == 0
    change = later.changes(domain=MIRROR)[0]
    assert change["field"] == S.ROTATION_FIELD and (change["old_value"], change["new_value"]) == (IP_A, pool)
    assert later.domains()[0]["changes"] == 0  # on record, not counted as a change
    # a move to another network is still a change
    routes[S.doh_url(MIRROR, "A")] = httpx.Response(
        200, json={"Status": 0, "Answer": [{"name": MIRROR, "type": 1, "TTL": 60, "data": IP_C}]},
        headers={"content-type": "application/dns-json"},
    )
    moved = make_intel(data_dir, routes, now=NOW + timedelta(days=2))
    assert moved.run([MIRROR], ct=False).changes == 1
    assert moved.changes(domain=MIRROR)[0]["field"] == "records" and moved.domains()[0]["changes"] == 1


def test_no_request_goes_out_while_a_write_is_open(intel):
    """A lookup can wait on the network for a long time; an open write would lock the
    web app and the scheduled run out of the database for that long."""
    fetch = intel.fetcher.get
    open_writes = []

    def get(url, *args, **kwargs):
        open_writes.append(intel.conn.in_transaction)
        return fetch(url, *args, **kwargs)

    intel.fetcher.get = get
    intel.add(DESK)
    intel.add(MIRROR)
    intel.run()
    intel.opsec_check()
    assert len(open_writes) > 20 and not any(open_writes)


def test_run_stores_lookups_captures_and_profile(intel, data_dir):
    intel.add(DESK, "case")
    s = intel.run(label="case")
    # rdap + 5 dns + www cname + 2 ip + ct
    assert s.domains == 1 and s.lookups == 10 and s.changes == 0 and s.errors == []
    assert _count(intel, "domain_runs") == 10 and _count(intel, "captures", "tool = 'domain-intel'") == 10
    p = intel.profile(DESK)
    assert p["rdap"]["registrar"] == "Example Registrar LLC" and p["rdap"]["dnssec"] is False
    assert p["dns"]["A"]["records"] == [IP_A, IP_B] and p["dns"]["AAAA"]["records"] == []
    assert p["dns"]["MX"]["records"] == ["10 mail.desk.example"]
    assert p["dns"]["TXT"]["records"][0].startswith("google-site-verification")
    assert p["dns"]["CNAME"]["records"] == ["desk.example.cdn.example"]
    assert p["ips"][IP_A]["org"] == "Example Hosting Inc" and p["ips"][IP_B]["country"] == "NL"
    assert p["ct"]["names"] == ["*.desk.example", "desk.example", "mail.desk.example", "www.desk.example"]
    assert p["errors"] == {} and p["runs"] == 1 and p["run_times"] == ["2026-11-05T09:00:00Z"]
    assert p["last_run_at"] == "2026-11-05T09:00:00Z" and p["changes"] == []
    cap = intel.conn.execute("SELECT * FROM captures WHERE note = ?", (f"rdap {DESK}",)).fetchone()
    assert cap["requested_url"] == S.rdap_domain_url(DESK) and cap["raw_path"].endswith(".json")
    assert cap["status"] == 200 and cap["headers_json"] is not None
    text = (data_dir / cap["text_path"]).read_text()
    assert text.startswith(f"rdap {DESK}\n") and "registrar: Example Registrar LLC" in text
    dns_cap = intel.conn.execute("SELECT * FROM captures WHERE note = ?", (f"dns A {DESK}",)).fetchone()
    assert dns_cap["requested_url"] == S.doh_url(DESK, "A")
    assert json.loads((data_dir / dns_cap["raw_path"]).read_bytes())["Answer"][0]["data"] == IP_A
    listed = intel.domains()[0]
    assert listed["lookups"] == 10 and listed["changes"] == 0 and listed["last_errors"] == 0
    assert json.loads(listed["a_json"])["records"] == [IP_A, IP_B]
    with pytest.raises(LookupError):
        intel.profile("unknown.example")


def test_run_records_errors_without_stopping(intel, routes, data_dir):
    intel.add(MIRROR, "case")
    intel.add(OTHER, "case")
    s = intel.run(label="case")
    assert s.domains == 2 and len(s.errors) == 2
    assert f"{MIRROR} ct {MIRROR}: HTTP 502" in s.errors
    assert f"{OTHER} rdap {OTHER}: not found (no record)" in s.errors
    p = intel.profile(OTHER)
    assert p["rdap"] is None and p["dns"]["A"]["rcode"] == "NXDOMAIN" and p["ips"] == {}
    assert p["ct"]["certificates"] == 0 and p["errors"] == {f"rdap {OTHER}": "not found (no record)"}
    m = intel.profile(MIRROR)
    assert m["ct"] is None and m["errors"] == {f"ct {MIRROR}": "HTTP 502"}
    assert m["rdap"]["registrant"] == "REDACTED FOR PRIVACY"
    err_cap = intel.conn.execute("SELECT * FROM captures WHERE note = ?", (f"ct {MIRROR}",)).fetchone()
    assert err_cap["status"] == 502 and (data_dir / err_cap["text_path"]).read_text() == f"ct {MIRROR}: error: HTTP 502\n"
    # a refusal and a network error are recorded the same way
    routes[S.rdap_domain_url(MIRROR)] = httpx.Response(403, content=b"blocked", headers={"content-type": "text/plain"})
    routes[S.doh_url(MIRROR, "A")] = httpx.ConnectError("no route")
    last_id = intel.conn.execute("SELECT MAX(id) FROM domain_runs").fetchone()[0]
    s = intel.run([MIRROR], ct=False)
    assert any("refused: site returned 403" in e for e in s.errors)
    assert any("ConnectError" in e for e in s.errors)
    run_rows = intel.conn.execute(
        "SELECT status FROM domain_runs WHERE domain = ? AND id > ? ORDER BY id", (MIRROR, last_id)
    ).fetchall()
    assert [r[0] for r in run_rows][:2] == ["refused", "error"]
    # the latest successful lookups still make the profile
    assert intel.profile(MIRROR)["rdap"]["registrar"] == "Example Registrar LLC"
    assert intel.domains("case")[0]["last_errors"] >= 2


def test_second_run_records_changes(data_dir, routes):
    intel = make_intel(data_dir, routes)
    intel.add(DESK, "case")
    intel.run(label="case")
    intel.conn.close()
    later = NOW + timedelta(days=30)
    routes.update(desk_routes(later=True))
    intel = make_intel(data_dir, routes, now=later)
    s = intel.run([DESK])
    assert s.changes == 2 and s.errors == []
    changes = intel.changes(domain=DESK)
    got = {(c["source"], c["target"], c["field"], c["old_value"], c["new_value"]) for c in changes}
    assert got == {
        ("rdap", DESK, "registrar", "Example Registrar LLC", "Other Registrar Ltd"),
        ("dns", "A", "records", f"{IP_A}, {IP_B}", IP_C),
    }
    assert all(c["noticed_at"] == "2026-12-05T09:00:00Z" for c in changes)
    p = intel.profile(DESK)
    assert p["runs"] == 2 and list(p["ips"]) == [IP_C] and p["ips"][IP_C]["org"] == "Other Hosting GmbH"
    assert len(p["changes"]) == 2
    assert intel.changes(since_seconds=3600) and intel.changes(label="other") == []
    # same answers again: no new change rows
    assert intel.run([DESK]).changes == 0
    body, params, counts = intel.report_markdown(domains=[DESK])
    assert "| registrar | Other Registrar Ltd |" in body and "- 2026-12-05T09:00:00Z rdap desk.example registrar: Example Registrar LLC -> Other Registrar Ltd" in body
    assert counts == {"domains": 1, "changes": 2, "shared values": 0}
    assert "Two or more domains are needed to compare." in body


def test_shared_infrastructure_and_report(intel, data_dir):
    intel.add(DESK, "case")
    intel.add(MIRROR, "case")
    intel.add(OTHER, "case")
    intel.run(label="case")
    # the address 192.0.2.10 is looked up once for both domains
    assert _count(intel, "captures", "note = 'ip " + IP_A + "'") == 1
    assert _count(intel, "domain_runs", "source = 'ip' AND target = '" + IP_A + "'") == 2
    shared = intel.shared(label="case")
    assert {(x["kind"], x["value"]) for x in shared} == {
        ("ip", IP_A),
        ("network", "EXHOST-1"),
        ("org", "Example Hosting Inc"),
        ("asn", "64500"),
        ("nameserver", "ns1.dnsprovider.example"),
        ("nameserver", "ns2.dnsprovider.example"),
        ("registrar", "Example Registrar LLC"),
    }
    assert all(x["domains"] == [DESK, MIRROR] for x in shared)
    assert shared[0]["kind"] == "ip"
    assert intel.shared(domains=[DESK]) == []
    body, params, counts = intel.report_markdown(label="case")
    assert body.startswith(f"## {DESK}\n") and f"## {MIRROR}" in body and f"## {OTHER}" in body
    assert "| ip | 192.0.2.10 | desk.example, mirror.example |" in body
    assert "treat each line as a prompt to look, not a finding" in body
    assert "Lookups that failed in the latest run:" in body and f"- ct {MIRROR}: HTTP 502" in body
    assert "| A | NXDOMAIN |" in body
    assert counts == {"domains": 3, "changes": 0, "shared values": 7}
    path = intel.write_report(label="case")
    assert path == data_dir / "reports" / "domain-intel" / "2026-11-05_domains-case.md"
    text = path.read_text()
    assert text.startswith("# Domain intel: case\n\n- Tool: `domain-intel`") and chr(0x2014) not in text
    assert intel.write_report(domains=[DESK]).name == "2026-11-05_domains-desk-example.md"


def test_add_from_cases(intel):
    from pathlib import Path

    import ttw_archiver
    import ttw_cite
    import ttw_story
    import ttw_trace

    store.migrate(
        intel.conn,
        [Path(pkg.__file__).parent / "migrations" for pkg in (ttw_archiver, ttw_trace, ttw_cite, ttw_story)],
    )
    with pytest.raises(LookupError):
        intel.add_from_trace("nope")
    intel.conn.execute(
        "INSERT INTO trace_cases(id, slug, origin_url, created_at) VALUES (1, 'ai-ship', 'https://www.desk.example/origin', '2026-11-01T00:00:00Z')"
    )
    intel.conn.executemany(
        "INSERT INTO trace_pickups(case_id, url, source_provider, created_at) VALUES (1, ?, 'gdelt', '2026-11-01T00:00:00Z')",
        [("https://mirror.example/pickup",), ("https://desk.example/another",), ("https://sub.other.example/x",)],
    )
    s = intel.add_from_trace("ai-ship")
    assert s.added == [DESK, MIRROR, OTHER] and s.already == [] and s.skipped == []
    assert all(r["label"] == "trace:ai-ship" for r in intel.domains())
    intel.conn.execute(
        "INSERT INTO cite_cases(id, slug, title, created_at) VALUES (1, 'c1', 'C', '2026-11-01T00:00:00Z')"
    )
    intel.conn.execute(
        "INSERT INTO cite_origins(case_id, url, url_norm, added_at) VALUES (1, 'https://desk.example/o', 'desk.example/o', '2026-11-01T00:00:00Z')"
    )
    intel.conn.execute(
        "INSERT INTO cite_candidates(case_id, url, url_norm, source_provider, added_at) VALUES (1, 'https://fourth.example/c', 'fourth.example/c', 'local', '2026-11-01T00:00:00Z')"
    )
    s = intel.add_from_cite("c1")
    assert s.added == ["fourth.example"] and s.already == [DESK]
    with pytest.raises(LookupError):
        intel.add_from_cite("nope")
    with pytest.raises(LookupError):
        intel.add_from_story("nope")


def test_exit_ip_is_not_a_domain(intel):
    with pytest.raises(ValueError):
        intel.add(EXIT_IP)
