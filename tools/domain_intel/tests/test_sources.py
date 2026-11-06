import json

import pytest
from ttw_domain import sources as S

from .conftest import DESK, IP_A, IP_B, TRACE_TEXT, doh, rdap_domain, rdap_ip_arin, rdap_ip_ripe


def test_registrable_and_normalise():
    assert S.registrable_domain("www.bbc.co.uk") == "bbc.co.uk"
    assert S.registrable_domain("edition.cnn.com") == "cnn.com"
    assert S.registrable_domain("news.sina.com.cn") == "sina.com.cn"
    assert S.registrable_domain("example") == "example"
    assert S.normalise_domain("https://WWW.Desk.Example/path?x=1") == "desk.example"
    assert S.normalise_domain("www.desk.example") == "desk.example"
    assert S.normalise_domain("sub.desk.example", reduce=False) == "sub.desk.example"
    assert S.normalise_domain("sub.desk.example") == "desk.example"
    assert S.normalise_domain("bbc.com.") == "bbc.com"
    assert S.normalise_domain("münchen.example") == "xn--mnchen-3ya.example"
    for bad in ("", "192.0.2.1", "2001:db8::1", "[2001:db8::1]", "no spaces", "nodots", "-bad.example", "https:///"):
        with pytest.raises(ValueError):
            S.normalise_domain(bad)
    # a port is not part of the name, with or without a scheme
    assert S.normalise_domain("desk.example:8080") == "desk.example"
    assert S.normalise_domain("http://www.desk.example:8080/x") == "desk.example"
    # the sharp s is its own registration, not "ss"
    assert S.normalise_domain("stra\u00dfe.example") == "xn--strae-oqa.example"


def test_outlets_under_a_country_suffix_or_a_platform_stay_apart():
    # <generic word>.<country code> is a suffix even when it is not in the built-in list
    assert S.registrable_domain("www.monitor.co.ug") == "monitor.co.ug"
    assert S.registrable_domain("www.newvision.co.ug") == "newvision.co.ug"
    assert S.registrable_domain("news.example.com.kw") == "example.com.kw"
    assert S.registrable_domain("a.portal.edu.my") == "portal.edu.my"
    # each subdomain of a hosting platform is a different publisher
    assert S.normalise_domain("https://one.substack.com/p/x") == "one.substack.com"
    assert S.normalise_domain("https://two.substack.com/p/y") == "two.substack.com"
    assert S.normalise_domain("https://www.substack.com/about") == "substack.com"
    assert S.registrable_domain("deep.name.blogspot.co.uk") == "name.blogspot.co.uk"
    assert S.registrable_domain("x.github.io") == "x.github.io"
    # a host that is itself a suffix is a site, and reducing twice changes nothing
    assert S.registrable_domain("gov.uk") == "gov.uk" and S.registrable_domain("www.gov.uk") == "www.gov.uk"
    for name in ("monitor.co.ug", "one.substack.com", "bbc.co.uk", "www.gov.uk", "cnn.com"):
        assert S.registrable_domain(S.registrable_domain(name)) == name
    assert S.is_private_address("192.168.8.1") and S.is_private_address("fd7a::1")
    assert not S.is_private_address("151.101.0.81") and not S.is_private_address("x")


def test_urls():
    assert S.rdap_domain_url("desk.example") == "https://rdap.org/domain/desk.example"
    assert S.rdap_ip_url("192.0.2.1") == "https://rdap.org/ip/192.0.2.1"
    assert S.rdap_ip_url("2a04:4e42::81") == "https://rdap.org/ip/2a04:4e42::81"
    assert S.doh_url("www.desk.example", "CNAME") == "https://cloudflare-dns.com/dns-query?name=www.desk.example&type=CNAME"
    assert S.ct_url("desk.example") == "https://crt.sh/?q=desk.example&output=json&exclude=expired"


