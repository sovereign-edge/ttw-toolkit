import plistlib
from pathlib import Path

import pytest
from click.testing import CliRunner
from ttw_runner import cli, envfile, launchd

from .conftest import gate_returning, make_runner


def test_plist_runs_due_through_uv():
    text = launchd.plist(1800, Path("/repo/ttw-toolkit"), Path("/repo/ttw-toolkit/data"), uv="/opt/bin/uv")
    body = plistlib.loads(text.encode())
    assert body["Label"] == "com.sovereignedge.ttw-run" and body["StartInterval"] == 1800
    assert body["ProgramArguments"] == ["/opt/bin/uv", "--directory", "/repo/ttw-toolkit", "run", "ttw-run", "due"]
    assert body["WorkingDirectory"] == "/repo/ttw-toolkit" and body["RunAtLoad"] is False
    assert body["StandardOutPath"] == body["StandardErrorPath"] == "/repo/ttw-toolkit/data/runner.log"
    assert body["EnvironmentVariables"]["TTW_DATA_DIR"] == "/repo/ttw-toolkit/data"
    assert body["EnvironmentVariables"]["PATH"].startswith("/opt/bin:")
    with pytest.raises(ValueError):
        launchd.plist(30, Path("/r"), Path("/r/data"))
    text = launchd.instructions(Path("/tmp/x.plist"), 1800, Path("/repo/ttw-toolkit"))
    assert "nothing here has been installed" in text and "launchctl bootstrap gui/$(id -u)" in text
    assert "launchctl bootout" in text and "*/30 * * * * cd /repo/ttw-toolkit && uv run ttw-run due" in text
    assert "0 */6 * * *" in launchd.instructions(None, 6 * 3600, Path("/r"))
    assert "Output goes to /repo/ttw-toolkit/data/runner.log" in text


def test_instructions_survive_spaces_and_another_data_directory():
    text = launchd.instructions(Path("/Users/a b/out.plist"), 1800, Path("/Users/a b/ttw"), data_dir=Path("/Volumes/My Disk/ttw"))
    assert "cp '/Users/a b/out.plist' " in text
    assert "cd '/Users/a b/ttw' && uv run ttw-run due >> '/Volumes/My Disk/ttw/runner.log' 2>&1" in text
    assert "Output goes to /Volumes/My Disk/ttw/runner.log" in text
    # cron has no "every 24 hours" in the hour field
    assert [launchd.cron_schedule(s) for s in (60, 1800, 3600, 6 * 3600, 86400, 7 * 86400)] == [
        "*/1 * * * *", "*/30 * * * *", "0 * * * *", "0 */6 * * *", "0 0 * * *", "0 0 */7 * *",
    ]


def test_envfile_fills_only_what_is_missing(tmp_path):
    f = tmp_path / ".env"
    f.write_text(
        "# comment\nTTW_OPSEC_EXPECT=Proton,M247\nexport TTW_OPSEC_FORBID='Comcast'\n"
        'QUOTED="a b"  \nINLINE=value # trailing\nbad line\n=novalue\nALREADY=file\n',
        encoding="utf-8",
    )
    assert envfile.parse(f.read_text())["INLINE"] == "value"
    env = {"ALREADY": "shell"}
    added = envfile.load(f, env)
    assert added == ["TTW_OPSEC_EXPECT", "TTW_OPSEC_FORBID", "QUOTED", "INLINE"]
    assert env == {
        "ALREADY": "shell",
        "TTW_OPSEC_EXPECT": "Proton,M247",
        "TTW_OPSEC_FORBID": "Comcast",
        "QUOTED": "a b",
        "INLINE": "value",
    }
    assert envfile.load(tmp_path / "missing", env) == []


def test_envfile_values_that_used_to_keep_their_quotes(tmp_path):
    """A quoted value with a trailing comment kept its quotes, so a forbidden network
    written that way never matched anything."""
    text = (
        "\ufeffFIRST=one\n"
        'TTW_OPSEC_FORBID="Comcast" # home ISP\n'
        "SINGLE='a # b'   # note\n"
        "export\tTABBED=yes\n"
        'EQUALS="a=b"\r\n'
        'OPEN="unclosed value\n'
        "export NOT A KEY=x\n"
    )
    assert envfile.parse(text) == {
        "FIRST": "one",
        "TTW_OPSEC_FORBID": "Comcast",
        "SINGLE": "a # b",
        "TABBED": "yes",
        "EQUALS": "a=b",
        "OPEN": '"unclosed value',
    }


