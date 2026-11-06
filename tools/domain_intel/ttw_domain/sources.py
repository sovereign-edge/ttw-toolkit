"""URL builders and parsers for the sources domain-intel reads. No I/O.

Sources, all free and keyless:
- RDAP through the rdap.org bootstrap (https://rdap.org/domain/<d>, /ip/<a>), which
  redirects to the registry's own RDAP server; the final URL is recorded.
- DNS over HTTPS at Cloudflare (https://cloudflare-dns.com/dns-query) with the JSON
  answer format, so every DNS answer is a capture like any other response.
- Certificate transparency through crt.sh's JSON output.
- The egress address through Cloudflare's cdn-cgi/trace and ipify, for the opsec check.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import quote, urlsplit

RDAP_BASE = "https://rdap.org"
DOH_BASE = "https://cloudflare-dns.com/dns-query"
CT_BASE = "https://crt.sh/"
TRACE_URL = "https://cloudflare-dns.com/cdn-cgi/trace"
IPIFY_URL = "https://api.ipify.org?format=json"

DNS_TYPES = ("A", "AAAA", "NS", "MX", "TXT")
DNS_TYPE_CODES = {"A": 1, "NS": 2, "CNAME": 5, "MX": 15, "TXT": 16, "AAAA": 28}
DNS_RCODES = {0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 5: "REFUSED"}
RDAP_IP_MAX = 8

# Second-level public suffixes under which the registrable domain has three labels.
# An approximation of the public suffix list that covers the outlets this toolkit meets.
_TWO_LEVEL_SUFFIXES = {
    "ac.uk", "co.uk", "gov.uk", "org.uk", "net.uk", "me.uk", "ltd.uk", "plc.uk", "nhs.uk",
    "com.au", "net.au", "org.au", "gov.au", "edu.au", "id.au",
    "co.nz", "net.nz", "org.nz", "govt.nz",
    "co.jp", "ne.jp", "or.jp", "go.jp", "ac.jp",
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn",
    "com.hk", "org.hk", "gov.hk", "edu.hk", "net.hk",
    "com.tw", "org.tw", "gov.tw", "edu.tw", "net.tw",
    "co.kr", "or.kr", "go.kr", "ne.kr", "re.kr",
    "com.sg", "org.sg", "gov.sg", "edu.sg",
    "com.my", "org.my", "gov.my",
    "co.in", "net.in", "org.in", "gov.in", "ac.in", "nic.in",
    "com.pk", "gov.pk", "org.pk",
    "com.ph", "gov.ph", "org.ph",
    "co.id", "or.id", "go.id", "ac.id",
    "com.vn", "gov.vn", "org.vn",
    "co.th", "go.th", "or.th", "ac.th",
    "com.br", "org.br", "gov.br", "net.br",
    "com.ar", "gov.ar", "org.ar",
    "com.mx", "gob.mx", "org.mx",
    "com.co", "gov.co", "org.co",
    "com.pe", "gob.pe", "org.pe",
    "com.ve", "gob.ve", "org.ve",
    "co.za", "org.za", "gov.za", "ac.za", "net.za",
    "com.ng", "gov.ng", "org.ng",
    "co.ke", "go.ke", "or.ke",
    "com.eg", "gov.eg", "org.eg",
    "com.tr", "gov.tr", "org.tr", "net.tr", "edu.tr",
    "com.ua", "gov.ua", "org.ua", "net.ua", "in.ua", "kiev.ua", "kyiv.ua",
    "co.il", "org.il", "gov.il", "ac.il", "net.il",
    "com.sa", "gov.sa", "org.sa",
    "com.qa", "gov.qa", "org.qa",
    "com.lb", "gov.lb", "org.lb",
    "com.kz", "gov.kz", "org.kz",
    "com.by", "gov.by", "org.by",
    "com.ru", "org.ru", "net.ru", "msk.ru", "spb.ru",
    "com.pl", "org.pl", "net.pl", "gov.pl", "edu.pl",
    "co.at", "or.at", "gv.at", "ac.at",
    "com.de", "co.de",
    "co.it", "gov.it", "edu.it",
    "com.es", "org.es", "gob.es", "nom.es",
    "com.pt", "gov.pt", "org.pt", "edu.pt",
    "co.hu", "org.hu", "gov.hu",
    "com.gr", "org.gr", "gov.gr", "edu.gr",
    "co.rs", "org.rs", "gov.rs", "edu.rs",
    "com.hr",
    "com.ge", "gov.ge", "org.ge",
    "com.az", "gov.az", "org.az",
    "com.am", "gov.am", "org.am",
    "org.mo", "gov.mo", "com.mo", "edu.mo",
    "com.mm", "gov.mm", "org.mm",
    "com.np", "gov.np", "org.np",
    "com.bd", "gov.bd", "org.bd",
    "com.lk", "gov.lk", "org.lk",
    "com.kh", "gov.kh", "org.kh",
    "com.fj", "gov.fj", "org.fj",
    "com.pg", "gov.pg", "org.pg",
    "parliament.uk", "police.uk", "mod.uk", "judiciary.uk",
}
# Further two-level suffixes that the generic rule below does not cover.
_TWO_LEVEL_SUFFIXES |= {
    "idv.tw", "go.tz", "or.tz", "ne.tz", "go.ug", "or.ug", "ne.ug", "sc.ug", "or.mu",
    "gv.ao", "og.ao", "go.cr", "or.cr", "sch.uk", "edu.uk",
}
# <one of these>.<two-letter country code> is a public suffix almost everywhere
# (co.ug, com.kw, net.my, edu.my, mil.cn): outlets under it are separate registrations.
_GENERIC_SECOND_LEVEL = {"co", "com", "net", "org", "gov", "edu", "ac", "mil", "gob", "govt"}
# Hosting platforms where each subdomain is a different publisher. A name under one of
# these keeps its own label (one.substack.com); www.<platform> is the platform itself.
_PLATFORM_SUFFIXES = {
    "substack.com", "blogspot.com", "wordpress.com", "medium.com", "tumblr.com",
    "livejournal.com", "typepad.com", "weebly.com", "wixsite.com", "over-blog.com",
    "github.io", "gitlab.io", "ghost.io", "webflow.io", "readthedocs.io", "neocities.org",
    "netlify.app", "vercel.app", "web.app", "pages.dev", "workers.dev", "fly.dev",
    "onrender.com", "herokuapp.com", "firebaseapp.com", "appspot.com", "azurewebsites.net",
    "cloudfront.net", "s3.amazonaws.com", "mystrikingly.com", "jimdofree.com", "blogspot.co.uk",
    "blogspot.de", "blogspot.fr", "blogspot.ru", "blogspot.hk", "blogspot.tw", "blogspot.jp",
}
_LABEL_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_HANDLE_RE = re.compile(r"^[A-Z0-9-]+-(RIPE|ARIN|APNIC|AFRINIC|LACNIC|MNT)$")


# names -----------------------------------------------------------------------------------


def _suffix_labels(labels: list[str]) -> int:
    """How many trailing labels form the public suffix of a host."""
    if len(labels) >= 2:
        two = ".".join(labels[-2:])
        if two in _TWO_LEVEL_SUFFIXES:
            return 2
        if len(labels[-1]) == 2 and labels[-2] in _GENERIC_SECOND_LEVEL:
            return 2
    return 1


def registrable_domain(host: str) -> str:
    """'www.bbc.co.uk' -> 'bbc.co.uk', 'edition.cnn.com' -> 'cnn.com',
    'www.monitor.co.ug' -> 'monitor.co.ug', 'one.substack.com' stays as it is.

    An approximation of the public suffix list: a built-in list of two-level suffixes,
    a rule for <generic word>.<country code>, and the hosting platforms whose
    subdomains are separate publishers. A host that is itself a suffix is returned
    unchanged (gov.uk is a site)."""
    labels = [x for x in host.lower().strip(".").split(".") if x]
    for n in (3, 2):
        if len(labels) > n and ".".join(labels[-n:]) in _PLATFORM_SUFFIXES:
            if labels[-n - 1] == "www":
                return ".".join(labels[-n:])
            return ".".join(labels[-n - 1 :])
    keep = _suffix_labels(labels) + 1
    return ".".join(labels[-keep:]) if len(labels) > keep else ".".join(labels)


def _idna(host: str) -> str:
    """ASCII form of a host. IDNA 2008 when the idna package is there (the 2003 codec in
    the standard library turns the German sharp s into ss, a different registration)."""
    try:
        import idna
    except ImportError:
        return host.encode("idna").decode("ascii")
    return idna.encode(host, uts46=True, transitional=False).decode("ascii")


def normalise_domain(text: str, reduce: bool = True) -> str:
    """A domain from a bare name or a URL, lowercase, IDNA-encoded, without a trailing
    dot. With reduce the registrable domain is returned (www.x.com -> x.com)."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("empty domain")
    try:
        ipaddress.ip_address(raw.strip("[]"))
    except ValueError:
        pass
    else:
        raise ValueError(f"{raw} is an address, not a domain")
    if "://" in raw or "/" in raw or ":" in raw or "@" in raw or raw.lower().startswith("www."):
        if "://" not in raw:
            raw = "https://" + raw
        try:
            host = urlsplit(raw).hostname or ""
        except ValueError as exc:
            raise ValueError(f"not a valid domain: {text!r}") from exc
    else:
        host = raw
    host = host.strip().strip(".").lower()
    if not host:
        raise ValueError(f"no host in {text!r}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(f"{host} is an address, not a domain")
    try:
        host = _idna(host)
    except UnicodeError as exc:
        raise ValueError(f"not a valid domain: {text!r}") from exc
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL_RE.match(x) for x in labels):
        raise ValueError(f"not a valid domain: {text!r}")
    return registrable_domain(host) if reduce else host