def test_parse_rdap_domain_and_ip():
    s = S.parse_rdap_domain(rdap_domain(DESK, registrant="Example Media Group", dnssec=True))
    assert s["name"] == DESK and s["registrar"] == "Example Registrar LLC" and s["registrar_iana_id"] == "9999"
    assert s["nameservers"] == ["ns1.dnsprovider.example", "ns2.dnsprovider.example"]
    assert s["registered"] == "2015-03-02T10:00:00Z" and s["expires"] == "2027-03-02T10:00:00Z"
    assert s["registrant"] == "Example Media Group" and s["dnssec"] is True
    assert s["status"] == ["client delete prohibited", "client transfer prohibited"]
    assert S.parse_rdap_domain({})["name"] is None
    a = S.parse_rdap_ip(rdap_ip_arin(IP_A))
    assert a["org"] == "Example Hosting Inc" and a["asn"] == ["64500"] and a["network"] == "EXHOST-1"
    assert a["range"] == "192.0.2.0 - 192.0.2.255" and a["country"] == "US"
    r = S.parse_rdap_ip(rdap_ip_ripe(IP_B))
    assert r["org"] == "Example Colo BV" and r["country"] == "NL" and r["asn"] == []
    assert r["remarks"] == ["Example Colo BV infrastructure"]
    # RIPE IPv6 shape: the registrant's name is its handle and its org is an ORG handle;
    # the administrative contact's name is the readable one
    v6 = {
        "name": "FASTLY-4E42",
        "handle": "2a04:4e42::/32",
        "startAddress": "2a04:4e42::",
        "endAddress": "2a04:4e42:ffff::",
        "country": "US",
        "entities": [
            {"handle": "FASTLY", "roles": ["registrant"], "vcardArray": ["vcard", [["fn", {}, "text", "FASTLY"], ["org", {}, "text", "ORG-FI26-RIPE"]]]},
            {"handle": "FRA59-RIPE", "roles": ["administrative", "technical"], "vcardArray": ["vcard", [["fn", {}, "text", "Fastly RIR Administrator"], ["org", {}, "text", "ORG-FI26-RIPE"]]]},
        ],
    }
    assert S.parse_rdap_ip(v6)["org"] == "Fastly RIR Administrator"
    only_handle = {"entities": [{"handle": "FASTLY", "roles": ["registrant"], "vcardArray": ["vcard", [["fn", {}, "text", "FASTLY"]]]}]}
    assert S.parse_rdap_ip(only_handle)["org"] == "FASTLY"
    assert S.parse_rdap_ip({})["org"] is None


def test_parse_doh_and_ct():
    s = S.parse_doh(doh(DESK, "MX", ["10 Mail.Desk.Example."]), "MX")
    assert s["rcode"] == "NOERROR" and s["records"] == ["10 mail.desk.example"]
    assert s["answers"][0]["name"] == DESK and s["answers"][0]["ttl"] == 300
    s = S.parse_doh(doh(DESK, "TXT", ['"v=spf1" "-all"']), "TXT")
    assert s["records"] == ["v=spf1-all"]
    assert S.parse_doh(doh(DESK, "A", [], status=3), "A")["rcode"] == "NXDOMAIN"
    # the resolver failing is not an answer
    for status, name in ((2, "SERVFAIL"), (5, "REFUSED")):
        with pytest.raises(S.LookupFailed, match=name):
            S.parse_doh({"Status": status}, "A")
    # a CNAME answer in an A query is not an A record
    assert S.parse_doh({"Status": 0, "Answer": [{"name": "x", "type": 5, "data": "y."}]}, "A")["records"] == []
    data = [
        {"issuer_name": "C=US, O=Let's Encrypt, CN=R11", "name_value": "desk.example\nwww.desk.example", "not_before": "2026-06-01T00:00:00"},
        {"issuer_name": "C=US, O=Amazon, CN=Amazon RSA 2048 M01", "name_value": "*.desk.example", "not_before": "2026-07-01T00:00:00"},
        {"issuer_name": "C=US, O=Amazon, CN=Amazon RSA 2048 M01", "name_value": "unrelated.example", "not_before": "2025-01-01T00:00:00"},
    ]
    c = S.parse_ct(data, DESK)
    assert c["certificates"] == 3 and c["names"] == ["*.desk.example", "desk.example", "www.desk.example"]
    assert c["other_names"] == ["unrelated.example"] and len(c["issuers"]) == 2
    assert c["earliest"] == "2025-01-01" and c["latest"] == "2026-07-01"
    assert S.parse_ct([], DESK)["earliest"] is None


