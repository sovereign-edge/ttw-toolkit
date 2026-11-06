"""Operator opsec: what the network sees of this machine, and a checklist.

The check reads the egress address from two services (Cloudflare's trace endpoint and
ipify), looks the address up in RDAP, lists the local resolvers, and compares what it
found with the operator's expectations from the environment:

  TTW_OPSEC_EXPECT  comma-separated tokens; at least one must match the exit network
                    (M247, Proton, CH, AS9009)
  TTW_OPSEC_FORBID  comma-separated tokens that must not match (the home ISP)

A token is matched by what it looks like: two letters are a country code and must equal
the network's country or the exit country; AS1234 is compared with the network's origin
AS numbers; anything else is looked for in the network's name, organisation and handle.
Expected tokens must match as whole words (CH never matches inside Charter); forbidden
tokens match anywhere, because a missed match there is the unsafe direction.

The check fails closed. When the two services see different addresses, both networks
are looked up and both must satisfy the expectations. When a network cannot be looked
up and an expectation is set, the check fails: an exit that cannot be verified is not
a verified exit.

Every response is a capture. Nothing here changes any setting.
"""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime
from typing import TYPE_CHECKING

from ttw_core import USER_AGENT
from ttw_core.timeutil import iso_z
from ttw_domain import sources as S

if TYPE_CHECKING:
    from ttw_domain.core import DomainIntel

PASS, WARN, FAIL = "pass", "warn", "fail"


def _split(text: str | None) -> list[str]:
    return [x.strip() for x in (text or "").split(",") if x.strip()]


_ASN_RE = re.compile(r"^as\s?(\d+)$")


def _digits(value: object) -> str:
    return re.sub(r"\D", "", str(value))


def token_matches(
    token: str, network: dict, countries: set[str], whole_word: bool
) -> bool | None:
    """Whether one expectation token matches a network. None means it cannot be told:
    an AS number was asked for and the registry gave none for this network."""
    t = token.strip().lower()
    asn = _ASN_RE.match(t)
    if asn:
        known = {_digits(a) for a in network.get("asn") or [] if _digits(a)}
        return (asn.group(1) in known) if known else None
    if len(t) == 2 and t.isalpha():
        return t in {c.lower() for c in countries if c}
    names = " ".join(str(network.get(k) or "") for k in ("network", "org", "handle")).lower()
    if not whole_word:
        return t in names
    return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", names) is not None


def _label(network: dict) -> str:
    return f"{network.get('org') or network.get('network')} ({network.get('country') or '?'})"


def _family(ip: str) -> int | None:
    try:
        return ipaddress.ip_address(ip).version
    except ValueError:
        return None


