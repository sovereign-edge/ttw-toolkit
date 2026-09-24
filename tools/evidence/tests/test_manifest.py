from datetime import timedelta

from click.testing import CliRunner
from ttw_evidence.cli import main
from ttw_evidence.core import Evidence

from ttw_core import store

from .conftest import NOW, add_capture


def test_manifest_format_and_idempotence(ev, data_dir):
    a = add_capture(ev, b"alpha")
    add_capture(ev, b"other day", at="2026-09-23T10:00:00Z")
    r = ev.manifest("2026-09-24")
    assert r.changed and r.path == "manifests/2026-09-24.sha256" and r.lines == 3
    text = (data_dir / r.path).read_text()
    lines = text.splitlines()
    assert lines[0].startswith(
        "# ttw-toolkit 0.1.0 evidence manifest for 2026-09-24; generated 2026-09-24T12:00:00Z; 3 files"
    )
    row = store.get_capture(ev.conn, a)
    assert lines[1] == f"{row['sha256']}  {row['raw_path']}"
    assert lines[2].endswith(f"  {row['text_path']}")
    assert lines[3].endswith("  warc/archiver/2026-09-24.warc.gz")
    assert all("  " in ln and len(ln.split("  ")[0]) == 64 for ln in lines[1:])
    assert not any("2026/09/23" in ln for ln in lines)
    assert r.sha256 == store.sha256_hex(text.encode())
    # regenerating an unchanged day: byte-identical file, same row, even at a later time
    later = Evidence(conn=ev.conn, data_dir=data_dir, now=NOW + timedelta(hours=3))
    r2 = later.manifest("2026-09-24")
    assert not r2.changed and r2.id == r.id and r2.sha256 == r.sha256
    assert (data_dir / r.path).read_text() == text
    assert len(ev.manifests()) == 1


def test_manifest_supersedes_when_the_day_changes(ev, data_dir):
    add_capture(ev, b"alpha")
    r1 = ev.manifest("2026-09-24")
    (data_dir / r1.path).with_name("2026-09-24.sha256.tsr").write_bytes(b"token")
    ev.conn.execute(
        "INSERT INTO evidence_timestamps(manifest_id, method, token_path, verified, created_at) "
        "VALUES (?,?,?,?,?)",
        (r1.id, "rfc3161", "manifests/2026-09-24.sha256.tsr", 1, "2026-09-24T12:00:00Z"),
    )
    ev.conn.commit()
    add_capture(ev, b"beta", at="2026-09-24T18:00:00Z")
    later = Evidence(conn=ev.conn, data_dir=data_dir, now=NOW + timedelta(hours=7))
    r2 = later.manifest("2026-09-24")
    assert r2.changed and r2.id != r1.id and r2.lines == 5
    assert r2.superseded_path == "manifests/2026-09-24.sha256.superseded-20260924T190000Z"
    assert (data_dir / r2.superseded_path).is_file()
    assert (data_dir / r2.path).is_file()
    assert (
        data_dir / "manifests" / "2026-09-24.sha256.superseded-20260924T190000Z.tsr"
    ).read_bytes() == b"token"
    rows = ev.manifests("2026-09-24")
    assert [(m["id"], bool(m["superseded"]), m["path"]) for m in rows] == [
        (r1.id, True, r2.superseded_path),
        (r2.id, False, r2.path),
    ]
    ts = ev.timestamps(r1.id)
    assert ts[0]["token_path"] == "manifests/2026-09-24.sha256.superseded-20260924T190000Z.tsr"
    assert ev.current_manifest("2026-09-24")["id"] == r2.id


def test_verify_catches_changed_and_missing_files(ev, data_dir):
    a = add_capture(ev, b"alpha")
    b = add_capture(ev, b"beta", text=None)
    ev.manifest("2026-09-24")
    lines = ev.verify("2026-09-24")
    assert {ln.result for ln in lines} == {"ok"}
    assert [ln.kind for ln in lines].count("manifest") == 1
    ra, rb = store.get_capture(ev.conn, a), store.get_capture(ev.conn, b)
    (data_dir / ra["text_path"]).write_text("edited afterwards")
    (data_dir / rb["raw_path"]).unlink()
    results = {ln.path: ln.result for ln in ev.verify("2026-09-24")}
    assert results[ra["text_path"]] == "mismatch"
    assert results[rb["raw_path"]] == "missing"
    assert results[ra["raw_path"]] == "ok"
    assert results["manifests/2026-09-24.sha256"] == "ok"
    runner = CliRunner()
    r = runner.invoke(main, ["verify", "--date", "2026-09-24"], obj=ev)
    assert r.exit_code == 1 and "mismatch file" in r.output and "missing  file" in r.output


def test_manifest_cli_and_missing_report(ev, data_dir):
    a = add_capture(ev, b"alpha")
    (data_dir / store.get_capture(ev.conn, a)["text_path"]).unlink()
    runner = CliRunner()
    r = runner.invoke(main, ["manifest", "--date", "2026-09-24"], obj=ev)
    assert r.exit_code == 0 and "written: manifests/2026-09-24.sha256 (2 files" in r.output
    assert "missing on disk, not listed: text/archiver" in r.output
    r = runner.invoke(main, ["manifest", "--date", "2026-09-24"], obj=ev)
    assert "unchanged:" in r.output
    r = runner.invoke(main, ["manifests"], obj=ev)
    assert "2026-09-24 manifests/2026-09-24.sha256" in r.output
