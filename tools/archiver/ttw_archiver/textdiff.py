"""Sentence-level text comparison between two captures of the same page."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

CHANGE_THRESHOLD = 20

# Split after Latin sentence-ending punctuation followed by whitespace, after CJK
# full-width punctuation regardless of spacing, and on line breaks. The punctuation
# stays with its sentence.
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|(?<=[。！？；])\s*")
_WS = re.compile(r"\s+")


def normalise_ws(text: str) -> str:
    return _WS.sub(" ", text).strip()


def split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for sent in _SENTENCE_END.split(line):
            sent = normalise_ws(sent)
            if sent:
                out.append(sent)
    return out


def _count_changed_chars(diff_lines: list[str]) -> tuple[int, int]:
    """Character-level added and removed counts over each contiguous block of -/+ lines."""
    added_total = removed_total = 0
    block_removed: list[str] = []
    block_added: list[str] = []

    def flush() -> None:
        nonlocal added_total, removed_total
        if not block_removed and not block_added:
            return
        old = normalise_ws(" ".join(block_removed))
        new = normalise_ws(" ".join(block_added))
        sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag in ("delete", "replace"):
                removed_total += i2 - i1
            if tag in ("insert", "replace"):
                added_total += j2 - j1
        block_removed.clear()
        block_added.clear()

    for ln in diff_lines[2:]:  # skip the ---/+++ header
        if ln.startswith("-"):
            block_removed.append(ln[1:])
        elif ln.startswith("+"):
            block_added.append(ln[1:])
        else:
            flush()
    flush()
    return added_total, removed_total


@dataclass
class DiffResult:
    changed: bool
    added_chars: int
    removed_chars: int
    unified_diff: str
    added_lines: list[str]
    removed_lines: list[str]


def compare(
    old_text: str,
    new_text: str,
    *,
    from_label: str = "previous",
    to_label: str = "latest",
    threshold: int = CHANGE_THRESHOLD,
) -> DiffResult:
    """Unified diff of sentence-split text.

    changed is True only when the added or removed content exceeds `threshold`
    characters after whitespace normalisation. Characters are counted at character
    level within each changed block, so "four" becoming "five" counts as four
    characters, not as a whole replaced sentence. The full diff is always returned
    so that small edits (a changed number, a dropped word) remain visible.
    """
    old_lines = split_sentences(old_text)
    new_lines = split_sentences(new_text)
    diff_lines = list(
        difflib.unified_diff(
            old_lines, new_lines, fromfile=from_label, tofile=to_label, lineterm="", n=1
        )
    )
    added = [ln[1:] for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++")]
    removed = [ln[1:] for ln in diff_lines if ln.startswith("-") and not ln.startswith("---")]
    added_chars, removed_chars = _count_changed_chars(diff_lines)
    return DiffResult(
        changed=added_chars > threshold or removed_chars > threshold,
        added_chars=added_chars,
        removed_chars=removed_chars,
        unified_diff="\n".join(diff_lines),
        added_lines=added,
        removed_lines=removed,
    )
