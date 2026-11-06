"""Brief Python API. The CLI, the runner step, the web app and the connector call this.

A brief is one page for a window of time, read from what the other tools already
stored: page edits, official alert hits, Bluesky and Telegram activity, edits and
removals, domain changes, tracer cases, and whether collection itself is healthy. It
fetches nothing and changes nothing in the other tools' tables. Writing one records the
window, so the next brief asked for "since last" starts exactly where this one ended.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ttw_brief import TOOL, render, sections
from ttw_brief.sections import Section, Window
from ttw_core import paths, report, store
from ttw_core.timeutil import format_interval, iso_z, parse_dt, parse_interval, utcnow

MIGRATIONS = Path(__file__).parent / "migrations"
DEFAULT_SINCE = "24h"
LAST = "last"
# "Since last" never reaches further back than this, however old the previous brief is.
MAX_LAST = 7 * 86400
MAX_WINDOW = 3660 * 86400


def _bounded(seconds: int) -> int:
    if seconds > MAX_WINDOW:
        raise ValueError("bad interval: a window of at most ten years")
    return seconds


@dataclass
class BriefData:
    start: datetime
    end: datetime
    since: str  # the window as a label: "24h", "since the last brief", ...
    sections: list[Section]

    @property
    def signals(self) -> list[tuple[str, str]]:
        return render.attention_lines(self.sections, "signals")

    @property
    def problems(self) -> list[tuple[str, str]]:
        return render.attention_lines(self.sections, "problems")

    @property
    def shown(self) -> list[Section]:
        return [s for s in self.sections if not render.is_quiet(s)]

    @property
    def quiet(self) -> list[Section]:
        return [s for s in self.sections if render.is_quiet(s)]

    def section(self, key: str) -> Section | None:
        return next((s for s in self.sections if s.key == key), None)

    def attention_text(self) -> str:
        return render.attention_text(self.sections)


@dataclass
class BriefResult:
    path: Path
    run_id: int
    data: BriefData


class Brief:
    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        data_dir: Path | None = None,
        now: datetime | None = None,
    ) -> None:
        self.data_dir = data_dir or paths.data_dir()
        self.conn = conn or store.connect(self.data_dir / "ttw.db")
        store.migrate(self.conn, [MIGRATIONS])
        self._now = now

    def now(self) -> datetime:
        return self._now or utcnow()

    # windows -------------------------------------------------------------------------------

    def last(self) -> sqlite3.Row | None:
        """The most recent brief written, or None."""
        return self.conn.execute(
            "SELECT * FROM brief_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()

    def last_chained(self) -> sqlite3.Row | None:
        """The most recent brief written for 'last': where the next one picks up. A brief
        written for a fixed interval is a one-off look and does not move this point."""
        return self.conn.execute(
            "SELECT * FROM brief_runs WHERE since = ? ORDER BY id DESC LIMIT 1", (LAST,)
        ).fetchone()

    def window(self, since: str | int = DEFAULT_SINCE) -> tuple[datetime, datetime, str]:
        """(start, end, label). since is an interval such as 24h or 7d, a number of
        seconds, or 'last' for everything after the previous written brief (24h when
        there is none, and never more than a week)."""
        end = self.now()
        if isinstance(since, int):
            return end - timedelta(seconds=_bounded(since)), end, format_interval(since)
        text = str(since or DEFAULT_SINCE).strip().lower()
        if text != LAST:
            seconds = _bounded(parse_interval(text))
            return end - timedelta(seconds=seconds), end, format_interval(seconds)
        row = self.last_chained()
        previous = parse_dt(row["window_end"]) if row is not None else None
        fallback = end - timedelta(seconds=parse_interval(DEFAULT_SINCE))
        if previous is None:
            return fallback, end, f"{DEFAULT_SINCE} (no earlier brief)"
        if previous == end:
            # written a moment ago: there is nothing new, not another full day to repeat
            return end, end, "since the last brief (written this second)"
        if previous > end:
            return fallback, end, f"{DEFAULT_SINCE} (the last brief is dated later than now)"
        if (end - previous).total_seconds() > MAX_LAST:
            return (
                end - timedelta(seconds=MAX_LAST),
                end,
                f"{format_interval(MAX_LAST)} (the last brief is older than that)",
            )
        return previous, end, "since the last brief"

    # reading -------------------------------------------------------------------------------

    def collect(self, since: str | int = DEFAULT_SINCE) -> BriefData:
        start, end, label = self.window(since)
        found = sections.collect(self.conn, Window(iso_z(start), iso_z(end)))
        return BriefData(start=start, end=end, since=label, sections=found)

    def markdown(self, since: str | int = DEFAULT_SINCE) -> tuple[str, dict, dict, BriefData]:
        """Render the brief body. Returns (body, params, counts, data)."""
        data = self.collect(since)
        params = {
            "window": data.since,
            "window start": iso_z(data.start),
            "window end": iso_z(data.end),
        }
        collection = data.section("collection")
        counts = {
            "signals": len(data.signals),
            "collection problems": len(data.problems),
            "areas in use": len(data.shown),
            "captures stored": collection.counts.get("captures", 0) if collection else 0,
        }
        return render.markdown(data.sections), params, counts, data

    def text(self, since: str | int = DEFAULT_SINCE) -> str:
        """The whole brief as Markdown, header included, without writing anything."""
        body, params, counts, data = self.markdown(since)
        return report.header(TOOL, self.title(data), params, counts, data.end) + "\n" + body

    @staticmethod
    def title(data: BriefData) -> str:
        return f"Brief: {iso_z(data.start)} to {iso_z(data.end)}"

    # writing -------------------------------------------------------------------------------

    def write(self, since: str | int = LAST) -> BriefResult:
        """Write the brief as a report and record its window."""
        asked = format_interval(since) if isinstance(since, int) else str(since).strip().lower()
        body, params, counts, data = self.markdown(since)
        # Two briefs in the same minute get different files; an earlier one is never replaced.
        slug, n = f"brief-{data.end:%H%M}", 1
        while report.report_path(TOOL, slug, data.end, self.data_dir).exists():
            n += 1
            slug = f"brief-{data.end:%H%M}-{n}"
        path = report.write_report(
            TOOL,
            slug,
            self.title(data),
            body,
            params=params,
            counts=counts,
            run_at=data.end,
            data_dir=self.data_dir,
        )
        try:
            stored = str(path.relative_to(self.data_dir))
        except ValueError:
            stored = str(path)
        cur = self.conn.execute(
            "INSERT INTO brief_runs(generated_at, window_start, window_end, signals, problems, "
            "counts_json, report_path, since) VALUES (?,?,?,?,?,?,?,?)",
            (
                iso_z(self.now()),
                iso_z(data.start),
                iso_z(data.end),
                len(data.signals),
                len(data.problems),
                json.dumps({s.key: s.counts for s in data.sections}, ensure_ascii=False),
                stored,
                asked,
            ),
        )
        self.conn.commit()
        return BriefResult(path=path, run_id=int(cur.lastrowid), data=data)

    def history(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM brief_runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