def test_trace_resolvers_and_diff():
    t = S.parse_trace(TRACE_TEXT)
    assert t["ip"] == "198.51.100.7" and t["loc"] == "CH" and t["colo"] == "ZRH"
    scutil = (
        "DNS configuration\n\nresolver #1\n  nameserver[0] : 100.100.100.100\n  nameserver[1] : fd7a::53\n"
        "  if_index : 21 (utun5)\n\nresolver #2\n  search domain[0] : lan\n  nameserver[0] : 192.168.8.1\n"
        "  if_index : 11 (en0)\n\nresolver #3\n  nameserver[0] : 100.100.100.100\n  if_index : 21 (utun5)\n"
    )
    assert S.parse_resolvers(scutil, "darwin") == [
        {"nameserver": "100.100.100.100", "interface": "utun5", "default": True},
        {"nameserver": "fd7a::53", "interface": "utun5", "default": True},
        {"nameserver": "192.168.8.1", "interface": "en0", "default": True},
    ]
    assert S.parse_resolvers("# resolv\nnameserver 10.2.0.1\nnameserver 10.2.0.1\nsearch lan\n", "linux") == [
        {"nameserver": "10.2.0.1", "interface": None, "default": True}
    ]
    # what macOS prints with a tailnet and Wi-Fi: only the Wi-Fi resolver answers ordinary
    # lookups. The tailnet one is supplemental, one serves a single domain, and the
    # scoped section repeats the physical interface whatever the VPN does.
    real = (
        "DNS configuration\n\nresolver #1\n  search domain[0] : tail.example\n  nameserver[0] : 100.100.100.100\n"
        "  if_index : 22 (utun4)\n  flags    : Supplemental, Request A records\n\n"
        "resolver #2\n  nameserver[0] : 192.168.8.1\n  if_index : 11 (en0)\n  flags    : Request A records\n\n"
        "resolver #3\n  domain   : tail.example.\n  nameserver[0] : 100.100.100.100\n  if_index : 22 (utun4)\n\n"
        "resolver #4\n  domain   : local\n  options  : mdns\n\n"
        "DNS configuration (for scoped queries)\n\nresolver #1\n  nameserver[0] : 192.168.8.1\n  if_index : 11 (en0)\n\n"
        "resolver #2\n  nameserver[0] : 10.2.0.1\n  if_index : 30 (utun9)\n"
    )
    assert [(r["nameserver"], r["interface"], r["default"]) for r in S.parse_resolvers(real, "darwin")] == [
        ("100.100.100.100", "utun4", False),
        ("192.168.8.1", "en0", True),
        ("10.2.0.1", "utun9", False),
    ]
    assert S.is_tunnel_interface("utun4") and S.is_tunnel_interface("wg0") and not S.is_tunnel_interface("en0")
    old = S.parse_rdap_domain(rdap_domain(DESK))
    new = S.parse_rdap_domain(rdap_domain(DESK, registrar="Other Registrar Ltd", nameservers=("NS9.X.EXAMPLE",)))
    assert S.diff_summaries("rdap", old, new) == [
        ("nameservers", "ns1.dnsprovider.example, ns2.dnsprovider.example", "ns9.x.example"),
        ("registrar", "Example Registrar LLC", "Other Registrar Ltd"),
    ]
    assert S.diff_summaries("rdap", None, new) == [] and S.diff_summaries("dns", old, old) == []
    text = S.render_summary("rdap", DESK, new, None)
    assert text.startswith(f"rdap {DESK}\n  name: desk.example") and "registrar: Other Registrar Ltd" in text
    assert S.render_summary("ct", DESK, None, "HTTP 502") == f"ct {DESK}: error: HTTP 502\n"
    assert json.loads(json.dumps(new)) == new
