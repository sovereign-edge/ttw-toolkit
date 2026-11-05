"""Offline fixtures: RDAP, DNS-over-HTTPS, crt.sh and egress responses in the shapes the
real services use, for invented domains under the reserved .example TLD."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from ttw_domain import sources as S
from ttw_domain.core import DomainIntel

from ttw_core import store
from ttw_core.testing import json_response, make_fetcher

NOW = datetime(2026, 11, 5, 9, 0, 0, tzinfo=UTC)
DESK = "desk.example"
MIRROR = "mirror.example"
OTHER = "other.example"
IP_A = "192.0.2.10"
IP_B = "192.0.2.11"
IP_C = "192.0.2.12"
EXIT_IP = "198.51.100.7"


def text_response(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=body.encode(), headers={"content-type": "text/plain"})


# response builders ----------------------------------------------------------------------


def rdap_domain(
    name: str,
    registrar: str = "Example Registrar LLC",
    iana_id: str = "9999",
    nameservers: tuple[str, ...] = ("NS1.DNSPROVIDER.EXAMPLE", "NS2.DNSPROVIDER.EXAMPLE"),
    registrant: str | None = None,
    registered: str = "2015-03-02T10:00:00Z",
    expires: str = "2027-03-02T10:00:00Z",
    dnssec: bool = False,
) -> dict:
    entities = [
        {
            "objectClassName": "entity",
            "handle": iana_id,
            "roles": ["registrar"],
            "publicIds": [{"type": "IANA Registrar ID", "identifier": iana_id}],
            "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["fn", {}, "text", registrar]]],
        }
    ]
    if registrant:
        entities.append(
            {
                "objectClassName": "entity",
                "roles": ["registrant"],
                "vcardArray": [
                    "vcard",
                    [["version", {}, "text", "4.0"], ["fn", {}, "text", registrant], ["org", {}, "text", registrant]],
                ],
            }
        )
    return {
        "objectClassName": "domain",
        "handle": "123456_DOMAIN_EXAMPLE",
        "ldhName": name.upper(),
        "status": ["client transfer prohibited", "client delete prohibited"],
        "entities": entities,
        "events": [
            {"eventAction": "registration", "eventDate": registered},
            {"eventAction": "expiration", "eventDate": expires},
            {"eventAction": "last changed", "eventDate": "2026-01-10T08:00:00Z"},
            {"eventAction": "last update of RDAP database", "eventDate": "2026-11-05T08:59:00Z"},
        ],
        "secureDNS": {"delegationSigned": dnssec},
        "nameservers": [{"objectClassName": "nameserver", "ldhName": ns} for ns in nameservers],
        "rdapConformance": ["rdap_level_0"],
    }


def rdap_ip_arin(ip: str, org: str = "Example Hosting Inc", asn: tuple[str, ...] = ("64500",)) -> dict:
    return {
        "objectClassName": "ip network",
        "handle": "NET-192-0-2-0-1",
        "startAddress": "192.0.2.0",
        "endAddress": "192.0.2.255",
        "ipVersion": "v4",
        "name": "EXHOST-1",
        "type": "DIRECT ALLOCATION",
        "country": "US",
        "arin_originas0_originautnums": list(asn),
        "entities": [
            {
                "handle": "EXHO",
                "roles": ["registrant"],
                "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["fn", {}, "text", org]]],
            }
        ],
    }


def rdap_ip_ripe(ip: str, org: str = "Example Colo BV", country: str = "NL", name: str = "EXCOLO-NL") -> dict:
    return {
        "objectClassName": "ip network",
        "handle": "192.0.2.0 - 192.0.2.255",
        "startAddress": "192.0.2.0",
        "endAddress": "192.0.2.255",
        "ipVersion": "v4",
        "name": name,
        "type": "ASSIGNED PA",
        "country": country,
        "entities": [
            {
                "handle": "EXC-MNT",
                "roles": ["registrant"],
                "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["fn", {}, "text", "EXC-MNT"]]],
            },
            {
                "handle": "ORG-EX1-RIPE",
                "roles": ["registrant"],
                "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["fn", {}, "text", org]]],
            },
        ],
        "remarks": [{"description": [f"{org} infrastructure"]}],
    }


def doh(name: str, rtype: str, records: list[str], status: int = 0) -> dict:
    code = S.DNS_TYPE_CODES[rtype]
    out = {
        "Status": status,
        "TC": False,
        "RD": True,
        "RA": True,
        "AD": False,
        "CD": False,
        "Question": [{"name": name, "type": code}],
    }
    if status == 0:
        out["Answer"] = [{"name": name, "type": code, "TTL": 300, "data": r} for r in records]
    else:
        out["Authority"] = [{"name": "example", "type": 6, "TTL": 900, "data": "a.iana-servers.net. hostmaster. 1 1800 900 604800 900"}]
    return out


def ct(domain: str, names: list[str], issuer: str = "C=US, O=Let's Encrypt, CN=R11") -> list[dict]:
    out = []
    for i, name in enumerate(names):
        out.append(
            {
                "issuer_ca_id": 1,
                "issuer_name": issuer,
                "common_name": name.split("\n")[0],
                "name_value": name,
                "id": 1000 + i,
                "entry_timestamp": f"2026-06-0{i + 1}T00:00:00",
                "not_before": f"2026-06-0{i + 1}T00:00:00",
                "not_after": f"2026-09-0{i + 1}T00:00:00",
                "serial_number": f"0{i}",
                "result_count": 1,
            }
        )
    return out


TRACE_TEXT = f"fl=1a2b\nh=cloudflare-dns.com\nip={EXIT_IP}\nts=1793831471.000\nvisit_scheme=https\nuag=x\ncolo=ZRH\nloc=CH\nwarp=off\ngateway=off\n"


def rdap_exit() -> dict:
    return rdap_ip_ripe(EXIT_IP, org="Proton AG", country="CH", name="PROTON-VPN-NET")


# route tables ---------------------------------------------------------------------------


def desk_routes(later: bool = False) -> dict:
    r = {
        S.rdap_domain_url(DESK): json_response(
            json.dumps(
                rdap_domain(
                    DESK,
                    registrar="Other Registrar Ltd" if later else "Example Registrar LLC",
                    nameservers=("NS1.DNSPROVIDER.EXAMPLE", "NS2.DNSPROVIDER.EXAMPLE"),
                )
            )
        ),
        S.doh_url(DESK, "A"): json_response(json.dumps(doh(DESK, "A", [IP_C] if later else [IP_A, IP_B]))),
        S.doh_url(DESK, "AAAA"): json_response(json.dumps(doh(DESK, "AAAA", []))),
        S.doh_url(DESK, "NS"): json_response(json.dumps(doh(DESK, "NS", ["ns1.dnsprovider.example.", "ns2.dnsprovider.example."]))),
        S.doh_url(DESK, "MX"): json_response(json.dumps(doh(DESK, "MX", ["10 mail.desk.example."]))),
        S.doh_url(DESK, "TXT"): json_response(json.dumps(doh(DESK, "TXT", ['"v=spf1 include:_spf.mailhost.example ~all"', '"google-site-verification=abc"']))),
        S.doh_url("www." + DESK, "CNAME"): json_response(json.dumps(doh("www." + DESK, "CNAME", ["desk.example.cdn.example."]))),
        S.ct_url(DESK): json_response(json.dumps(ct(DESK, [DESK + "\nwww." + DESK, "*." + DESK, "mail." + DESK]))),
    }
    return r


def mirror_routes() -> dict:
    return {
        S.rdap_domain_url(MIRROR): json_response(
            json.dumps(rdap_domain(MIRROR, registrant="REDACTED FOR PRIVACY", registered="2026-02-01T00:00:00Z"))
        ),
        S.doh_url(MIRROR, "A"): json_response(json.dumps(doh(MIRROR, "A", [IP_A]))),
        S.doh_url(MIRROR, "AAAA"): json_response(json.dumps(doh(MIRROR, "AAAA", []))),
        S.doh_url(MIRROR, "NS"): json_response(json.dumps(doh(MIRROR, "NS", ["ns1.dnsprovider.example.", "ns2.dnsprovider.example."]))),
        S.doh_url(MIRROR, "MX"): json_response(json.dumps(doh(MIRROR, "MX", ["10 mx.mailhost.example."]))),
        S.doh_url(MIRROR, "TXT"): json_response(json.dumps(doh(MIRROR, "TXT", []))),
        S.doh_url("www." + MIRROR, "CNAME"): json_response(json.dumps(doh("www." + MIRROR, "CNAME", []))),
        S.ct_url(MIRROR): httpx.Response(502, content=b"<html>502 Bad Gateway</html>", headers={"content-type": "text/html"}),
    }


def other_routes() -> dict:
    return {
        S.rdap_domain_url(OTHER): json_response(json.dumps({"errorCode": 404, "title": "Not Found"}), status=404),
        S.doh_url(OTHER, "A"): json_response(json.dumps(doh(OTHER, "A", [], status=3))),
        S.doh_url(OTHER, "AAAA"): json_response(json.dumps(doh(OTHER, "AAAA", [], status=3))),
        S.doh_url(OTHER, "NS"): json_response(json.dumps(doh(OTHER, "NS", [], status=3))),
        S.doh_url(OTHER, "MX"): json_response(json.dumps(doh(OTHER, "MX", [], status=3))),
        S.doh_url(OTHER, "TXT"): json_response(json.dumps(doh(OTHER, "TXT", [], status=3))),
        S.doh_url("www." + OTHER, "CNAME"): json_response(json.dumps(doh("www." + OTHER, "CNAME", [], status=3))),
        S.ct_url(OTHER): json_response("[]"),
    }


def ip_routes() -> dict:
    return {
        S.rdap_ip_url(IP_A): json_response(json.dumps(rdap_ip_arin(IP_A))),
        S.rdap_ip_url(IP_B): json_response(json.dumps(rdap_ip_ripe(IP_B))),
        S.rdap_ip_url(IP_C): json_response(json.dumps(rdap_ip_ripe(IP_C, org="Other Hosting GmbH", country="DE", name="OTHERHOST-DE"))),
        S.rdap_ip_url(EXIT_IP): json_response(json.dumps(rdap_exit())),
    }


def egress_routes() -> dict:
    return {
        S.TRACE_URL: text_response(TRACE_TEXT),
        S.IPIFY_URL: json_response(json.dumps({"ip": EXIT_IP})),
    }


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    monkeypatch.delenv("TTW_OPSEC_EXPECT", raising=False)
    monkeypatch.delenv("TTW_OPSEC_FORBID", raising=False)
    return d


@pytest.fixture
def routes() -> dict:
    return {**desk_routes(), **mirror_routes(), **other_routes(), **ip_routes(), **egress_routes()}


def tunnel_resolvers() -> list[dict]:
    return [{"nameserver": "10.2.0.1", "interface": "utun4"}]


def lan_resolvers() -> list[dict]:
    return [{"nameserver": "192.168.8.1", "interface": "en0"}]


def make_intel(
    data_dir: Path, routes: dict, now: datetime = NOW, resolvers=tunnel_resolvers, env: dict | None = None
) -> DomainIntel:
    conn = store.connect(data_dir / "ttw.db")
    return DomainIntel(
        conn=conn,
        fetcher=make_fetcher(routes, now=lambda: now),
        data_dir=data_dir,
        now=now,
        resolvers=resolvers,
        env=env if env is not None else {},
    )


@pytest.fixture
def intel(data_dir, routes) -> DomainIntel:
    i = make_intel(data_dir, routes)
    yield i
    i.conn.close()
