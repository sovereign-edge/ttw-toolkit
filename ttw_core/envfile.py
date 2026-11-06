"""Read KEY=VALUE lines from a .env file into the environment, without overriding what
is already set.

The entry points that run without a shell (the scheduled runner under launchd, the web
app, the connector started by a GUI app) call load_repo_env() so that a setting kept in
the repo's .env means the same thing everywhere. That matters most for the opsec
expectations: a check that cannot see them only warns. Nothing is loaded at import.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path

from ttw_core import paths


def _value(text: str) -> str:
    """The value part of a line: a quoted value ends at its closing quote (whatever
    follows, such as a comment); an unquoted one ends at ' #'."""
    text = text.strip()
    if text[:1] in ("'", '"'):
        end = text.find(text[0], 1)
        if end != -1:
            return text[1:end]
    if " #" in text:
        text = text.split(" #", 1)[0]
    return text.rstrip()


def parse(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.lstrip("﻿").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        head, _, rest = line.partition("=")
        words = head.split()
        if len(words) == 2 and words[0] == "export":
            words = words[1:]
        if len(words) != 1 or not words[0].replace("_", "").isalnum():
            continue
        out[words[0]] = _value(rest)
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


def load_repo_env(env: MutableMapping[str, str] | None = None) -> list[str]:
    """Load <repo>/.env when this is a checkout. Returns the keys set."""
    root = paths.repo_root()
    return load(root / ".env", env) if root is not None else []
