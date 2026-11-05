"""Operator opsec: what the network sees of this machine, and a checklist.

The check reads the egress address from two services (Cloudflare's trace endpoint and
ipify), looks the address up in RDAP, lists the local resolvers, and compares what it
found with the operator's expectations from the environment:

  TTW_OPSEC_EXPECT  comma-separated substrings; at least one must appear in the exit
                    network's name, organisation, handle or country (M247, Proton, CH)
  TTW_OPSEC_FORBID  comma-separated substrings that must not appear (the home ISP)

Every response is a capture. Nothing here changes any setting.
"""

from __future__ import annotations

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


def _network_blob(network: dict | None) -> str:
    if not network:
        return ""
    parts = [
        network.get("network"),
        network.get("org"),
        network.get("handle"),
        network.get("country"),
        " ".join(network.get("asn") or []),
    ]
    return " ".join(str(p) for p in parts if p).lower()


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
        else:
            checks.append(
                {
                    "name": "egress address",
                    "state": WARN,
                    "detail": f"Cloudflare sees {trace_ip}, ipify sees {ipify_ip}: split "
                    "tunnelling, a changing exit, or a proxy on one route",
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

    network = None
    if egress["ip"]:
        lk = intel.get(S.rdap_ip_url(egress["ip"]), f"ip {egress['ip']}", S.parse_rdap_ip)
        captures.append(lk.capture_id)
        network = lk.summary
        if network is None:
            checks.append(
                {"name": "exit network", "state": WARN, "detail": f"RDAP lookup failed: {lk.error}"}
            )
    blob = _network_blob(network)
    if network is not None:
        label = f"{network.get('org') or network.get('network')} ({network.get('country') or '?'})"
        if expect:
            hit = [e for e in expect if e.lower() in blob]
            checks.append(
                {
                    "name": "exit network expected",
                    "state": PASS if hit else FAIL,
                    "detail": f"{label} matches {', '.join(hit)}"
                    if hit
                    else f"{label} matches none of {', '.join(expect)}: is the VPN on?",
                }
            )
        else:
            checks.append(
                {
                    "name": "exit network expected",
                    "state": WARN,
                    "detail": f"{label}; no expectation set (TTW_OPSEC_EXPECT)",
                }
            )
        if forbid:
            hit = [f for f in forbid if f.lower() in blob]
            checks.append(
                {
                    "name": "home network absent",
                    "state": FAIL if hit else PASS,
                    "detail": f"{label} matches forbidden {', '.join(hit)}"
                    if hit
                    else f"{label} matches none of {', '.join(forbid)}",
                }
            )

    resolvers = intel.resolvers()
    tunnel = [r for r in resolvers if S.is_tunnel_interface(r.get("interface"))]
    lan = [
        r
        for r in resolvers
        if not S.is_tunnel_interface(r.get("interface")) and S.is_private_address(r["nameserver"])
    ]
    if not resolvers:
        checks.append(
            {"name": "local resolvers", "state": WARN, "detail": "could not list the resolvers"}
        )
    elif lan and not tunnel:
        checks.append(
            {
                "name": "local resolvers",
                "state": WARN,
                "detail": "resolvers are LAN addresses on a non-tunnel interface ("
                + ", ".join(f"{r['nameserver']} on {r['interface'] or '?'}" for r in lan)
                + "): DNS queries may leave outside the VPN",
            }
        )
    elif lan and tunnel:
        checks.append(
            {
                "name": "local resolvers",
                "state": WARN,
                "detail": "a tunnel resolver is present but so is a LAN resolver ("
                + ", ".join(f"{r['nameserver']} on {r['interface'] or '?'}" for r in lan)
                + "); which one answers depends on the scoped resolver order",
            }
        )
    else:
        checks.append(
            {
                "name": "local resolvers",
                "state": PASS,
                "detail": ", ".join(
                    f"{r['nameserver']} on {r['interface'] or '?'}" for r in resolvers
                ),
            }
        )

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
    n = result.get("network") or {}
    if n:
        lines.append(
            f"Network: {n.get('org') or '?'}; {n.get('network') or '?'} {n.get('range') or ''}; "
            f"AS {', '.join(n.get('asn') or []) or '?'}"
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