def run_check(
    intel: DomainIntel, expect: list[str] | None = None, forbid: list[str] | None = None
) -> dict:
    expect = expect if expect is not None else _split(intel.env.get("TTW_OPSEC_EXPECT"))
    forbid = forbid if forbid is not None else _split(intel.env.get("TTW_OPSEC_FORBID"))
    ran_at = iso_z(intel.now())
    captures: list[int] = []
    checks: list[dict] = []

    trace = intel.get(S.TRACE_URL, "egress trace", S.parse_trace, text=True)
    captures.append(trace.capture_id)
    ipify = intel.get(S.IPIFY_URL, "egress ipify", lambda d: {"ip": d.get("ip")})
    captures.append(ipify.capture_id)
    trace_ip = (trace.summary or {}).get("ip")
    ipify_ip = (ipify.summary or {}).get("ip")
    egress = {
        "ip": trace_ip or ipify_ip,
        "country": (trace.summary or {}).get("loc"),
        "colo": (trace.summary or {}).get("colo"),
        "warp": (trace.summary or {}).get("warp"),
        "trace_ip": trace_ip,
        "ipify_ip": ipify_ip,
        "trace_error": trace.error,
        "ipify_error": ipify.error,
    }
    if trace_ip and ipify_ip:
        if trace_ip == ipify_ip:
            checks.append(
                {"name": "egress address", "state": PASS, "detail": f"both services see {trace_ip}"}
            )
        elif {_family(trace_ip), _family(ipify_ip)} == {4, 6}:
            checks.append(
                {
                    "name": "egress address",
                    "state": PASS,
                    "detail": f"Cloudflare sees {trace_ip}, ipify sees {ipify_ip}: one address "
                    "per protocol family; both networks are checked below",
                }
            )
        else:
            checks.append(
                {
                    "name": "egress address",
                    "state": WARN,
                    "detail": f"Cloudflare sees {trace_ip}, ipify sees {ipify_ip}: split "
                    "tunnelling, a changing exit, or a proxy on one route; both networks "
                    "are checked below",
                }
            )
    elif trace_ip or ipify_ip:
        checks.append(
            {
                "name": "egress address",
                "state": WARN,
                "detail": f"only one service answered ({trace.error or ipify.error})",
            }
        )
    else:
        checks.append(
            {
                "name": "egress address",
                "state": FAIL,
                "detail": f"neither service answered: {trace.error}; {ipify.error}",
            }
        )

    # Every distinct address the services saw is looked up and graded: a forbidden
    # network on either route is a leak, whichever service happened to see it.
    addresses = list(dict.fromkeys(ip for ip in (trace_ip, ipify_ip) if ip))
    networks: dict[str, dict | None] = {}
    unverified: list[str] = []
    for ip in addresses:
        lk = intel.get(S.rdap_ip_url(ip), f"ip {ip}", S.parse_rdap_ip)
        captures.append(lk.capture_id)
        networks[ip] = lk.summary
        if lk.summary is None:
            unverified.append(f"{ip} ({lk.error})")
    network = networks.get(egress["ip"]) if egress["ip"] else None
    known = {ip: n for ip, n in networks.items() if n is not None}
    seen = "; ".join(f"{ip}: {_label(n)}" for ip, n in known.items())

    def countries(ip: str, n: dict) -> set[str]:
        # the trace's own country belongs to the address the trace saw
        return {n.get("country") or "", (egress["country"] or "") if ip == trace_ip else ""}

    if unverified and not (expect or forbid):
        checks.append(
            {
                "name": "exit network",
                "state": WARN,
                "detail": "RDAP lookup failed: " + "; ".join(unverified),
            }
        )
    if addresses and expect:
        misses = [
            f"{ip}: {_label(n)}"
            for ip, n in known.items()
            if not any(token_matches(e, n, countries(ip, n), True) for e in expect)
        ]
        hits = sorted(
            {
                e
                for ip, n in known.items()
                for e in expect
                if token_matches(e, n, countries(ip, n), True)
            }
        )
        if unverified:
            state, detail = FAIL, (
                "could not look up the network of " + "; ".join(unverified) + ": the exit "
                "is unverified, which is not the same as expected"
            )
        elif misses:
            state, detail = FAIL, (
                f"{'; '.join(misses)} matches none of {', '.join(expect)}: is the VPN on?"
            )
        else:
            state, detail = PASS, f"{seen} matches {', '.join(hits)}"
        checks.append({"name": "exit network expected", "state": state, "detail": detail})
    elif addresses and known and not unverified:
        checks.append(
            {
                "name": "exit network expected",
                "state": WARN,
                "detail": f"{seen}; no expectation set (TTW_OPSEC_EXPECT)",
            }
        )
    if addresses and forbid:
        hits, blind = [], []
        for ip, n in known.items():
            for f in forbid:
                verdict = token_matches(f, n, countries(ip, n), False)
                if verdict:
                    hits.append(f"{ip}: {_label(n)} matches forbidden {f}")
                elif verdict is None:
                    blind.append(f)
        if hits:
            state, detail = FAIL, "; ".join(hits)
        elif unverified:
            state, detail = FAIL, (
                "could not look up the network of " + "; ".join(unverified) + ": cannot "
                "tell that it is not the home network"
            )
        elif blind:
            state, detail = WARN, (
                f"{seen}: the registry gave no AS number, so "
                f"{', '.join(dict.fromkeys(blind))} cannot be compared; name the network too"
            )
        else:
            state, detail = PASS, f"{seen} matches none of {', '.join(forbid)}"
        checks.append({"name": "home network absent", "state": state, "detail": detail})

    resolvers = intel.resolvers()
    defaults = [r for r in resolvers if r.get("default", True)]
    outside = [r for r in defaults if not S.is_tunnel_interface(r.get("interface"))]

    def listed(rows: list[dict]) -> str:
        return ", ".join(
            f"{r['nameserver']} on {r['interface'] or 'unknown interface'}" for r in rows
        )

    if not resolvers:
        checks.append(
            {"name": "local resolvers", "state": WARN, "detail": "could not list the resolvers"}
        )
    elif not defaults:
        checks.append(
            {
                "name": "local resolvers",
                "state": WARN,
                "detail": f"no default resolver among the {len(resolvers)} listed",
            }
        )
    elif outside:
        checks.append(
            {
                "name": "local resolvers",
                "state": WARN,
                "detail": f"the default resolver is not on a tunnel interface ({listed(outside)}): "
                "DNS queries may leave outside the VPN",
            }
        )
    else:
        checks.append({"name": "local resolvers", "state": PASS, "detail": listed(defaults)})

    local = datetime.now().astimezone()
    tz = f"{local.tzname()} (UTC{local.strftime('%z')[:3]}:{local.strftime('%z')[3:]})"
    checks.append(
        {
            "name": "clock and locale",
            "state": PASS,
            "detail": f"local time zone {tz}; exit country {egress.get('country') or '?'}; "
            f"sites see user agent {USER_AGENT}",
        }
    )
    states = {c["state"] for c in checks}
    verdict = FAIL if FAIL in states else (WARN if WARN in states else PASS)
    return {
        "ran_at": ran_at,
        "verdict": verdict,
        "egress": egress,
        "network": network,
        "networks": networks,
        "resolvers": resolvers,
        "checks": checks,
        "captures": [c for c in captures if c is not None],
        "expect": expect,
        "forbid": forbid,
    }


