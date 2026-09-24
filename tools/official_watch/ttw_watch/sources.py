"""sources.yaml: the shipped default plus an operator copy under data/official-watch/.

The shipped file is never edited at runtime. 'sources add' and 'sources disable' write to
the data copy, creating it from the shipped default on first write. Verification and
run state live in the database (watch_sources), not in either yaml file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ttw_core.timeutil import format_interval, parse_interval

SHIPPED = Path(__file__).parent / "sources.yaml"
TYPES = ("rss", "html-index", "sitemap")
LANGS = ("zh", "en", "any")


@dataclass
class SourceSpec:
    """A source as configured in yaml (no run state)."""

    name: str
    url: str
    type: str
    lang: str
    pair_key: str | None = None
    selector: str | None = None
    interval_seconds: int = 1800
    enabled: bool = True
    verified: bool = False  # the yaml hint only; the DB is authoritative
    notes: str | None = None

    def to_yaml(self) -> dict:
        out: dict = {
            "name": self.name,
            "url": self.url,
            "type": self.type,
            "lang": self.lang,
        }
        if self.pair_key:
            out["pair_key"] = self.pair_key
        if self.selector:
            out["selector"] = self.selector
        out["every"] = format_interval(self.interval_seconds)
        out["enabled"] = bool(self.enabled)
        out["verified"] = bool(self.verified)
        if self.notes:
            out["notes"] = self.notes
        return out


@dataclass
class SourceFile:
    path: Path
    specs: list[SourceSpec] = field(default_factory=list)


def data_copy_path(data_dir: Path) -> Path:
    return data_dir / "official-watch" / "sources.yaml"


def _spec_from_yaml(entry: dict) -> SourceSpec:
    for key in ("name", "url", "type", "lang"):
        if not entry.get(key):
            raise ValueError(f"source entry missing {key!r}: {entry}")
    if entry["type"] not in TYPES:
        raise ValueError(f"source {entry['name']!r}: type must be one of {TYPES}")
    if entry["type"] == "html-index" and not entry.get("selector"):
        raise ValueError(f"source {entry['name']!r}: html-index needs a selector")
    every = entry.get("every", "30m")
    interval = parse_interval(str(every)) if not isinstance(every, int) else every
    return SourceSpec(
        name=str(entry["name"]),
        url=str(entry["url"]),
        type=str(entry["type"]),
        lang=str(entry["lang"]),
        pair_key=entry.get("pair_key") or None,
        selector=entry.get("selector") or None,
        interval_seconds=interval,
        enabled=bool(entry.get("enabled", True)),
        verified=bool(entry.get("verified", False)),
        notes=entry.get("notes") or None,
    )


def load_file(path: Path) -> SourceFile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = raw.get("sources", []) if isinstance(raw, dict) else raw
    specs = [_spec_from_yaml(e) for e in entries or []]
    names = [s.name for s in specs]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise ValueError(f"duplicate source names in {path}: {sorted(dupes)}")
    return SourceFile(path=path, specs=specs)


def active_path(data_dir: Path, shipped: Path = SHIPPED) -> Path:
    override = data_copy_path(data_dir)
    return override if override.exists() else shipped


def load(data_dir: Path, shipped: Path = SHIPPED) -> SourceFile:
    return load_file(active_path(data_dir, shipped))


def save(data_dir: Path, specs: list[SourceSpec]) -> Path:
    """Write the operator copy (never the shipped file)."""
    path = data_copy_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"sources": [s.to_yaml() for s in specs]}
    path.write_text(
        "# Operator copy of the official-watch source list. Edit freely; the shipped default\n"
        "# is in the ttw_watch package and is used only when this file is absent.\n"
        + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=1000),
        encoding="utf-8",
    )
    return path
