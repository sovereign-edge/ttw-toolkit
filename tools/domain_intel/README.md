# domain-intel (`ttw-domain`)

Who registered, hosts and certifies the outlets in a case, read from free keyless
sources, stored as evidence, and watched over time: a second run records what changed,
and across the domains of a case the tool lists the infrastructure two or more of them
share. It also carries the operator's opsec check: what the network sees of this machine
before a session of collection.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-domain --help
```

No credentials. Two optional environment variables shape the opsec check:

```
TTW_OPSEC_EXPECT=Proton,M247   # at least one must match the exit network
TTW_OPSEC_FORBID=Comcast       # none may match (the home ISP)
```

They can live in the repo's `.env`: `ttw-domain`, the scheduled runner, the web app and
the connector all read it (keys already set in the environment win).

## Usage

```
ttw-domain add <domain|url> ... [--label L]     put domains under watch (reduced to the registrable domain)
ttw-domain add-trace <slug>                     every domain of a propagation case, labelled trace:<slug>
ttw-domain add-cite <slug>                      every domain of a citation case, labelled cite:<slug>
ttw-domain add-story <slug>                     every domain among a story's links, labelled story:<slug>
ttw-domain remove <domain>
ttw-domain list [--label L]
ttw-domain run [DOMAIN ...] [--label L] [--no-ct]   look everything up, record changes
ttw-domain show <domain>                        the profile from the latest lookups, as Markdown
ttw-domain changes [--since 7d] [--label L]
ttw-domain shared [DOMAIN ...] [--label L]      infrastructure two or more domains have in common
ttw-domain report [DOMAIN ...] [--label L]      Markdown report under data/reports/domain-intel/
ttw-domain opsec check [--expect A,B] [--forbid C]
ttw-domain opsec checklist
```

`add` takes bare names or URLs and keeps the registrable domain (`www.bbc.co.uk` and
`https://edition.cnn.com/2026/...` become `bbc.co.uk` and `cnn.com`). Every other
command accepts the same spellings and resolves them the same way, so `run
https://www.bbc.co.uk/news` runs `bbc.co.uk`. The reduction approximates the public
suffix list with three rules: a built-in list of two-level suffixes; `<co, com, net,
org, gov, edu, ac, mil, gob, govt>.<two-letter country code>` is always a suffix, so two
outlets under `co.ug` stay two domains; and each subdomain of a hosting platform
(`one.substack.com`, `name.blogspot.com`, `x.github.io`) is its own publisher. It is
still an approximation and the result is visible in `list`, so look.

A label groups domains into a case, and a domain can carry several: an outlet that
appears in two cases is in both, and `--label` on any command selects by membership.

### What a run reads

Per domain, in this order, each response captured in the shared `captures` table with
tool `domain-intel` (raw JSON or text under `data/raw/domain-intel/`, a readable
rendering of the parsed fields under `data/text/`, URL, final URL, status, headers,
UTC time):

1. **RDAP** through `https://rdap.org/domain/<domain>`, which redirects to the
   registry's own server (Verisign for .com, the ccTLD registry otherwise). Kept:
   registrar and its IANA id, registration, expiry and last-changed dates, status
   codes, nameservers, DNSSEC, and the registrant name when the registry publishes one
   (most redact it). A 404 means the registry has no record, or no RDAP service: `.cn`
   and some others do not serve one yet.
2. **DNS over HTTPS** at `https://cloudflare-dns.com/dns-query` (JSON format) for A,
   AAAA, NS, MX and TXT, and the CNAME of `www.<domain>`. Records are kept normalised
   (lowercase, no trailing dot, TXT strings joined) and the response code (NOERROR,
   NXDOMAIN, SERVFAIL) is recorded. Using a resolver over HTTPS means the answers are
   captures with headers and bodies, not whatever the operating system's resolver said;
   it also means Cloudflare sees which domains the toolkit asks about.
3. **The network of each address** (at most eight per domain) through
   `https://rdap.org/ip/<address>`, which lands at ARIN, RIPE, APNIC, LACNIC or AFRINIC.
   Kept: network name and handle, range, country, the registrant organisation, and the
   origin AS numbers where the registry includes them (ARIN does; the others mostly do
   not). An address is looked up once per run however many domains resolve to it.
4. **Certificate transparency** through `https://crt.sh/?q=<domain>&output=json`
   (unexpired certificates). Kept: the count, the names under the domain (subdomains
   and wildcards, a map of what the outlet runs), other names on the same certificates,
   the issuers, and the earliest and latest issue dates. crt.sh is slow and often
   answers 502; the error is recorded and the next run tries again. `--no-ct` skips it.

Every lookup is a `domain_runs` row (domain, source, target, time, status, the parsed
summary as JSON, the capture id). The raw answers are never modified.

### Changes between runs

When a lookup succeeds and an earlier successful lookup of the same kind exists, the
compared fields are diffed and each difference is a `domain_changes` row: registrar,
status, dates, nameservers, DNSSEC; DNS response code and records; certificate names and
issuers; network, handle, range, country, organisation and AS numbers of an address.
Over time that is the hosting history of an outlet, made from this toolkit's own
readings, with the evidence for both ends of every change. A domain whose address moves
from one hosting company to another, whose registrar changes, or whose nameservers switch
to a new provider shows up in `changes` and in the digest of a story.

Two things are kept out of that history because they are not changes. A resolver that
fails (SERVFAIL or REFUSED inside an HTTP 200) is recorded as a failed lookup, not as an
answer with no records, so it never reads as every address vanishing and returning. And
when a domain's addresses change but the networks hosting them are the same as before
(a CDN handing out other addresses from its pool), the change is stored with the field
`records (rotation within the same network)`: on record, shown in the profile, but not
counted as a change in the watchlist or signalled by the brief. A move to another
network is a change as before.