def is_private_address(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback or addr.is_link_local


# urls ------------------------------------------------------------------------------------


def rdap_domain_url(domain: str) -> str:
    return f"{RDAP_BASE}/domain/{quote(domain)}"


def rdap_ip_url(ip: str) -> str:
    # colons stay literal: rdap.org answers 400 to a percent-encoded IPv6 address
    return f"{RDAP_BASE}/ip/{quote(ip, safe=':')}"


def doh_url(name: str, rtype: str) -> str:
    return f"{DOH_BASE}?name={quote(name)}&type={rtype}"


def ct_url(domain: str) -> str:
    return f"{CT_BASE}?q={quote(domain)}&output=json&exclude=expired"


# rdap ------------------------------------------------------------------------------------


def _vcard_values(entity: dict, keys: tuple[str, ...] = ("fn", "org")) -> list[str]:
    out: list[str] = []
    vcard = entity.get("vcardArray") or []
    if len(vcard) == 2 and isinstance(vcard[1], list):
        for item in vcard[1]:
            if isinstance(item, list) and len(item) >= 4 and item[0] in keys:
                value = item[3]
                if isinstance(value, list):
                    value = " ".join(str(v) for v in value if v)
                if value and str(value).strip():
                    out.append(str(value).strip())
    return out


def _entities_with_role(data: dict, role: str) -> list[dict]:
    out = []
    for e in data.get("entities") or []:
        if role in (e.get("roles") or []):
            out.append(e)
        for sub in e.get("entities") or []:
            if role in (sub.get("roles") or []):
                out.append(sub)
    return out


def _event(data: dict, action: str) -> str | None:
    for e in data.get("events") or []:
        if e.get("eventAction") == action and e.get("eventDate"):
            return str(e["eventDate"])
    return None


def parse_rdap_domain(data: dict[str, Any]) -> dict:
    """Comparable summary of an RDAP domain object."""
    registrars = _entities_with_role(data, "registrar")
    registrar = None
    iana_id = None
    for e in registrars:
        names = _vcard_values(e)
        if names:
            registrar = names[0]
        for pid in e.get("publicIds") or []:
            if "iana" in str(pid.get("type", "")).lower():
                iana_id = str(pid.get("identifier"))
        if registrar:
            break
    registrant = None
    for e in _entities_with_role(data, "registrant"):
        names = _vcard_values(e)
        if names:
            registrant = names[0]
            break
    secure = data.get("secureDNS") or {}
    return {
        "name": str(data.get("ldhName") or data.get("unicodeName") or "").lower() or None,
        "status": sorted(str(s) for s in data.get("status") or []),
        "registered": _event(data, "registration"),
        "expires": _event(data, "expiration"),
        "changed": _event(data, "last changed"),
        "nameservers": sorted(
            str(n.get("ldhName") or "").lower().rstrip(".")
            for n in data.get("nameservers") or []
            if n.get("ldhName")
        ),
        "registrar": registrar,
        "registrar_iana_id": iana_id,
        "registrant": registrant,
        "dnssec": bool(secure.get("delegationSigned")) if secure else None,
    }


def _org_name(data: dict[str, Any]) -> str | None:
    """The organisation behind a network: a registrant's name that is not a registry
    handle, else its org field, else any entity's name, else the registrant's handle."""
    tiers: list[list[str]] = [[], [], [], []]

    def handle_like(value: str, entity: dict) -> bool:
        return value == entity.get("handle") or bool(_HANDLE_RE.match(value))

    registrants = _entities_with_role(data, "registrant")
    for e in registrants:
        for v in _vcard_values(e, ("fn",)):
            tiers[0 if not handle_like(v, e) else 3].append(v)
        for v in _vcard_values(e, ("org",)):
            if not handle_like(v, e):
                tiers[1].append(v)
    for e in data.get("entities") or []:
        if e in registrants:
            continue
        for v in _vcard_values(e, ("fn",)):
            if not handle_like(v, e):
                tiers[2].append(v)
    for tier in tiers:
        if tier:
            return tier[0]
    return None


def parse_rdap_ip(data: dict[str, Any]) -> dict:
    """Comparable summary of an RDAP IP network object (ARIN, RIPE, APNIC shapes)."""
    org = _org_name(data)
    asns: list[str] = []
    for key, value in data.items():
        if "originas" in key.lower() and isinstance(value, list):
            asns += [str(v) for v in value]
    remarks = []
    for r in data.get("remarks") or []:
        for line in r.get("description") or []:
            if line and line not in remarks:
                remarks.append(str(line))
    return {
        "network": data.get("name"),
        "handle": data.get("handle"),
        "range": (
            f"{data.get('startAddress')} - {data.get('endAddress')}"
            if data.get("startAddress")
            else None
        ),
        "country": data.get("country"),
        "org": org,
        "asn": sorted(set(asns)),
        "type": data.get("type"),
        "remarks": remarks[:3],
    }


# dns -------------------------------------------------------------------------------------


class LookupFailed(ValueError):
    """The source answered, but with a failure of its own (a DNS SERVFAIL inside an
    HTTP 200). Recorded as a failed lookup so it is never diffed as a real answer."""


def parse_doh(data: dict[str, Any], rtype: str) -> dict:
    """Comparable summary of a DNS JSON answer: the records of the asked type.

    NOERROR and NXDOMAIN are answers. Any other response code (SERVFAIL, REFUSED) is the
    resolver failing, and raises LookupFailed: stored as an answer it would read as
    every record vanishing and coming back."""
    code = DNS_TYPE_CODES.get(rtype)
    status = int(data.get("Status", -1))
    if status not in (0, 3):
        raise LookupFailed(f"the resolver answered {DNS_RCODES.get(status, status)}")
    records: list[str] = []
    answers: list[dict] = []
    for a in data.get("Answer") or []:
        answers.append(
            {
                "name": str(a.get("name", "")).rstrip("."),
                "type": a.get("type"),
                "ttl": a.get("TTL"),
                "data": a.get("data"),
            }
        )
        if a.get("type") == code:
            value = str(a.get("data") or "")
            if rtype == "TXT":
                value = value.strip().strip('"').replace('" "', "")
            elif rtype in ("NS", "CNAME", "MX"):
                value = value.lower().rstrip(".")
            records.append(value)
    return {
        "rcode": DNS_RCODES.get(status, str(status)),
        "records": sorted(set(records)),
        "answers": answers,
    }


# certificate transparency ----------------------------------------------------------------


def parse_ct(data: list[dict[str, Any]], domain: str) -> dict:
    """Comparable summary of crt.sh's JSON list: distinct names, issuers, date range."""
    names: set[str] = set()
    issuers: set[str] = set()
    dates: list[str] = []
    for entry in data:
        for name in str(entry.get("name_value") or "").split("\n"):
            name = name.strip().lower()
            if name:
                names.add(name)
        if entry.get("issuer_name"):
            issuers.add(str(entry["issuer_name"]))
        if entry.get("not_before"):
            dates.append(str(entry["not_before"])[:10])
    suffix = "." + domain.lower()
    in_scope = sorted(n for n in names if n == domain.lower() or n.endswith(suffix))
    return {
        "certificates": len(data),
        "names": in_scope,
        "other_names": sorted(names - set(in_scope))[:50],
        "issuers": sorted(issuers),
        "earliest": min(dates) if dates else None,
        "latest": max(dates) if dates else None,
    }


# egress and resolvers --------------------------------------------------------------------


def parse_trace(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def parse_resolvers(text: str, flavour: str) -> list[dict]:
    """Local resolvers from `scutil --dns` output (darwin) or resolv.conf (linux).

    Each has a `default` flag: True for the resolvers ordinary lookups go to. On darwin
    that is the first section only, without the blocks that serve one domain (a
    `domain` line) or are marked Supplemental; the scoped section always repeats the
    physical interface's resolver and says nothing about where queries leave."""
    out: list[dict] = []
    if flavour == "darwin":
        block: dict | None = None
        scoped = False

        def flush() -> None:
            if block:
                for s in block["servers"]:
                    out.append(
                        {
                            "nameserver": s,
                            "interface": block["iface"],
                            "default": not (scoped_block or block["domain"] or block["extra"]),
                        }
                    )

        scoped_block = False
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("DNS configuration"):
                flush()
                block = None
                scoped = "scoped" in line
            elif line.startswith("resolver #"):
                flush()
                block = {"servers": [], "iface": None, "domain": False, "extra": False}
                scoped_block = scoped
            elif block is None:
                continue
            elif line.startswith("nameserver["):
                block["servers"].append(line.split(":", 1)[1].strip())
            elif line.startswith("if_index"):
                m = re.search(r"\(([^)]+)\)", line)
                block["iface"] = m.group(1) if m else None
            elif line.startswith("domain"):
                block["domain"] = True
            elif line.startswith("flags") and "Supplemental" in line:
                block["extra"] = True
        flush()
    else:
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "nameserver":
                out.append({"nameserver": parts[1], "interface": None, "default": True})
    unique: dict[tuple, dict] = {}
    for r in out:
        key = (r["nameserver"], r["interface"])
        if key in unique:
            unique[key]["default"] = unique[key]["default"] or r["default"]
        else:
            unique[key] = r
    return list(unique.values())


def is_tunnel_interface(name: str | None) -> bool:
    n = (name or "").lower()
    return n.startswith(("utun", "tun", "tap", "wg", "ppp", "ipsec", "proton", "nord"))


# comparison -------------------------------------------------------------------------------

# The field name of an A/AAAA change that stayed inside the same hosting networks.
ROTATION_FIELD = "records (rotation within the same network)"

COMPARED_FIELDS = {
    "rdap": ("status", "registered", "expires", "nameservers", "registrar", "registrant", "dnssec"),
    "dns": ("rcode", "records"),
    "ct": ("names", "issuers"),
    "ip": ("network", "handle", "range", "country", "org", "asn"),
}


def _render(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def diff_summaries(source: str, old: dict | None, new: dict | None) -> list[tuple[str, str, str]]:
    """(field, old, new) for every compared field whose rendered value differs."""
    if old is None or new is None:
        return []
    out = []
    for field in COMPARED_FIELDS.get(source, ()):
        a, b = _render(old.get(field)), _render(new.get(field))
        if a != b:
            out.append((field, a, b))
    return out


def render_summary(source: str, target: str, summary: dict | None, error: str | None) -> str:
    """Readable text of one lookup for the data/text mirror and the reports."""
    head = f"{source} {target}"
    if summary is None:
        return f"{head}: error: {error or 'unknown'}\n"
    lines = [head]
    for k, v in summary.items():
        if k == "answers":
            continue
        rendered = _render(v)
        if rendered:
            lines.append(f"  {k}: {rendered}")
    return "\n".join(lines) + "\n"