def run(runner, *args):
    return CliRunner().invoke(cli.main, list(args), obj=runner, catch_exceptions=False)


def test_cli_round_trip(data_dir, tmp_path):
    calls = []
    runner = make_runner(data_dir, calls)
    r = run(runner, "steps")
    assert r.output.startswith("opsec gate: fail\nnet-a") and "every 1h" in r.output and "since=24h" in r.output
    assert "off-e                off local every 1h" in r.output
    assert run(runner, "due", "--dry-run").output.strip() == "due: net-a, net-b, local-c, local-skip"
    r = run(runner, "set", "net-a", "--every", "30m", "--arg", "since=48h")
    assert r.output.strip() == "net-a: on, every 30m, since=48h"
    assert run(runner, "set", "net-b", "--disable").output.strip() == "net-b: off, every 6h"
    r = run(runner, "set", "net-a", "--every", "soon")
    assert r.exit_code != 0
    r = run(runner, "set", "nope", "--enable")
    assert r.exit_code != 0 and "unknown step" in r.output
    r = run(runner, "set", "net-a", "--arg", "novalue")
    assert r.exit_code != 0
    assert run(runner, "gate").output.strip() == "opsec gate: fail"
    assert run(runner, "gate", "warn").output.strip() == "opsec gate: warn"
    r = run(runner, "due")
    assert r.output.startswith("run 1 (schedule)") and "[ok] net-a: net-a done" in r.output
    assert "net-b" not in r.output and [c[0] for c in calls] == ["net-a", "local-c", "local-skip"]
    assert run(runner, "due").output.strip().endswith("nothing due")
    r = run(runner, "now")
    assert r.exit_code != 0 and "name one or more steps" in r.output
    r = run(runner, "now", "off-e")
    assert "[ok] off-e: off-e done" in r.output and "(manual)" in r.output
    assert run(runner, "now", "nope").exit_code != 0
    r = run(runner, "history", "--limit", "5")
    assert r.output.startswith("run 2 (manual)") and "run 1 (schedule)" in r.output
    assert "  [skipped] local-skip: nothing to do" in r.output
    r = run(runner, "steps")
    assert "ok: net-a done" in r.output and "due" not in r.output.split("net-a", 1)[1].split("\n", 1)[0]
    target = tmp_path / "out" / "ttw-run.plist"
    r = run(runner, "launchd", "--every", "30m", "--write", str(target))
    assert r.output.startswith(f"wrote {target}") and "launchctl bootstrap" in r.output
    assert plistlib.loads(target.read_bytes())["StartInterval"] == 1800
    r = run(runner, "launchd", "--every", "10s")
    assert r.exit_code != 0 and "at least 60 seconds" in r.output
    r = run(runner, "launchd")
    assert r.output.startswith("<?xml") and "com.sovereignedge.ttw-run" in r.output


def test_cli_exit_status_says_when_a_run_needs_attention(data_dir):
    calls = []
    runner = make_runner(data_dir, calls)
    r = run(runner, "due")  # net-b raises in the fake registry
    assert r.exit_code == 4 and "[failed] net-b" in r.output
    held = make_runner(data_dir, calls, gate=gate_returning("fail"))
    r = run(held, "now", "net-a", "local-c")
    assert r.exit_code == 4 and "held back by the opsec gate (fail)" in r.output
    assert run(make_runner(data_dir, calls), "now", "local-c", "local-skip").exit_code == 0


def test_cli_reports_a_busy_runner(data_dir):
    import fcntl

    runner = make_runner(data_dir)
    handle = open(data_dir / "runner.lock", "w")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        r = run(runner, "due")
        assert r.exit_code == 3 and "another run is in progress" in r.output
    finally:
        handle.close()
