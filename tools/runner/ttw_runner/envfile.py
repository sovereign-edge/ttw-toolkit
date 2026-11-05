"""Read KEY=VALUE lines from a .env file into the environment, without overriding what
is already set. launchd starts jobs with an almost empty environment, so the runner
loads the repo's .env itself; the other commands keep reading the shell's environment."""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path


def parse(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        line = line.removeprefix("export ").strip()
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        out[key] = value
    return out


def load(path: Path, env: MutableMapping[str, str] | None = None) -> list[str]:
    """Set every key from the file that the environment does not have. Returns the keys
    set, never the values."""
    env = os.environ if env is None else env
    try:
        values = parse(path.read_text(encoding="utf-8"))
    except OSError:
        return []
    added = []
    for key, value in values.items():
        if key not in env:
            env[key] = value
            added.append(key)
    return added
