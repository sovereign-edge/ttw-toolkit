"""A LaunchAgent plist that runs `ttw-run due` on an interval, and the cron equivalent.

The runner only writes the text. Loading it into launchd changes this Mac's persistent
configuration, so that step is the operator's: the instructions say exactly what to run.
"""

from __future__ import annotations

import plistlib
import shlex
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


def cron_schedule(every_seconds: int) -> str:
    """The five cron fields nearest to an interval: minutes, whole hours, or whole days."""
    minutes = max(1, every_seconds // 60)
    if minutes < 60:
        return f"*/{minutes} * * * *"
    hours = minutes // 60
    if hours < 24:
        return f"0 */{hours} * * *" if hours > 1 else "0 * * * *"
    days = hours // 24
    return f"0 0 */{days} * *" if days > 1 else "0 0 * * *"


def instructions(
    written_to: Path | None,
    every_seconds: int,
    repo_root: Path,
    label: str = LABEL,
    data_dir: Path | None = None,
) -> str:
    target = agent_path(label)
    source = shlex.quote(str(written_to)) if written_to else "<the file you saved>"
    log = (data_dir or repo_root / "data") / "runner.log"
    q_target, q_log = shlex.quote(str(target)), shlex.quote(str(log))
    return "\n".join(
        [
            "To install (macOS, per user; nothing here has been installed):",
            f"  cp {source} {q_target}" if written_to != target else f"  (already at {target})",
            f"  launchctl bootstrap gui/$(id -u) {q_target}",
            f"  launchctl print gui/$(id -u)/{label} | head -20   # check it loaded",
            "To run it once now:",
            f"  launchctl kickstart gui/$(id -u)/{label}",
            "To remove:",
            f"  launchctl bootout gui/$(id -u)/{label} && rm {q_target}",
            f"Output goes to {log}; `ttw-run history` shows what each run did.",
            "On Linux, the cron equivalent:",
            f"  {cron_schedule(every_seconds)} cd {shlex.quote(str(repo_root))} && "
            f"uv run ttw-run due >> {q_log} 2>&1",
        ]
    )
