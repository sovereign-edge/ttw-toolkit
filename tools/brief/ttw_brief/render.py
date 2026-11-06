"""Markdown and plain-text rendering of a collected brief. No I/O."""

from __future__ import annotations

from collections.abc import Sequence

from ttw_brief.sections import Block, Cell, Link, Section, plural
from ttw_core import report


def cell_markdown(cell: Cell) -> str:
    """One table cell. Text that came from a page, a post or a server is escaped: what a
    watched party wrote must show as written, not turn into an image the reader's
    browser fetches or a link that says one thing and points to another."""
    if isinstance(cell, Link):
        text = report.plain(cell.text)
        url = (cell.url or "").replace(" ", "%20").replace(")", "%29").replace("<", "%3C")
        return f"[{text}]({url})" if url.startswith(("http://", "https://")) else text
    if isinstance(cell, str):
        return report.plain(cell)
    return "" if cell is None else str(cell)


def block_markdown(block: Block) -> str:
    lines = [f"### {block.title}", ""]
    if not block.rows:
        lines.append(f"- {block.empty}")
    else:
        lines.append(
            report.table(block.headers, [[cell_markdown(c) for c in row] for row in block.rows])
        )
        if block.more:
            lines.append("")
            lines.append(f"{plural(block.more, 'more row')} left out; the tool's page has all.")
    lines.append("")
    return "\n".join(lines)


def counts_text(counts: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing counted"


def is_quiet(section: Section) -> bool:
    """Not configured and nothing to say: listed as not in use, left out of the detail."""
    return (
        not section.in_use
        and not section.signals
        and not section.problems
        and not any(section.counts.values())
    )


def attention_lines(sections: Sequence[Section], kind: str) -> list[tuple[str, str]]:
    return [(s.title, line) for s in sections for line in getattr(s, kind)]


def markdown(sections: Sequence[Section]) -> str:
    signals = attention_lines(sections, "signals")
    problems = attention_lines(sections, "problems")
    shown = [s for s in sections if not is_quiet(s)]
    quiet = [s for s in sections if is_quiet(s)]
    lines = ["## Needs attention", ""]
    lines += ["### Signals", ""]
    lines += [f"- **{title}**: {text}" for title, text in signals] or [
        "- (none: no tracked page changed, no alert rule hit, no post was edited or removed, "
        "no domain moved)"
    ]
    lines += ["", "### Collection problems", ""]
    lines += [f"- **{title}**: {text}" for title, text in problems] or ["- (none)"]
    lines += ["", "## At a glance", ""]
    lines.append(
        report.table(["area", "in the window"], [[s.title, counts_text(s.counts)] for s in shown])
    )
    lines.append("")
    if quiet:
        lines.append(
            "Not in use (nothing on a watchlist, nothing stored): "
            + ", ".join(s.title for s in quiet)
            + "."
        )
        lines.append("")
    for s in shown:
        lines += [f"## {s.title}", ""]
        for block in s.blocks:
            lines.append(block_markdown(block))
    return "\n".join(lines).rstrip() + "\n"


def attention_text(sections: Sequence[Section]) -> str:
    """The top of the brief as plain text for the terminal, the run log and the connector."""
    signals = attention_lines(sections, "signals")
    problems = attention_lines(sections, "problems")
    lines = [
        f"{plural(len(signals), 'signal')}, "
        f"{plural(len(problems), 'collection problem')}"
    ]
    for title, text in signals:
        lines.append(f"  signal: {title}: {text}")
    for title, text in problems:
        lines.append(f"  problem: {title}: {text}")
    return "\n".join(lines)
