"""Plain functions behind the MCP tools. Each opens its own database connection and
returns Markdown or plain text, never JSON, so the reader in Claude gets an answer.

Every function is a thin wrapper over a tool's Python API; nothing here changes what
the CLIs and the web app do or how evidence is stored.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from ttw_core import USER_AGENT, paths, store
from ttw_core.browser import BrowserUnavailable
from ttw_core.browser import availability as browser_availability
from ttw_core.offline import offline
from ttw_core.timeutil import format_interval, parse_interval

# helpers ----------------------------------------------------------------------------


def _conn() -> sqlite3.Connection:
    conn = store.connect(paths.data_dir() / "ttw.db")
    store.migrate(conn)
    return conn


def _since(text: str | None, default: int) -> int:
    text = (text or "").strip()
    return parse_interval(text) if text else default


def _table(headers: list[str], rows: list[list[object]]) -> str:
    from ttw_core.report import table

    return table(headers, rows)


def _report_link(path: Path) -> str:
    return f"Written to {path}"


def _md_with_header(body: str, params: dict, counts: dict, title: str) -> str:
    lines = [f"# {title}", ""]
    if params:
        lines += ["Parameters: " + ", ".join(f"{k} = {v}" for k, v in params.items()), ""]
    if counts:
        lines += ["Counts: " + ", ".join(f"{k} = {v}" for k, v in counts.items()), ""]
    return "\n".join(lines) + body


# status and reports ----------------------------------------------------------------


def toolkit_status() -> str:
    conn = _conn()

    def count(sql: str) -> int:
        try:
            return int(conn.execute(sql).fetchone()[0])
        except sqlite3.OperationalError:
            return 0

    rows = [
        ["captures (all tools)", count("SELECT COUNT(*) FROM captures")],
        ["tracked URLs (archiver)", count("SELECT COUNT(*) FROM tracked_urls")],
        [
            "URLs with text changes",
            count("SELECT COUNT(DISTINCT tracked_id) FROM text_diffs WHERE changed = 1"),
        ],
        ["Bluesky posts", count("SELECT COUNT(*) FROM bsky_posts")],
        ["Telegram posts", count("SELECT COUNT(*) FROM telegram_posts")],
        ["domains under watch", count("SELECT COUNT(*) FROM domain_domains")],
        ["official items", count("SELECT COUNT(*) FROM watch_items")],
        ["official alert hits", count("SELECT COUNT(*) FROM watch_alerts")],
        ["Reddit posts", count("SELECT COUNT(*) FROM reddit_posts")],
        ["propagation cases", count("SELECT COUNT(*) FROM trace_cases")],
    ]
    conn.close()
    creds = {
        "REDDIT_CLIENT_ID": "reddit-collector",
        "REDDIT_CLIENT_SECRET": "reddit-collector",
        "REDDIT_USER_AGENT": "reddit-collector",
        "BSKY_RESEARCH_HANDLE": "bsky-monitor (optional)",
        "NEWSAPI_KEY": "propagation-tracer (optional)",
        "MEDIACLOUD_KEY": "propagation-tracer (optional)",
        "TTW_OPSEC_EXPECT": "domain-intel opsec check (optional)",
        "TTW_OPSEC_FORBID": "domain-intel opsec check (optional)",
        "TTW_OFFLINE": "all tools: set to 1 to stop every request to any site",
    }
    cred_rows = [[k, v, "set" if os.environ.get(k) else "missing"] for k, v in creds.items()]
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"# ttw-toolkit status ({now})\n\n"
        f"Data directory: {paths.data_dir()}\nUser agent: {USER_AGENT}\n"
        f"Headless browser captures: {browser_availability()}\n"
        + (
            "Network: OFFLINE (TTW_OFFLINE is set): every tool that would contact a site "
            "stops with an explanation.\n\n"
            if offline()
            else "Network: online (TTW_OFFLINE=1 would stop every request to any site).\n\n"
        )
        + _table(["item", "count"], rows)
        + "\n\nCredentials (read from the environment, never stored):\n\n"
        + _table(["variable", "used by", "state"], cred_rows)
    )


def _brief():
    from ttw_brief.core import Brief

    return Brief(conn=_conn(), data_dir=paths.data_dir())


def brief(since: str = "24h", write: bool = False) -> str:
    b = _brief()
    window = (since or "24h").strip().lower()
    try:
        if not write:
            return b.text(window)
        result = b.write(window)
    except ValueError as exc:
        return f"{exc}, or 'last' for everything since the last written brief."
    return result.path.read_text(encoding="utf-8") + "\n" + _report_link(result.path)


def brief_history(limit: int = 10) -> str:
    rows = _brief().history(limit)
    if not rows:
        return "No brief written yet."
    return _table(
        ["written (UTC)", "window start", "window end", "signals", "problems", "report"],
        [
            [r["generated_at"], r["window_start"], r["window_end"], r["signals"], r["problems"],
             Path(r["report_path"]).name if r["report_path"] else ""]
            for r in rows
        ],
    )


def reports_list(tool: str | None = None) -> str:
    base = paths.data_dir() / "reports"
    rows = []
    for path in sorted(base.glob("*/*")):
        if not path.is_file() or (tool and path.parent.name != tool):
            continue
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append([path.parent.name, path.name, mtime])
    if not rows:
        return "No reports yet."
    return _table(["tool", "report", "written (UTC)"], rows)


def report_read(tool: str, name: str) -> str:
    base = (paths.data_dir() / "reports").resolve()
    path = (base / tool / name).resolve()
    if not str(path).startswith(str(base)) or not path.is_file():
        return f"No such report: {tool}/{name}. Use reports_list to see what exists."
    return path.read_text(encoding="utf-8", errors="replace")


# archiver ---------------------------------------------------------------------------


def _archiver():
    from ttw_archiver.core import Archiver

    return Archiver(conn=_conn(), data_dir=paths.data_dir())


def _outcome_line(o) -> str:
    status = o.status if o.status is not None else "-"
    line = f"[{o.kind}] capture {o.capture_id} status={status} sha256={o.sha256[:12]}"
    if o.changed is not None:
        line += " changed=" + ("YES" if o.changed else "no")
    if o.note:
        line += f" ({o.note})"
    if o.instruction:
        line += "\n" + o.instruction
    return line


def archive_add(
    url: str, label: str | None = None, every: str | None = None, browser: bool = False
) -> str:
    if every:
        parse_interval(every)
    arch = _archiver()
    tracked, outcome, earliest = arch.add(url, label=label, every=every, browser=browser)
    lines = [
        f"Tracked #{tracked['id']} {url}"
        + (f" (re-capture every {every})" if every else "")
        + (" (rendered in a headless browser on every capture)" if tracked["browser"] else "")
    ]
    lines.append(_outcome_line(outcome))
    lines.append(
        f"Earliest Wayback snapshot: {earliest.archived_at} {earliest.archive_url}"
        if earliest
        else "Earliest Wayback snapshot: none found"
    )
    return "\n".join(lines)


def archive_capture(ref: str, browser: bool | None = None) -> str:
    return _outcome_line(_archiver().capture(ref, browser=browser))


def archive_browser() -> str:
    a = browser_availability()
    lines = [f"Headless browser captures: {a}"]
    lines.append(
        "A browser capture stores the DOM as rendered plus a full-page screenshot, under the "
        "same robots.txt and rate-limit rules as a plain fetch, and identifies itself with the "
        "toolkit user agent token. It loads the page's scripts and third-party resources; "
        "TTW_BROWSER_BLOCK_THIRD_PARTY=1 confines requests to the page's own domain. "
        "It is never used on its own after a refusal."
    )
    return "\n".join(lines)


def archive_list(changed_only: bool = False) -> str:
    rows = _archiver().list_tracked(changed_only=changed_only)
    if not rows:
        return "Nothing tracked" + (" with changes." if changed_only else ".")
    return _table(
        ["id", "url", "label", "every", "captures", "changes", "last capture (UTC)", "last kind"],
        [
            [
                r["id"],
                r["url"],
                r["label"] or "",
                format_interval(r["interval_seconds"]) if r["interval_seconds"] else "manual",
                r["n_captures"],
                r["n_changed"],
                r["last_capture_at"] or "",
                r["last_kind"] or "",
            ]
            for r in rows
        ],
    )


def archive_diff(ref: str, from_id: int | None = None, to_id: int | None = None) -> str:
    try:
        d = _archiver().diff(ref, from_id, to_id)
    except LookupError as exc:
        return str(exc)
    flag = "CHANGED" if d["changed"] else "no material change"
    head = (
        f"Captures {d['from_capture']} to {d['to_capture']}: {flag} "
        f"(+{d['added_chars']} / -{d['removed_chars']} characters)\n\n"
    )
    return head + "```diff\n" + (d["unified_diff"] or "(identical text)") + "\n```"


def archive_wayback(ref: str) -> str:
    snap, result = _archiver().wayback_save(ref)
    if snap:
        return f"Saved: {snap.archived_at} {snap.archive_url}"
    status = result.status if result.status is not None else "no response"
    return (
        f"Save Page Now did not return an archive URL (status {status}). "
        f"{result.error or result.reason or ''} The attempt is logged; try again later."
    ).strip()


def archive_import(file_path: str, url: str, captured_at: str | None = None) -> str:
    path = Path(file_path).expanduser()
    if not path.is_file():
        return f"File not found: {path}"
    return _outcome_line(_archiver().import_file(path, url, captured_at=captured_at))


def archive_run_due() -> str:
    outcomes = _archiver().run()
    if not outcomes:
        return "Nothing due."
    return "\n".join(_outcome_line(o) + f" {o.url}" for o in outcomes)


def archive_report(ref: str) -> str:
    arch = _archiver()
    try:
        tracked = arch.require(ref)
    except LookupError as exc:
        return str(exc)
    body, params, counts = arch.report_markdown(tracked)
    path = arch.write_report(tracked)
    title = f"Archive timeline: {tracked['label'] or tracked['url']}"
    return _md_with_header(body, params, counts, title) + "\n\n" + _report_link(path)


# bluesky ----------------------------------------------------------------------------


def _bsky():
    from ttw_bsky.core import BskyMonitor

    return BskyMonitor(conn=_conn(), data_dir=paths.data_dir())


def bsky_watchlist() -> str:
    wl = _bsky().watchlist()
    if not wl:
        return "Watchlist is empty."
    out = []
    for name, parts in wl.items():
        out.append(f"## {name}")
        for t in parts["terms"]:
            out.append(f"- term #{t['id']}: {t['query']}")
        for a in parts["accounts"]:
            out.append(f"- account #{a['id']}: @{a['handle']} ({a['did']})")
        out.append("")
    return "\n".join(out).rstrip()


def bsky_add_term(query: str, set_name: str) -> str:
    row = _bsky().add_term(query, set_name)
    return f"Term #{row['id']} in set {set_name}: {row['query']}"


def bsky_add_account(handle: str, set_name: str) -> str:
    row = _bsky().add_account(handle.lstrip("@"), set_name)
    return f"Account #{row['id']} in set {set_name}: @{row['handle']} ({row['did']})"


def bsky_pull(set_name: str | None = None, since: str = "24h") -> str:
    s = _bsky().pull(set_name=set_name or None, since_seconds=_since(since, 86400))
    lines = [
        f"Pulled: {s.new_posts} new posts, {s.updated_posts} updated, {s.matches} term matches, "
        f"{s.accounts_pulled} account feeds, {s.requests} requests."
    ]
    lines += [f"error: {e}" for e in s.errors]
    return "\n".join(lines)


def bsky_snapshot(days: int = 7) -> str:
    n = _bsky().snapshot(days=days)
    return f"{n} engagement rows written for posts from the last {days} days."


def bsky_thread(uri_or_url: str) -> str:
    s = _bsky().thread(uri_or_url)
    return f"Thread {s.root_uri}: {s.posts_stored} posts stored."


def bsky_posts(set_name: str | None = None, since: str = "24h", limit: int = 50) -> str:
    rows = _bsky().posts(set_name=set_name or None, since_seconds=_since(since, 86400), limit=limit)
    if not rows:
        return "No stored posts in that window."
    return _table(
        ["created (UTC)", "author", "text", "likes", "reposts", "replies", "quotes"],
        [
            [
                r["created_at"],
                "@" + r["author_handle"],
                (r["text"] or "")[:200],
                r["likes"] or 0,
                r["reposts"] or 0,
                r["replies"] or 0,
                r["quotes"] or 0,
            ]
            for r in rows
        ],
    )


def bsky_digest(set_name: str | None = None, since: str = "24h") -> str:
    mon = _bsky()
    body, params, counts = mon.digest_markdown(
        set_name=set_name or None, since_seconds=_since(since, 86400)
    )
    path = mon.write_digest(set_name=set_name or None, since_seconds=_since(since, 86400))
    return _md_with_header(body, params, counts, "Bluesky digest") + "\n\n" + _report_link(path)


# telegram-collector --------------------------------------------------------------------


def _telegram():
    from ttw_telegram.core import TelegramCollector

    return TelegramCollector()


def telegram_watchlist() -> str:
    wl = _telegram().watchlist()
    if not wl:
        return "Watchlist is empty."
    out = []
    for name, parts in wl.items():
        out.append(f"## {name}")
        for c in parts["channels"]:
            line = f"- channel #{c['id']}: @{c['username']}"
            if c["title"]:
                line += f" ({c['title']})"
            if c["last_error"]:
                line += f" error: {c['last_error']}"
            out.append(line)
        for t in parts["terms"]:
            out.append(f"- term #{t['id']}: {t['query']}")
        out.append("")
    return "\n".join(out).rstrip()


def telegram_add_channel(channel: str, set_name: str) -> str:
    row = _telegram().add_channel(channel, set_name)
    out = f"Channel #{row['id']} in set {set_name}: @{row['username']}"
    if row["title"]:
        out += f" ({row['title']})"
    if row["last_error"]:
        out += f". Error: {row['last_error']}"
    return out


def telegram_add_term(query: str, set_name: str) -> str:
    row = _telegram().add_term(query, set_name)
    return f"Term #{row['id']} in set {set_name}: {row['query']}"


def telegram_pull(set_name: str | None = None, since: str = "24h") -> str:
    s = _telegram().pull(set_name=set_name or None, since_seconds=_since(since, 86400))
    lines = [
        f"Pulled: {s.new_posts} new posts, {s.seen_again} seen again, {s.edited_posts} edited, "
        f"{s.missing_posts} no longer shown, {s.matches} term matches, "
        f"{s.channels_pulled} channels, {s.requests} requests."
    ]
    lines += [f"error: {e}" for e in s.errors]
    return "\n".join(lines)


def telegram_search(channel: str, query: str, pages: int = 1) -> str:
    s = _telegram().search(channel, query, pages=pages)
    lines = [
        f"Search @{s.channel} for {s.query!r}: {s.posts_seen} posts returned, {s.new_posts} new, "
        f"{s.requests} requests."
    ]
    lines += [f"error: {e}" for e in s.errors]
    return "\n".join(lines)


def telegram_post(ref: str) -> str:
    try:
        p = _telegram().post(ref)
    except (LookupError, ValueError) as exc:
        return f"Not captured: {exc}"
    state = "new" if p.new else ("edited since last seen" if p.edited else "seen before")
    return f"Post {p.ref}: {state} (capture {p.capture_id}). https://t.me/{p.ref}"


def telegram_posts(
    set_name: str | None = None, since: str = "24h", channel: str | None = None, limit: int = 50
) -> str:
    rows = _telegram().posts(
        set_name=set_name or None,
        since_seconds=_since(since, 86400),
        channel=channel or None,
        limit=limit,
    )
    if not rows:
        return "No stored posts in that window."
    return _table(
        ["posted (UTC)", "channel", "text", "views", "forwarded from", "flags", "terms", "link"],
        [
            [
                r["posted_at"],
                "@" + r["channel"],
                (r["text"] or "")[:200],
                r["views_raw"] or r["views"] or "?",
                r["forwarded_from"] or "",
                ", ".join(
                    f
                    for f in (
                        f"edited {r['edits']}x" if r["edits"] else "",
                        f"not shown since {r['missing_since']}" if r["missing_since"] else "",
                    )
                    if f
                ),
                (r["terms"] or "").replace("\n", "; "),
                f"https://t.me/{r['ref']}",
            ]
            for r in rows
        ],
    )


def telegram_digest(set_name: str | None = None, since: str = "24h") -> str:
    col = _telegram()
    body, params, counts = col.digest_markdown(
        set_name=set_name or None, since_seconds=_since(since, 86400)
    )
    path = col.write_digest(set_name=set_name or None, since_seconds=_since(since, 86400))
    return _md_with_header(body, params, counts, "Telegram digest") + "\n\n" + _report_link(path)


# domain-intel ---------------------------------------------------------------------------


def _domain():
    from ttw_domain.core import DomainIntel

    return DomainIntel()


def _domain_list(text: str | None) -> list[str] | None:
    items = [x.strip() for x in (text or "").replace("\n", ",").split(",") if x.strip()]
    return items or None


def domain_add(domains: str, label: str | None = None) -> str:
    intel = _domain()
    s = intel.add_many(_domain_list(domains) or [], label or None)
    lines = [f"Added {len(s.added)}: {', '.join(s.added) or '(none)'}."]
    if s.already:
        lines.append(f"Already under watch: {', '.join(s.already)}.")
    if s.skipped:
        lines.append(f"Not domains: {', '.join(s.skipped)}.")
    return "\n".join(lines)


def domain_add_case(kind: str, slug: str) -> str:
    intel = _domain()
    fn = {"trace": intel.add_from_trace, "cite": intel.add_from_cite, "story": intel.add_from_story}
    if kind not in fn:
        return "kind must be trace, cite or story."
    try:
        s = fn[kind](slug)
    except LookupError as exc:
        return str(exc)
    return (
        f"{kind}:{slug}: added {len(s.added)} ({', '.join(s.added) or 'none'}), "
        f"already under watch {len(s.already)}, skipped {len(s.skipped)}."
    )


def domain_list(label: str | None = None) -> str:
    import json

    rows = _domain().domains(label or None)
    if not rows:
        return "No domains under watch."
    out = []
    for r in rows:
        rdap = json.loads(r["rdap_json"]) if r["rdap_json"] else {}
        a = json.loads(r["a_json"]) if r["a_json"] else {}
        out.append(
            [
                r["domain"],
                r["label"] or "",
                r["last_run_at"] or "never",
                rdap.get("registrar") or "",
                ", ".join(a.get("records") or []),
                r["changes"],
                r["last_errors"],
            ]
        )
    return _table(
        ["domain", "label", "last run (UTC)", "registrar", "A", "changes", "errors in last run"],
        out,
    )


def domain_run(domains: str | None = None, label: str | None = None, ct: bool = True) -> str:
    try:
        s = _domain().run(_domain_list(domains), label=label or None, ct=ct)
    except ValueError as exc:
        return str(exc)
    lines = [
        f"Looked up {s.domains} domains: {s.lookups} lookups, {s.changes} changes since the "
        f"previous run, {len(s.errors)} errors."
    ]
    lines += [f"error: {e}" for e in s.errors]
    return "\n".join(lines)


def domain_show(domain: str) -> str:
    from ttw_domain.core import profile_markdown

    try:
        return "\n".join(profile_markdown(_domain().profile(domain)))
    except (LookupError, ValueError) as exc:
        return str(exc)


def domain_changes(since: str | None = None, label: str | None = None) -> str:
    rows = _domain().changes(
        since_seconds=_since(since, 0) or None if since else None, label=label or None
    )
    if not rows:
        return "No changes recorded."
    return _table(
        ["noticed (UTC)", "domain", "lookup", "field", "old", "new"],
        [
            [c["noticed_at"], c["domain"], f"{c['source']} {c['target']}", c["field"], c["old_value"], c["new_value"]]
            for c in rows
        ],
    )


def domain_shared(label: str | None = None, domains: str | None = None) -> str:
    rows = _domain().shared(label=label or None, domains=_domain_list(domains))
    if not rows:
        return "Nothing in common (or fewer than two domains with lookups)."
    return (
        "Values two or more domains have in common. Shared hosting and DNS providers are "
        "common and prove nothing on their own; prompts to look, not findings.\n\n"
        + _table(["kind", "value", "domains"], [[x["kind"], x["value"], ", ".join(x["domains"])] for x in rows])
    )


def domain_report(label: str | None = None, domains: str | None = None) -> str:
    intel = _domain()
    body, params, counts = intel.report_markdown(label or None, _domain_list(domains))
    path = intel.write_report(label or None, _domain_list(domains))
    return _md_with_header(body, params, counts, "Domain intel") + "\n\n" + _report_link(path)


def opsec_check(expect: str | None = None, forbid: str | None = None) -> str:
    from ttw_domain.opsec import render_result

    result = _domain().opsec_check(expect=_domain_list(expect), forbid=_domain_list(forbid))
    return render_result(result)


def opsec_checklist() -> str:
    from ttw_domain.opsec import checklist

    return checklist()


# runner ----------------------------------------------------------------------------------


def _runner():
    from ttw_runner.core import Runner

    return Runner()


def runner_steps() -> str:
    r = _runner()
    rows = [
        [
            s["name"],
            "on" if s["enabled"] else "off",
            "network" if s["network"] else "local",
            s["every"],
            " ".join(f"{k}={v}" for k, v in s["args"].items()),
            "due" if s["due"] else "",
            s["last_started_at"] or "never",
            f"{s['last_status']}: {s['last_result']}" if s["last_status"] else "",
        ]
        for s in r.steps()
    ]
    head = f"Opsec gate: {r.gate()}"
    if r.offline():
        head += "\nTTW_OFFLINE is set: runs skip the network steps (they stay due) and the check."
    return head + "\n\n" + _table(
        ["step", "state", "kind", "every", "args", "due", "last started (UTC)", "last outcome"], rows
    )


def runner_run(steps: str | None = None, all_enabled: bool = False) -> str:
    from ttw_runner.core import RunnerBusy, render_run

    names = [x.strip() for x in (steps or "").replace("\n", ",").split(",") if x.strip()]
    try:
        result = _runner().run(names or None, force=all_enabled, trigger="manual")
    except RunnerBusy as exc:
        return f"Busy: {exc}."
    except LookupError as exc:
        return str(exc)
    return render_run(result)


def runner_set(
    step: str, every: str | None = None, enabled: bool | None = None, since: str | None = None
) -> str:
    try:
        s = _runner().set(
            step,
            every_seconds=parse_interval(every) if every else None,
            enabled=enabled,
            args={"since": since} if since else None,
        )
    except (LookupError, ValueError) as exc:
        return str(exc)
    args = " ".join(f"{k}={v}" for k, v in s["args"].items())
    return f"{s['name']}: {'on' if s['enabled'] else 'off'}, every {s['every']}" + (
        f", {args}" if args else ""
    )


def runner_gate(policy: str | None = None) -> str:
    r = _runner()
    if policy:
        try:
            r.set_gate(policy)
        except ValueError as exc:
            return str(exc)
    return (
        f"Opsec gate: {r.gate()}. fail holds the network steps back when the opsec check "
        "fails; warn holds them back on a warning too; off runs no check."
    )


def runner_history(limit: int = 10) -> str:
    r = _runner()
    rows = r.runs(limit)
    if not rows:
        return "No runs yet."
    out = []
    for row in rows:
        out.append(
            f"run {row['id']} ({row['trigger']}) {row['started_at']} to "
            f"{row['finished_at'] or 'unfinished'}: {row['ok']} ok, {row['failed']} failed, "
            f"{row['skipped']} skipped" + (f"; opsec {row['opsec']}" if row["opsec"] else "")
        )
        out += [
            f"  [{s['status']}] {s['step']}: {s['result'] or s['error'] or ''}"
            for s in r.step_runs(row["id"])
        ]
    return "\n".join(out)


def runner_launchd(every: str = "30m") -> str:
    from ttw_runner import launchd

    try:
        seconds = parse_interval(every)
        root = paths.repo_root() or Path.cwd()
        text = launchd.plist(seconds, root, paths.data_dir())
    except ValueError as exc:
        return str(exc)
    return "```xml\n" + text.rstrip() + "\n```\n\n" + launchd.instructions(
        None, seconds, root, data_dir=paths.data_dir()
    )


# official watch ---------------------------------------------------------------------


def _watch():
    from ttw_watch.core import OfficialWatch

    return OfficialWatch(conn=_conn(), data_dir=paths.data_dir())


def watch_sources() -> str:
    rows = []
    for s in _watch().sources():
        state = "disabled" if not s.enabled else ("verified" if s.verified else "unverified")
        rows.append(
            [
                s.name,
                s.url,
                s.type,
                s.lang,
                s.pair_key or "",
                f"{s.interval_seconds // 60}m",
                state,
                s.last_run_at or "",
                s.last_error or "",
            ]
        )
    return _table(
        ["name", "url", "type", "lang", "pair", "every", "state", "last run", "last error"], rows
    )


def watch_run(force: bool = False, source: str | None = None) -> str:
    s = _watch().run(source_names=[source] if source else None, force=force)
    lines = [
        f"{len(s.new_items)} new items, {len(s.alerts)} alert hits, {len(s.failures)} failures, "
        f"{s.archived} archived."
    ]
    lines += [f"NEW [{i['source']}] {i['title']} {i['url']}" for i in s.new_items]
    lines += [f"ALERT {a['sentence']}" for a in s.alerts]
    lines += [f"FAILED {src}: {reason}" for src, reason in s.failures]
    if s.skipped_not_due:
        lines.append("Not due (use force to poll anyway): " + ", ".join(s.skipped_not_due))
    return "\n".join(lines)


def watch_alert_rules() -> str:
    rows = _watch().alerts()
    if not rows:
        return "No alert rules."
    return _table(["id", "pattern", "lang"], [[r["id"], r["pattern"], r["lang"]] for r in rows])


def watch_add_alert(pattern: str, lang: str = "any") -> str:
    r = _watch().add_alert(pattern, lang)
    return f"Alert rule #{r['id']}: {r['pattern']} ({r['lang']})"


def watch_alert_hits(since: str = "24h", limit: int = 100) -> str:
    rows = _watch().alert_hits(since_seconds=_since(since, 86400), limit=limit)
    if not rows:
        return "No alert hits in that window."
    return _table(
        ["first seen (UTC)", "rule", "item", "sentence"],
        [
            [
                r["first_seen_at"] if "first_seen_at" in r.keys() else r["created_at"],
                r["pattern"],
                r["title"],
                r["sentence"],
            ]
            for r in rows
        ],
    )


def watch_items(since: str = "24h", source: str | None = None, limit: int = 100) -> str:
    rows = _watch().items(source=source, since_seconds=_since(since, 86400), limit=limit)
    if not rows:
        return "No new items in that window."
    return _table(
        ["first seen (UTC)", "source", "lang", "title", "url"],
        [[r["first_seen_at"], r["source"], r["lang"], r["title"] or "", r["url"]] for r in rows],
    )


def watch_pair_check(pair_key: str = "mfa") -> str:
    res = _watch().pair_check(pair_key)
    matched = getattr(res, "matched", None)
    pending = getattr(res, "pending", None)
    head = f"Pair {pair_key}: {len(res.gaps)} gaps"
    if matched is not None:
        head += f", {len(matched) if hasattr(matched, '__len__') else matched} matched"
    if pending:
        head += f", {len(pending)} pending"
    if not res.gaps:
        return head + ". No edition gaps."
    return (
        head
        + "\n\n"
        + _table(
            ["first seen (UTC)", "edition", "title", "missing in", "reason"],
            [
                [
                    g.item["first_seen_at"],
                    g.item["lang"],
                    g.item["title"],
                    g.missing_in_lang,
                    g.reason,
                ]
                for g in res.gaps
            ],
        )
    )


def watch_digest(since: str = "24h") -> str:
    w = _watch()
    body, params, counts = w.digest_markdown(since_seconds=_since(since, 86400))
    path = w.write_digest(since_seconds=_since(since, 86400))
    return (
        _md_with_header(body, params, counts, "Official sources digest")
        + "\n\n"
        + _report_link(path)
    )


# reddit -----------------------------------------------------------------------------


def _reddit(fixtures: bool = False):
    from ttw_reddit.core import RedditCollector

    client = None
    if fixtures:
        import ttw_reddit
        from ttw_reddit.client import FixtureClient

        client = FixtureClient(
            Path(ttw_reddit.__file__).resolve().parent.parent / "tests" / "fixtures" / "reddit"
        )
    now = client.now if client is not None else None  # fixture mode runs on its own clock
    return RedditCollector(conn=_conn(), client=client, data_dir=paths.data_dir(), now=now)


def reddit_status() -> str:
    present, note = _reddit().credentials_status()
    return ("Credentials present. " if present else "No credentials. ") + note


def reddit_search(
    query: str,
    subreddits: str | None = None,
    since: str = "7d",
    limit: int = 100,
    fixtures: bool = False,
) -> str:
    subs = [
        s.strip().removeprefix("r/") for s in (subreddits or "").split(",") if s.strip()
    ] or None
    rows = _reddit(fixtures).search(
        query, subs, since_seconds=_since(since, 7 * 86400), limit=limit
    )
    if not rows:
        return "No posts found."
    return _table(
        ["id", "subreddit", "title", "score", "comments", "created (UTC)"],
        [
            [
                r["id"],
                "r/" + r["subreddit"],
                r["title"],
                r["score"] if "score" in r.keys() else "",
                r["num_comments"] if "num_comments" in r.keys() else "",
                r["created_utc"],
            ]
            for r in rows
        ],
    )


def reddit_thread(url_or_id: str, fixtures: bool = False) -> str:
    r = _reddit(fixtures).thread(url_or_id)
    return f"Stored {r['id']} r/{r['subreddit']}: {r['title']}"


def reddit_track(url_or_id: str, every: str = "12h", fixtures: bool = False) -> str:
    r = _reddit(fixtures).track(url_or_id, every=every)
    return f"Tracking {r['post_id'] if 'post_id' in r.keys() else r['id']} every {every}."


def reddit_run(fixtures: bool = False) -> str:
    ids = _reddit(fixtures).run()
    return f"{len(ids)} tracked threads snapshotted" + (": " + ", ".join(ids) if ids else ".")


def reddit_report(post_id: str, anonymise: bool = True) -> str:
    coll = _reddit()
    body, params, counts = coll.report_markdown(coll.resolve(post_id), anonymise=anonymise)
    path = coll.write_report(coll.resolve(post_id), anonymise=anonymise)
    return (
        _md_with_header(body, params, counts, "Reddit thread report") + "\n\n" + _report_link(path)
    )


def reddit_digest(since: str = "24h", anonymise: bool = True) -> str:
    coll = _reddit()
    body, params, counts = coll.digest_markdown(
        since_seconds=_since(since, 86400), anonymise=anonymise
    )
    path = coll.write_digest(since_seconds=_since(since, 86400), anonymise=anonymise)
    return _md_with_header(body, params, counts, "Reddit digest") + "\n\n" + _report_link(path)


# propagation tracer -----------------------------------------------------------------


def _tracer():
    from ttw_trace.core import Tracer

    return Tracer(conn=_conn(), data_dir=paths.data_dir())


def trace_cases() -> str:
    rows = _tracer().cases()
    if not rows:
        return "No cases."
    return _table(
        ["slug", "origin", "claims", "pickups", "created (UTC)"],
        [
            [
                r["slug"],
                r["origin_url"],
                r["n_claims"] if "n_claims" in r.keys() else "",
                r["n_pickups"] if "n_pickups" in r.keys() else "",
                r["created_at"],
            ]
            for r in rows
        ],
    )


def trace_new(origin_url: str, slug: str, import_file: str | None = None) -> str:
    from ttw_trace.core import OriginRefused

    t = _tracer()
    try:
        case = t.new_case(origin_url, slug, import_file=Path(import_file) if import_file else None)
    except OriginRefused as exc:
        return f"Origin refused automated fetch. {exc.instruction}"
    n = len(t.claims(slug))
    return f"Case #{case['id']} {slug}: origin capture {case['origin_capture_id']}, {n} claims extracted."


def trace_search(slug: str, terms: str, langs: str = "en", days: int = 7) -> str:
    term_list = [x.strip() for x in terms.splitlines() if x.strip()]
    lang_list = [x.strip() for x in langs.split(",") if x.strip()] or ["en"]
    s = _tracer().search(slug, term_list, langs=lang_list, days=days)
    lines = [f"{s.hits} hits, {s.new_pickups} new pickups, per provider: {s.per_provider}"]
    lines += [f"error: {e}" for e in s.errors]
    return "\n".join(lines)


def trace_add_pickup(
    slug: str,
    url: str,
    first_seen_utc: str | None = None,
    lang: str | None = None,
    country: str | None = None,
) -> str:
    r = _tracer().add_pickup(slug, url, first_seen_utc=first_seen_utc, lang=lang, country=country)
    return f"Pickup #{r['id']} added: {r['url']}"


def trace_capture(slug: str, browser: bool = False) -> str:
    try:
        s = _tracer().capture(slug, browser=browser)
    except BrowserUnavailable as exc:
        return f"Nothing captured: {exc}."
    lines = [f"{s.captured} captured, {s.refused} refused, {s.errors} errors, {s.skipped} skipped."]
    lines += s.instructions
    return "\n".join(lines)


def trace_ledger(slug: str, min_shared_entities: int = 2) -> str:
    s = _tracer().build_ledger(slug, min_shared_entities=min_shared_entities)
    lines = [
        "This ledger is a candidate list for human verification, not a finding.",
        f"{s.pickups_compared} pickups compared: {s.additions} additions, {s.omissions} omissions, "
        f"{s.attribution_changes} attribution changes, {s.quotes_not_in_origin} quotes not in origin, "
        f"{s.manual_comparison_required} need manual comparison.",
    ]
    if s.recurring_additions:
        lines.append(
            "Recurring additions (entity, pickups): "
            + ", ".join(f"{t} x{n}" for t, n in s.recurring_additions[:20])
        )
    return "\n".join(lines)


def trace_timeline(slug: str) -> str:
    t = _tracer()
    md, csv = t.write_timeline(slug)
    return t.timeline_markdown(slug) + f"\n\nWritten to {md} and {csv}"


def trace_report(slug: str) -> str:
    t = _tracer()
    body, params, counts = t.report_markdown(slug)
    path = t.write_report(slug)
    return (
        _md_with_header(body, params, counts, f"Propagation report: {slug}")
        + "\n\n"
        + _report_link(path)
    )


# search and stories -----------------------------------------------------------------


def _search():
    from ttw_story.search import Search

    return Search(conn=_conn(), data_dir=paths.data_dir())


def _stories():
    from ttw_story.stories import Stories

    return Stories(conn=_conn(), data_dir=paths.data_dir())


def _lines(text: str | None) -> list[str]:
    return [x.strip() for x in (text or "").splitlines() if x.strip()]


def search(
    query: str,
    kind: str | None = None,
    tool: str | None = None,
    since: str | None = None,
    limit: int = 30,
) -> str:
    from ttw_story.cli import hits_table
    from ttw_story.search import QueryError

    try:
        since_s = _since(since, None)
    except ValueError as exc:
        return str(exc)
    try:
        hits = _search().query(
            query, kind=kind or None, tool=tool or None, since_seconds=since_s, limit=limit
        )
    except QueryError as exc:
        return str(exc)
    if not hits:
        return "No hits. If the data is new, run search_index first."
    return hits_table(hits)


def search_index() -> str:
    from ttw_story.cli import index_table

    s = _search()
    summary = s.index()
    total = sum(s.counts().values())
    return index_table(summary) + f"\n\n{total} documents in the index."


def story_new(slug: str, title: str, notes: str | None = None) -> str:
    try:
        row = _stories().new(slug, title, notes)
    except ValueError as exc:
        return str(exc)
    return f"Story #{row['id']} {row['slug']}: {row['title']}"


def story_link(slug: str, kind: str, ref: str, note: str | None = None) -> str:
    try:
        link, created = _stories().link(slug, kind, ref, note=note)
    except (LookupError, ValueError) as exc:
        return str(exc)
    return ("Linked " if created else "Already linked ") + f"{kind} {ref}: {link['title']}"


def story_auto_link(slug: str, urls: str | None = None, terms: str | None = None) -> str:
    url_list, term_list = _lines(urls), _lines(terms)
    if not url_list and not term_list:
        return "Give at least one URL or term, one per line."
    st = _stories()
    if not st.search.counts():
        st.search.index()
    try:
        s = st.auto_link(slug, urls=url_list, terms=term_list)
    except LookupError as exc:
        return str(exc)
    lines = ["note: " + n for n in s.notes]
    lines += [
        f"linked {x['kind']} {x['ref']}: {x['title']}  [{'; '.join(x['matched'])}]"
        for x in s.linked
    ]
    lines.append(
        f"{len(s.linked)} linked, {s.already} already linked, {s.skipped} skipped as redundant "
        f"({len(s.queries)} queries). Auto links are marked auto; unlink false positives with ttw-story unlink."
    )
    return "\n".join(lines)


def story_show(slug: str) -> str:
    st = _stories()
    story = st.get(slug)
    if story is None:
        return f"No story {slug!r}. Use story_list to see what exists."
    lines = [f"# {story['title']}", "", f"slug {story['slug']}, created {story['created_at']}"]
    if story["notes"]:
        lines += ["", story["notes"]]
    links = st.links(slug)
    if not links:
        lines += ["", "Nothing linked yet."]
        return "\n".join(lines)
    lines += [
        "",
        _table(
            ["kind", "ref", "title", "source", "note", "reference"],
            [
                [
                    x["kind"],
                    x["ref"],
                    x["title"],
                    x["source"],
                    x["note"] or "",
                    x["link"] or x["url"],
                ]
                for x in links
            ],
        ),
    ]
    return "\n".join(lines)


def story_list() -> str:
    rows = _stories().list()
    if not rows:
        return "No stories."
    return _table(
        ["slug", "title", "links", "created (UTC)"],
        [[r["slug"], r["title"], r["n_links"], r["created_at"]] for r in rows],
    )


def story_timeline(slug: str) -> str:
    st = _stories()
    try:
        md, csv_path = st.write_timeline(slug)
    except LookupError as exc:
        return str(exc)
    return st.timeline_markdown(slug) + f"\n\nWritten to {md} and {csv_path}"


def story_report(slug: str) -> str:
    st = _stories()
    try:
        body, params, counts = st.report_markdown(slug)
        path = st.write_report(slug)
    except LookupError as exc:
        return str(exc)
    return (
        _md_with_header(body, params, counts, f"Story report: {params['title']}")
        + "\n\n"
        + _report_link(path)
    )


# citation tracer -------------------------------------------------------------------


def _cite():
    from ttw_cite.core import CitationTracer

    return CitationTracer(conn=_conn(), data_dir=paths.data_dir())


def cite_cases() -> str:
    rows = _cite().cases()
    if not rows:
        return "No citation cases."
    return _table(
        ["slug", "title", "origins", "candidates", "confirmed", "max generation", "created (UTC)"],
        [
            [
                r["slug"],
                r["title"],
                r["n_origins"],
                r["n_candidates"],
                r["n_confirmed"],
                r["max_generation"] or 0,
                r["created_at"],
            ]
            for r in rows
        ],
    )


def _origin_lines(t, slug: str) -> list[str]:
    return [
        f"origin #{o['id']} {o['outlet']}: capture {o['capture_id'] or 'none'}, headline {o['headline']!r}, published {o['published_at'] or 'unknown'}"
        for o in t.origins(slug)
    ]


def cite_new(slug: str, title: str, origins: str, import_file: str | None = None) -> str:
    from ttw_cite.core import OriginRefused

    t = _cite()
    try:
        case = t.new_case(
            slug, title, _lines(origins), import_file=Path(import_file) if import_file else None
        )
    except OriginRefused as exc:
        return f"Origin refused automated fetch: {exc.url}. {exc.instruction}"
    except ValueError as exc:
        return str(exc)
    return "\n".join([f"Case #{case['id']} {slug}: {case['title']}", *_origin_lines(t, slug)])


def cite_add_origin(slug: str, url: str, outlet_aliases: str | None = None) -> str:
    from ttw_cite.core import OriginRefused

    t = _cite()
    aliases = [a.strip() for a in (outlet_aliases or "").split(",") if a.strip()]
    try:
        o = t.add_origin(slug, url, outlet_aliases=aliases)
    except OriginRefused as exc:
        return f"Origin refused automated fetch: {exc.url}. {exc.instruction}"
    except (LookupError, ValueError) as exc:
        return str(exc)
    return f"Origin #{o['id']} {o['outlet']}: capture {o['capture_id']}, headline {o['headline']!r}"


def cite_add(slug: str, url: str, note: str | None = None) -> str:
    try:
        k = _cite().add_candidate(slug, url, note=note)
    except (LookupError, ValueError) as exc:
        return str(exc)
    return f"Candidate #{k['id']} {k['outlet']} ({k['source_provider']}) registered: {k['url']}"


def cite_discover(
    slug: str,
    days: int = 14,
    langs: str = "en",
    providers: str = "gdelt,local,brave,google_cse",
    outlinks_depth: int = 1,
) -> str:
    lang_list = [x.strip() for x in langs.split(",") if x.strip()] or ["en"]
    provider_list = [x.strip() for x in providers.split(",") if x.strip()]
    try:
        s = _cite().discover(
            slug, days=days, langs=lang_list, providers=provider_list, outlinks_depth=outlinks_depth
        )
    except LookupError as exc:
        return str(exc)
    lines = [f"{s.candidates_found} candidates found, {s.new} new, {s.searches} searches recorded"]
    lines += [f"{name}: {n}" for name, n in s.per_provider.items()]
    lines += [f"error: {e}" for e in s.errors]
    return "\n".join(lines)


def cite_capture(slug: str, limit: int | None = None, browser: bool = False) -> str:
    try:
        s = _cite().capture(slug, limit=limit, browser=browser)
    except LookupError as exc:
        return str(exc)
    except BrowserUnavailable as exc:
        return f"Nothing captured: {exc}."
    lines = [f"{s.captured} captured, {s.refused} refused, {s.errors} errors, {s.skipped} skipped."]
    lines += s.instructions
    return "\n".join(lines)


def cite_analyse(slug: str, min_relevance: int = 3) -> str:
    from ttw_cite.core import DISCLAIMER

    try:
        s = _cite().analyse(slug, min_relevance=min_relevance)
    except LookupError as exc:
        return str(exc)
    lines = [
        DISCLAIMER,
        f"{s.analysed} analysed: {s.linked} link, {s.headline} headline, {s.attributed} attribution, "
        f"{s.retold} retell; {s.excluded} excluded, {s.orphans} orphans, {s.duplicate_groups} duplicate groups, "
        f"max generation {s.max_generation}.",
    ]
    if s.story_slug:
        lines.append(
            f"Story {s.story_slug}: {s.story_links} new auto links (origins and confirmed citers as tracked URLs)."
        )
    return "\n".join(lines)


def cite_show(slug: str) -> str:
    t = _cite()
    case = t.case(slug)
    if case is None:
        return f"No citation case {slug!r}. Use cite_cases to see what exists."
    lines = [f"# {case['title']}", "", f"slug {case['slug']}, created {case['created_at']}", ""]
    lines += _origin_lines(t, slug)
    cands = t.candidates(slug)
    if not cands:
        lines += ["", "No candidates yet. Run cite_discover."]
        return "\n".join(lines)
    lines += [
        "",
        _table(
            [
                "id",
                "outlet",
                "status",
                "gen",
                "kinds",
                "relevance",
                "wire",
                "provider",
                "first seen (UTC)",
                "url",
            ],
            [
                [
                    k["id"],
                    k["outlet"],
                    k["status"] + (" (orphan)" if k["orphan"] else ""),
                    "" if k["generation"] is None else k["generation"],
                    k["kinds"] or "",
                    "" if k["relevance_shared"] is None else k["relevance_shared"],
                    "yes" if k["is_wire"] else "",
                    k["source_provider"],
                    k["first_seen_utc"] or "",
                    k["url"],
                ]
                for k in cands
            ],
        ),
    ]
    excluded = [k for k in cands if k["status"] == "excluded"]
    if excluded:
        lines += ["", "Excluded:"] + [f"- {k['outlet']}: {k['exclude_reason']}" for k in excluded]
    return "\n".join(lines)


def cite_graph(slug: str) -> str:
    t = _cite()
    try:
        md, csv_path = t.write_graph(slug)
    except LookupError as exc:
        return str(exc)
    return t.graph_markdown(slug) + f"\n\nWritten to {md} and {csv_path}"


def cite_report(slug: str) -> str:
    t = _cite()
    try:
        body, params, counts = t.report_markdown(slug)
        path = t.write_report(slug)
    except LookupError as exc:
        return str(exc)
    return (
        _md_with_header(body, params, counts, f"Citation trace: {params['title']}")
        + "\n\n"
        + _report_link(path)
    )
