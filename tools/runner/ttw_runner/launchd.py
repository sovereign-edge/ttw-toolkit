"""A LaunchAgent plist that runs `ttw-run due` on an interval, and the cron equivalent.

The runner only writes the text. Loading it into launchd changes this Mac's persistent
configuration, so that step is the operator's: the instructions say exactly what to run.
"""

from __future__ import annotations

import plistlib
import shutil
from pathlib import Path

LABEL = "com.sovereignedge.ttw-run"
DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def find_uv() -> str:
    found = shutil.which("uv")
    if found:
        return found
    for candidate in (Path.home() / ".local/bin/uv", Path("/opt/homebrew/bin/uv")):
        if candidate.is_file():
            return str(candidate)
    return "uv"


def plist(
    every_seconds: int,
    repo_root: Path,
    data_dir: Path,
    uv: str | None = None,
    label: str = LABEL,
) -> str:
    """The plist as XML text. StartInterval fires every N seconds while the user is
    logged in; a run that finds nothing due exits at once."""
    if every_seconds < 60:
        raise ValueError("the interval must be at least 60 seconds")
    uv = uv or find_uv()
    log = str(data_dir / "runner.log")
    body = {
        "Label": label,
        "ProgramArguments": [uv, "--directory", str(repo_root), "run", "ttw-run", "due"],
        "WorkingDirectory": str(repo_root),
        "StartInterval": int(every_seconds),
        "RunAtLoad": False,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "EnvironmentVariables": {
            "PATH": f"{Path(uv).parent}:{DEFAULT_PATH}" if "/" in uv else DEFAULT_PATH,
            "TTW_DATA_DIR": str(data_dir),
        },
    }
    return plistlib.dumps(body, sort_keys=False).decode("utf-8")


def agent_path(label: str = LABEL) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def instructions(
    written_to: Path | None, every_seconds: int, repo_root: Path, label: str = LABEL
) -> str:
    target = agent_path(label)
    source = written_to or Path("<the file you saved>")
    minutes = max(1, every_seconds // 60)
    cron = f"*/{minutes}" if minutes < 60 else "0"
    hours = "*" if minutes < 60 else f"*/{max(1, minutes // 60)}"
    return "\n".join(
        [
            "To install (macOS, per user; nothing here has been installed):",
            f"  cp {source} {target}" if source != target else f"  (already at {target})",
            f"  launchctl bootstrap gui/$(id -u) {target}",
            f"  launchctl print gui/$(id -u)/{label} | head -20   # check it loaded",
            "To run it once now:",
            f"  launchctl kickstart gui/$(id -u)/{label}",
            "To remove:",
            f"  launchctl bootout gui/$(id -u)/{label} && rm {target}",
            "Output goes to data/runner.log; `ttw-run history` shows what each run did.",
            "On Linux, the cron equivalent:",
            f"  {cron} {hours} * * * cd {repo_root} && uv run ttw-run due >> data/runner.log 2>&1",
        ]
    )