def render_result(result: dict) -> str:
    lines = [f"# Opsec check {result['ran_at']}: {result['verdict'].upper()}", ""]
    e = result["egress"]
    lines.append(
        f"Egress: {e.get('ip') or 'unknown'} ({e.get('country') or '?'}, Cloudflare colo "
        f"{e.get('colo') or '?'})"
    )
    networks = result.get("networks") or {e.get("ip"): result.get("network")}
    for ip, n in networks.items():
        if n:
            lines.append(
                f"Network of {ip}: {n.get('org') or '?'}; {n.get('network') or '?'} "
                f"{n.get('range') or ''}; AS {', '.join(n.get('asn') or []) or '?'}"
            )
    lines.append("")
    for c in result["checks"]:
        lines.append(f"- [{c['state'].upper()}] {c['name']}: {c['detail']}")
    lines.append("")
    lines.append(f"Captures: {', '.join(str(c) for c in result['captures']) or 'none'}")
    return "\n".join(lines)


CHECKLIST = """# Operator opsec checklist

Before a session of collection:

- VPN on, and `ttw-domain opsec check` passing with TTW_OPSEC_EXPECT set to the provider
  and TTW_OPSEC_FORBID set to the home ISP. Run it again after any network change.
- Kill switch on in the VPN client, so a dropped tunnel stops traffic rather than
  routing it through the home connection.
- A separate browser profile for research, never signed in to the publication's
  accounts or to personal accounts; the headless browser captures use their own profile.
- The toolkit's user agent names the project. Sites that refuse it are recorded as
  refusals; do not switch to a disguised agent.
- Clock, locale and time zone are visible to sites and in screenshots; know what they
  say about where you are.

While collecting:

- Rate limits are per host and shared across the tools; a flood from one exit draws
  attention and gets the exit blocked for everyone behind it.
- Never log in to a target site from the research profile; public pages only. Reddit and
  Bluesky research accounts are the documented exceptions, and never the publication's.
- Media (images, video, files) in captured pages is not downloaded. Fetch it by hand
  only when a story needs it, and from the same exit.
- Nothing hosted: the database, raw bytes and reports stay on this machine. Share
  reports, not the data directory.

Before publishing:

- Export an evidence bundle (`ttw-evidence export`) and verify it on another machine.
- Check what the reports reveal about method and timing before quoting them.
- Captures carry the exit address in no field, but the sites keep their own logs: assume
  a target can correlate the times in a published report with its access logs.
"""


def checklist() -> str:
    return CHECKLIST
