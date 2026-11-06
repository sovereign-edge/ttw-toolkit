import json

import httpx
from ttw_domain import opsec
from ttw_domain import sources as S
from ttw_domain.opsec import token_matches

from ttw_core.testing import json_response

from .conftest import EXIT_IP, TRACE_TEXT, lan_resolvers, make_intel, rdap_ip_arin, rdap_ip_ripe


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
    assert c["exit network expected"]["state"] == "pass" and c["exit network expected"]["detail"] == f"{EXIT_IP}: Proton AG (CH) matches Proton"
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


HOME_IP = "203.0.113.9"


def home_network(org: str = "Charter Communications Inc", asn: tuple[str, ...] = ("20115",)) -> str:
    return json.dumps(rdap_ip_arin(HOME_IP, org=org, asn=asn))


def test_default_resolver_outside_the_tunnel_is_a_warning(data_dir, routes):
    intel = make_intel(data_dir, routes, resolvers=lan_resolvers, env={"TTW_OPSEC_EXPECT": "Proton"})
    c = _by_name(intel.opsec_check())
    assert c["local resolvers"]["state"] == "warn" and "192.168.8.1 on en0" in c["local resolvers"]["detail"]
    assert "outside the VPN" in c["local resolvers"]["detail"]
    # a public resolver on the physical interface is outside the tunnel just the same
    public = lambda: [{"nameserver": "203.0.113.53", "interface": "en0", "default": True}]  # noqa: E731
    c = _by_name(make_intel(data_dir, routes, resolvers=public, env={"TTW_OPSEC_EXPECT": "Proton"}).opsec_check())
    assert c["local resolvers"]["state"] == "warn" and "203.0.113.53 on en0" in c["local resolvers"]["detail"]
    # the tunnel resolver being merely listed does not help when the default one is the LAN's
    mixed = lambda: [  # noqa: E731
        {"nameserver": "100.100.100.100", "interface": "utun4", "default": False},
        {"nameserver": "192.168.8.1", "interface": "en0", "default": True},
    ]
    r = make_intel(data_dir, routes, resolvers=mixed, env={"TTW_OPSEC_EXPECT": "Proton"}).opsec_check()
    assert _by_name(r)["local resolvers"]["state"] == "warn" and r["verdict"] == "warn"
    # with the VPN's resolver as the default, the scoped copy of the LAN one does not matter
    vpn = lambda: [  # noqa: E731
        {"nameserver": "10.2.0.1", "interface": "utun4", "default": True},
        {"nameserver": "192.168.8.1", "interface": "en0", "default": False},
    ]
    r = make_intel(data_dir, routes, resolvers=vpn, env={"TTW_OPSEC_EXPECT": "Proton"}).opsec_check()
    assert _by_name(r)["local resolvers"] == {"name": "local resolvers", "state": "pass", "detail": "10.2.0.1 on utun4"}
    assert r["verdict"] == "pass"
    intel = make_intel(data_dir, routes, resolvers=lambda: [], env={"TTW_OPSEC_EXPECT": "Proton"})
    assert _by_name(intel.opsec_check())["local resolvers"]["detail"] == "could not list the resolvers"
    none_default = lambda: [{"nameserver": "100.100.100.100", "interface": "utun4", "default": False}]  # noqa: E731
    c = _by_name(make_intel(data_dir, routes, resolvers=none_default).opsec_check())
    assert c["local resolvers"]["detail"] == "no default resolver among the 1 listed"


def test_a_short_token_does_not_pass_inside_another_word(data_dir, routes):
    """CH must mean Switzerland, not the ch in Charter."""
    routes[S.TRACE_URL] = httpx.Response(200, content=TRACE_TEXT.replace(EXIT_IP, HOME_IP).replace("loc=CH", "loc=US").encode())
    routes[S.IPIFY_URL] = json_response(json.dumps({"ip": HOME_IP}))
    routes[S.rdap_ip_url(HOME_IP)] = json_response(home_network())
    r = make_intel(data_dir, routes, env={"TTW_OPSEC_EXPECT": "M247,Proton,CH"}).opsec_check()
    c = _by_name(r)
    assert r["verdict"] == "fail" and c["exit network expected"]["state"] == "fail"
    assert "Charter Communications Inc (US) matches none of M247, Proton, CH" in c["exit network expected"]["detail"]
    # the same rule for whole words in names: Proton does not match Protonix
    routes[S.rdap_ip_url(HOME_IP)] = json_response(home_network(org="Protonix Cable"))
    assert make_intel(data_dir, routes, env={"TTW_OPSEC_EXPECT": "Proton"}).opsec_check()["verdict"] == "fail"
    # a country code matches the network's country or the exit country exactly
    assert _by_name(make_intel(data_dir, routes).opsec_check(expect=["US"]))["exit network expected"]["state"] == "pass"