### Shared infrastructure

`shared` takes the latest successful lookups of two or more domains (a label, or a list)
and lists every value they have in common: an address, a network, an organisation, an AS
number, a nameserver, a registrar, a mail host, a www CNAME target. The report says it
and the tool repeats it: shared hosting and DNS providers are common, and a shared
Cloudflare address or a shared registrar proves nothing on its own. The list is a set
of prompts for a person with the rest of the case in front of them.

### Report

`report` writes `data/reports/domain-intel/<yyyy-mm-dd>_domains-<label>.md`: one
section per domain (a field table, the lookups that failed in the latest run, the change
log) and the shared infrastructure table. `show` prints the section for one domain.

### Opsec check

`opsec check` reads the egress address from two services (Cloudflare's
`cdn-cgi/trace`, which also gives the country and data centre, and ipify), looks the
address up in RDAP, lists the local resolvers (`scutil --dns` on macOS, `resolv.conf`
elsewhere) and prints pass, warn or fail lines:

- egress address: both services agree (warn when they differ: split tunnelling, a
  changing exit, or a proxy on one route; no warning for one IPv4 and one IPv6 address,
  which is a dual-stack exit; fail when neither answers). Every distinct address seen is
  looked up and graded below, so a leak on either route is caught;
- exit network expected: every address's network matches at least one
  `TTW_OPSEC_EXPECT` token (fail otherwise: is the VPN on?); a warning when no
  expectation is set, never a pass;
- home network absent: no address's network matches a `TTW_OPSEC_FORBID` token;
- local resolvers: a warning when the default resolver (the one ordinary lookups go to)
  is not on a tunnel interface, whatever its address, which is how DNS leaks outside a
  VPN. On macOS only the default resolvers are graded: the supplemental, per-domain and
  scoped entries `scutil --dns` also prints say nothing about where queries leave. On
  Linux the interface is not known from `resolv.conf`, so this line always warns;
- clock and locale: the local time zone, the exit country and the user agent sites see,
  for the operator to judge.

How a token matches depends on what it looks like. Two letters are a country code and
must equal the network's country or the exit country: `CH` never matches inside
"Charter". `AS9009` is compared with the network's origin AS numbers; when the registry
gives none, a forbidden AS token is a warning ("cannot be compared"), not a pass, so name
the network as well. Anything else is looked for in the network's name, organisation
and handle: as a whole word for an expected token, anywhere for a forbidden one, because
a missed match on the forbidden side is the unsafe direction.

The check fails closed. If the exit network cannot be looked up while an expectation is
set, both lines fail: an exit that cannot be verified is not a verified exit.

The command exits 2 on fail so it can gate a cron job. Each check is stored in
`domain_opsec_runs` with its captures, so the state of the exit at the time of a
collection run is on the record. `opsec checklist` prints the operator checklist
(VPN and kill switch, research profiles, rate limits, media, publishing), also in the
web app.

What the check cannot do: a true DNS leak test needs an authoritative server the
operator controls; the resolver listing is the practical substitute. It does not change
any setting, and it does not know whether the VPN client's kill switch is on.

## Worked example

```bash
uv run ttw-domain add-trace ai-ship
uv run ttw-domain run --label trace:ai-ship
uv run ttw-domain shared --label trace:ai-ship
uv run ttw-domain report --label trace:ai-ship
# a week later
uv run ttw-domain run --label trace:ai-ship
uv run ttw-domain changes --since 7d
```

## Python API

```python
from ttw_domain.core import DomainIntel

intel = DomainIntel()  # opens data/ttw.db, applies migrations
intel.add("https://www.bbc.co.uk/news/x", label="case")
intel.add_from_trace("ai-ship")  # AddSummary(added, already, skipped)
summary = intel.run(label="case")  # RunSummary(domains, lookups, changes, errors)
profile = intel.profile("bbc.co.uk")  # dict: rdap, dns, ips, ct, errors, changes, run_times
intel.changes(since_seconds=7 * 86400)
intel.shared(label="case")  # [{"kind", "value", "domains"}]
body, params, counts = intel.report_markdown(label="case")
path = intel.write_report(label="case")
result = intel.opsec_check(expect=["Proton"], forbid=["Comcast"])  # dict with checks, verdict
```

`DomainIntel(conn=None, fetcher=None, data_dir=None, now=None, resolvers=None, env=None)`
accepts the same injections as the archiver; `resolvers` is a callable returning the
local resolver list and `env` a mapping, both for tests. `ttw_domain.sources` holds the
URL builders and parsers on their own.

## Tests

```bash
uv run pytest tools/domain_intel
```

All tests run offline against responses in the shapes the real services use (a Verisign
style RDAP domain object, ARIN and RIPE style network objects, Cloudflare's DNS JSON,
crt.sh's list, the trace text), for invented domains under the reserved `.example` TLD,
through an in-memory HTTP transport. They cover name normalisation, every parser, a run
with its captures, errors that do not stop a run (404 RDAP, 502 crt.sh, NXDOMAIN, a 403,
a network failure), changes on a second run, shared infrastructure, the report, importing
domains from cases, the opsec verdicts and the command line. No test touches the network.

## Out of scope

- Passive DNS history, reverse IP (what else is hosted on an address) and historical
  WHOIS. Those come from commercial services with keys and terms; the tool builds its
  own history from repeated runs instead.
- Port scans, banner grabs, or any request to the outlet's own servers. The tool asks
  registries, a resolver and a certificate log about a domain; it never touches the
  domain.
- Deciding whether shared infrastructure means shared control. That is the operator's
  call with the rest of the case.
