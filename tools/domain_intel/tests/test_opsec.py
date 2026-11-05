import httpx
from ttw_domain import opsec
from ttw_domain import sources as S

from ttw_core.testing import json_response

from .conftest import EXIT_IP, lan_resolvers, make_intel


def _by_name(result):
    return {c["name"]: c for c in result["checks"]}


def test_check_passes_with_expectation_and_tunnel_resolver(data_dir, routes):
    intel = make_intel(data_dir, routes, env={"TTW_OPSEC_EXPECT": "Proton, M247", "TTW_OPSEC_FORBID": "Comcast"})
    r = intel.opsec_check()
    assert r["verdict"] == "pass" and r["ran_at"] == "2026-11-05T09:00:00Z"
    assert r["egress"] == {
        "ip": EXIT_IP,
        "country": "CH",
        "colo": "ZRH",
        "warp": "off",
        "trace_ip": EXIT_IP,
        "ipify_ip": EXIT_IP,
        "trace_error": None,
        "ipify_error": None,
    }
    assert r["network"]["org"] == "Proton AG" and r["network"]["country"] == "CH"
    c = _by_name(r)
    assert c["egress address"]["state"] == "pass"
    assert c["exit network expected"]["state"] == "pass" and "matches Proton" in c["exit network expected"]["detail"]
    assert c["home network absent"]["state"] == "pass"
    assert c["local resolvers"]["state"] == "pass" and "10.2.0.1 on utun4" in c["local resolvers"]["detail"]
    assert c["clock and locale"]["state"] == "pass" and "ttw-toolkit" in c["clock and locale"]["detail"]
    assert len(r["captures"]) == 3
    notes = [x[0] for x in intel.conn.execute("SELECT note FROM captures ORDER BY id")]
    assert notes == ["egress trace", "egress ipify", f"ip {EXIT_IP}"]
    row = intel.opsec_runs()[0]
    assert row["egress_ip"] == EXIT_IP and row["country"] == "CH" and row["network"] == "Proton AG"
    assert row["verdict"] == "pass"
    text = opsec.render_result(r)
    assert text.startswith("# Opsec check 2026-11-05T09:00:00Z: PASS") and "[PASS] exit network expected" in text


def test_check_fails_when_exit_is_unexpected_or_forbidden(data_dir, routes):
    intel = make_intel(data_dir, routes)
    r = intel.opsec_check(expect=["M247"])
    c = _by_name(r)
    assert r["verdict"] == "fail" and c["exit network expected"]["state"] == "fail"
    assert "is the VPN on?" in c["exit network expected"]["detail"]
    r = intel.opsec_check(expect=["CH"], forbid=["proton"])
    c = _by_name(r)
    assert c["exit network expected"]["state"] == "pass" and c["home network absent"]["state"] == "fail"
    assert r["verdict"] == "fail"
    # no expectation set: a warning, never a pass
    r = intel.opsec_check()
    assert r["verdict"] == "warn" and "TTW_OPSEC_EXPECT" in _by_name(r)["exit network expected"]["detail"]
    assert len(intel.opsec_runs()) == 3


def test_check_warns_on_lan_resolvers_and_disagreeing_services(data_dir, routes):
    routes[S.IPIFY_URL] = json_response('{"ip": "203.0.113.9"}')
    intel = make_intel(data_dir, routes, resolvers=lan_resolvers, env={"TTW_OPSEC_EXPECT": "Proton"})
    r = intel.opsec_check()
    c = _by_name(r)
    assert r["verdict"] == "warn"
    assert c["egress address"]["state"] == "warn" and "ipify sees 203.0.113.9" in c["egress address"]["detail"]
    assert c["local resolvers"]["state"] == "warn" and "192.168.8.1 on en0" in c["local resolvers"]["detail"]
    assert "outside the VPN" in c["local resolvers"]["detail"]
    # a tunnel resolver next to a LAN one is still a warning
    both = lambda: lan_resolvers() + [{"nameserver": "10.2.0.1", "interface": "utun4"}]  # noqa: E731
    intel = make_intel(data_dir, routes, resolvers=both, env={"TTW_OPSEC_EXPECT": "Proton"})
    assert "scoped resolver order" in _by_name(intel.opsec_check())["local resolvers"]["detail"]
    intel = make_intel(data_dir, routes, resolvers=lambda: [], env={"TTW_OPSEC_EXPECT": "Proton"})
    assert _by_name(intel.opsec_check())["local resolvers"]["detail"] == "could not list the resolvers"


def test_check_without_any_egress_answer(data_dir, routes):
    routes[S.TRACE_URL] = httpx.ConnectError("offline")
    routes[S.IPIFY_URL] = httpx.ConnectError("offline")
    intel = make_intel(data_dir, routes, env={"TTW_OPSEC_EXPECT": "Proton"})
    r = intel.opsec_check()
    c = _by_name(r)
    assert r["verdict"] == "fail" and c["egress address"]["state"] == "fail"
    assert r["egress"]["ip"] is None and r["network"] is None and "exit network expected" not in c
    assert len(r["captures"]) == 2
    routes[S.TRACE_URL] = httpx.ConnectError("offline")
    routes[S.IPIFY_URL] = json_response(f'{{"ip": "{EXIT_IP}"}}')
    r = make_intel(data_dir, routes, env={"TTW_OPSEC_EXPECT": "Proton"}).opsec_check()
    c = _by_name(r)
    assert c["egress address"]["state"] == "warn" and r["egress"]["ip"] == EXIT_IP and r["egress"]["country"] is None
    assert c["exit network expected"]["state"] == "pass"


def test_checklist():
    text = opsec.checklist()
    assert text.startswith("# Operator opsec checklist") and "TTW_OPSEC_EXPECT" in text
    assert "Kill switch" in text and chr(0x2014) not in text
