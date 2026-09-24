"""Locate the data directory. Order: TTW_DATA_DIR, then <repo root>/data, then ./data."""

from __future__ import annotations

import os
from pathlib import Path


def repo_root(start: Path | None = None) -> Path | None:
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "ttw_core").is_dir() and (candidate / "pyproject.toml").is_file():
            return candidate
    return None


def data_dir() -> Path:
    env = os.environ.get("TTW_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    root = repo_root()
    if root is not None:
        return root / "data"
    return Path.cwd() / "data"


def db_path() -> Path:
    return data_dir() / "ttw.db"
