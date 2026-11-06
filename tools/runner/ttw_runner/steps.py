"""The steps a run can execute, in the order they run.

Each step is a thin call into a tool's own Python API, the same call its CLI makes, and
returns a one-line result. Network steps are held back by the opsec gate; local steps
(indexing, manifests, digests) always run. A step raises Skip when it has nothing it
can do (no research credentials, a tool that is not installed).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ttw_core.fetch import Fetcher
from ttw_core.timeutil import parse_interval


class Skip(Exception):
    """A step that could not usefully run; recorded as skipped, not failed."""


@dataclass
class StepContext:
    conn: sqlite3.Connection
    data_dir: Path
    args: dict
    env: Mapping[str, str]
    fetcher: Fetcher | None = None
    clock: datetime | None = None  # tests only; in production each tool reads the time

    def since(self, default: str = "24h") -> int:
        return parse_interval(str(self.args.get("since") or default))

    def tool_kwargs(self) -> dict:
        kw: dict = {"conn": self.conn, "data_dir": self.data_dir}
        if self.fetcher is not None:
            kw["fetcher"] = self.fetcher
        if self.clock is not None:
            kw["now"] = self.clock
        return kw


@dataclass(frozen=True)
class Step:
    name: str
    tool: str
    description: str
    every: int
    network: bool
    fn: Callable[[StepContext], str]
    enabled: bool = True
    args: dict = field(default_factory=dict)


HOUR, DAY = 3600, 86400


def _errors(errors: list) -> str:
    return f", {len(errors)} errors: {'; '.join(str(e) for e in errors[:3])}" if errors else ""


# network steps --------------------------------------------------------------------------


def archiver_due(ctx: StepContext) -> str:
    from ttw_archiver.core import Archiver

    outcomes = Archiver(**ctx.tool_kwargs()).run()
    if not outcomes:
        return "nothing due"
    changed = sum(1 for o in outcomes if o.changed)
    refused = sum(1 for o in outcomes if o.kind == "refusal")
    failed = sum(1 for o in outcomes if o.kind == "error")
    return f"{len(outcomes)} URLs captured, {changed} changed, {refused} refused, {failed} errors"


def watch_run(ctx: StepContext) -> str:
    from ttw_watch.core import OfficialWatch

    s = OfficialWatch(**ctx.tool_kwargs()).run()
    return (
        f"{len(s.sources_run)} sources polled, {len(s.new_items)} new items, "
        f"{len(s.alerts)} alert hits, {len(s.failures)} failures"
    )


def bsky_pull(ctx: StepContext) -> str:
    from ttw_bsky.core import BskyMonitor

    s = BskyMonitor(**ctx.tool_kwargs()).pull(None, since_seconds=ctx.since())
    return (
        f"{s.new_posts} new posts, {s.updated_posts} updated, {s.matches} matches, "
        f"{s.requests} requests" + _errors(s.errors)
    )


def bsky_snapshot(ctx: StepContext) -> str:
    from ttw_bsky.core import BskyMonitor

    mon = BskyMonitor(**ctx.tool_kwargs())
    n = mon.snapshot(days=int(ctx.args.get("days") or 7))
    return f"{n} engagement rows" + _errors(mon.last_errors)


def telegram_pull(ctx: StepContext) -> str:
    from ttw_telegram.core import TelegramCollector

    s = TelegramCollector(**ctx.tool_kwargs()).pull(None, since_seconds=ctx.since())
    return (
        f"{s.new_posts} new posts, {s.edited_posts} edited, {s.missing_posts} no longer "
        f"shown, {s.matches} matches, {s.requests} requests" + _errors(s.errors)
    )


def reddit_run(ctx: StepContext) -> str:
    from ttw_reddit import client as reddit_client
    from ttw_reddit.core import RedditCollector

    ok, why = reddit_client.credentials_status(dict(ctx.env))
    if not ok:
        raise Skip("no Reddit research credentials in the environment")
    kw = {"conn": ctx.conn, "data_dir": ctx.data_dir}
    if ctx.clock is not None:
        kw["now"] = ctx.clock
    col = RedditCollector(**kw)
    done = col.run()
    out = f"{len(done)} tracked threads snapshotted"
    if col.cap_hit is not None:
        out += f"; stopped at the request cap ({col.cap_hit})"
    return out


def domain_run(ctx: StepContext) -> str:
    from ttw_domain.core import DomainIntel

    kw = ctx.tool_kwargs()
    kw["env"] = ctx.env
    intel = DomainIntel(**kw)
    if not intel.domains():
        return "no domains under watch"
    s = intel.run(ct=str(ctx.args.get("ct", "1")).lower() not in ("0", "false", "no"))
    return f"{s.domains} domains, {s.lookups} lookups, {s.changes} changes" + _errors(s.errors)


# local steps ----------------------------------------------------------------------------


def _local_kwargs(ctx: StepContext) -> dict:
    kw: dict = {"conn": ctx.conn, "data_dir": ctx.data_dir}
    if ctx.clock is not None:
        kw["now"] = ctx.clock
    return kw


def search_index(ctx: StepContext) -> str:
    from ttw_story.search import Search

    s = Search(**_local_kwargs(ctx)).index()
    return f"{s.added} added, {s.updated} updated, {s.skipped} unchanged" + (
        f", {s.removed} removed" if s.removed else ""
    )


def evidence_warc_sync(ctx: StepContext) -> str:
    from ttw_evidence.core import Evidence

    r = Evidence(**_local_kwargs(ctx)).warc_sync()
    return (
        f"{r.written} WARC records written, {r.skipped_missing} raw files missing, "
        f"{r.failed} failed"
    )


def evidence_manifest(ctx: StepContext) -> str:
    from ttw_evidence.core import Evidence

    ev = Evidence(**_local_kwargs(ctx))
    # Yesterday first: whatever was captured after yesterday's manifest was written is
    # in no manifest until that day's file is written again (it supersedes, and is left
    # alone when nothing was added).
    yesterday = (ev.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    parts = []
    for date in (yesterday, None):
        if date is not None and ev.current_manifest(date) is None:
            present, missing = ev.files_for_day(date)
            if not present and not missing:
                continue  # nothing was captured that day: no empty manifest for it
        r = ev.manifest(date)
        if date is not None and not r.changed:
            continue
        state = "written" if r.changed else "unchanged"
        parts.append(
            f"manifest {r.date}: {r.lines} files, {state}"
            + (f", {len(r.missing)} missing" if r.missing else "")
        )
    return "; ".join(reversed(parts))


def bsky_digest(ctx: StepContext) -> str:
    from ttw_bsky.core import BskyMonitor

    mon = BskyMonitor(**_local_kwargs(ctx))
    if not mon.sets():
        raise Skip("the Bluesky watchlist is empty")
    return f"wrote {mon.write_digest(None, since_seconds=ctx.since()).name}"


def telegram_digest(ctx: StepContext) -> str:
    from ttw_telegram.core import TelegramCollector

    col = TelegramCollector(**_local_kwargs(ctx))
    if not col.sets():
        raise Skip("the Telegram watchlist is empty")
    return f"wrote {col.write_digest(None, since_seconds=ctx.since()).name}"


def watch_digest(ctx: StepContext) -> str:
    from ttw_watch.core import OfficialWatch

    watch = OfficialWatch(**_local_kwargs(ctx))
    return f"wrote {watch.write_digest(since_seconds=ctx.since()).name}"


def domain_report(ctx: StepContext) -> str:
    from ttw_domain.core import DomainIntel

    kw = _local_kwargs(ctx)
    kw["env"] = ctx.env
    intel = DomainIntel(**kw)
    if not intel.domains():
        raise Skip("no domains under watch")
    return f"wrote {intel.write_report().name}"


def daily_brief(ctx: StepContext) -> str:
    from ttw_brief.core import LAST, Brief

    r = Brief(**_local_kwargs(ctx)).write(str(ctx.args.get("since") or LAST))
    return f"wrote {r.path.name}: {r.data.attention_text().splitlines()[0]}"


REGISTRY: tuple[Step, ...] = (
    Step(
        "archiver-due",
        "archiver",
        "Capture every tracked URL whose own interval has elapsed and diff it.",
        HOUR,
        True,
        archiver_due,
    ),
    Step(
        "watch-run",
        "official-watch",
        "Poll the official sources that are due; capture new items and match alert rules.",
        6 * HOUR,
        True,
        watch_run,
    ),
    Step(
        "bsky-pull",
        "bsky-monitor",
        "Pull posts for every Bluesky term and watched account.",
        HOUR,
        True,
        bsky_pull,
        args={"since": "24h"},
    ),
    Step(
        "bsky-snapshot",
        "bsky-monitor",
        "Re-read engagement counts for Bluesky posts of the last days.",
        6 * HOUR,
        True,
        bsky_snapshot,
        args={"days": 7},
    ),
    Step(
        "telegram-pull",
        "telegram-collector",
        "Read every watched Telegram channel's preview: posts, views, edits, removals.",
        HOUR,
        True,
        telegram_pull,
        args={"since": "24h"},
    ),
    Step(
        "reddit-run",
        "reddit-collector",
        "Snapshot the tracked Reddit threads that are due (needs research credentials).",
        6 * HOUR,
        True,
        reddit_run,
    ),
    Step(
        "domain-run",
        "domain-intel",
        "Look up RDAP, DNS, networks and certificates for every domain under watch.",
        DAY,
        True,
        domain_run,
        args={"ct": "1"},
    ),
    Step(
        "search-index",
        "story",
        "Index new and changed documents for full-text search.",
        HOUR,
        False,
        search_index,
    ),
    Step(
        "evidence-warc-sync",
        "evidence",
        "Backfill WARC records for captures that lack one.",
        DAY,
        False,
        evidence_warc_sync,
    ),
    Step(
        "evidence-manifest",
        "evidence",
        "Write today's sha256 manifest of raw, text and WARC files.",
        DAY,
        False,
        evidence_manifest,
    ),
    Step(
        "bsky-digest",
        "bsky-monitor",
        "Write the Bluesky digest for all sets.",
        DAY,
        False,
        bsky_digest,
        args={"since": "24h"},
    ),
    Step(
        "telegram-digest",
        "telegram-collector",
        "Write the Telegram digest for all sets.",
        DAY,
        False,
        telegram_digest,
        args={"since": "24h"},
    ),
    Step(
        "watch-digest",
        "official-watch",
        "Write the official sources digest.",
        DAY,
        False,
        watch_digest,
        args={"since": "24h"},
    ),
    Step(
        "domain-report",
        "domain-intel",
        "Write the domain intel report for every domain under watch.",
        DAY,
        False,
        domain_report,
    ),
    Step(
        "daily-brief",
        "brief",
        "Write the cross-tool brief: what changed since the last one and what needs attention.",
        DAY,
        False,
        daily_brief,
        args={"since": "last"},
    ),
)