def test_forbidden_tokens_match_as_numbers_and_anywhere_in_names(data_dir, routes):
    routes[S.TRACE_URL] = httpx.Response(200, content=TRACE_TEXT.replace(EXIT_IP, HOME_IP).encode())
    routes[S.IPIFY_URL] = json_response(json.dumps({"ip": HOME_IP}))
    routes[S.rdap_ip_url(HOME_IP)] = json_response(home_network())
    for forbid in (["AS20115"], ["as 20115"], ["charter"], ["Communic"]):
        r = make_intel(data_dir, routes).opsec_check(forbid=forbid)
        assert r["verdict"] == "fail" and _by_name(r)["home network absent"]["state"] == "fail", forbid
    c = _by_name(make_intel(data_dir, routes).opsec_check(forbid=["AS64999", "Comcast"]))
    assert c["home network absent"]["state"] == "pass"
    # a registry that gives no AS number cannot clear an AS token: a warning, not a pass
    routes[S.rdap_ip_url(HOME_IP)] = json_response(json.dumps(rdap_ip_ripe(HOME_IP, org="Example Colo BV")))
    c = _by_name(make_intel(data_dir, routes).opsec_check(forbid=["AS20115"]))
    assert c["home network absent"]["state"] == "warn" and "no AS number" in c["home network absent"]["detail"]
    assert token_matches("AS20115", {"asn": []}, set(), False) is None
    assert token_matches("ch", {"org": "Charter"}, {"CH"}, True) is True
    assert token_matches("ch", {"org": "Charter"}, {"US"}, False) is False


def test_both_addresses_are_graded_when_the_services_disagree(data_dir, routes):
    """Split tunnelling: one route leaves through the VPN, the other through the home ISP."""
    routes[S.IPIFY_URL] = json_response(json.dumps({"ip": HOME_IP}))
    routes[S.rdap_ip_url(HOME_IP)] = json_response(home_network())
    env = {"TTW_OPSEC_EXPECT": "Proton", "TTW_OPSEC_FORBID": "Charter"}
    r = make_intel(data_dir, routes, env=env).opsec_check()
    c = _by_name(r)
    assert r["verdict"] == "fail"
    assert c["egress address"]["state"] == "warn" and f"ipify sees {HOME_IP}" in c["egress address"]["detail"]
    assert c["exit network expected"]["state"] == "fail" and HOME_IP in c["exit network expected"]["detail"]
    assert c["home network absent"]["state"] == "fail"
    assert f"{HOME_IP}: Charter Communications Inc (US) matches forbidden Charter" in c["home network absent"]["detail"]
    assert set(r["networks"]) == {EXIT_IP, HOME_IP} and len(r["captures"]) == 4
    assert f"Network of {HOME_IP}: Charter" in opsec.render_result(r)
    # one address per protocol family is ordinary on a dual-stack exit: no warning for that
    v6 = "2001:db8::7"
    routes[S.IPIFY_URL] = json_response(json.dumps({"ip": v6}))
    routes[S.rdap_ip_url(v6)] = routes[S.rdap_ip_url(EXIT_IP)]
    r = make_intel(data_dir, routes, env=env).opsec_check()
    assert r["verdict"] == "pass" and "one address per protocol family" in _by_name(r)["egress address"]["detail"]


def test_an_exit_that_cannot_be_looked_up_is_not_a_verified_exit(data_dir, routes):
    routes[S.rdap_ip_url(EXIT_IP)] = httpx.Response(429, content=b"slow down")
    r = make_intel(data_dir, routes, env={"TTW_OPSEC_EXPECT": "Proton", "TTW_OPSEC_FORBID": "Charter"}).opsec_check()
    c = _by_name(r)
    assert r["verdict"] == "fail"
    assert c["exit network expected"]["state"] == "fail" and "unverified" in c["exit network expected"]["detail"]
    assert c["home network absent"]["state"] == "fail" and "(429)" in c["home network absent"]["detail"]
    # with no expectation there is nothing to verify against: a warning as before
    r = make_intel(data_dir, routes).opsec_check()
    c = _by_name(r)
    assert r["verdict"] == "warn" and c["exit network"]["state"] == "warn" and "exit network expected" not in c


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
