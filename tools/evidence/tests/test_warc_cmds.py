from click.testing import CliRunner
from ttw_evidence.cli import main

from .conftest import add_capture


def test_sync_backfills_only_rows_without_records(ev, data_dir):
    a = add_capture(ev, b"one")
    b = add_capture(ev, b"two", with_warc=False)
    c = add_capture(ev, b"three", with_warc=False, status=None)
    d = add_capture(ev, b"gone", with_warc=False)
    (
        data_dir / ev.conn.execute("SELECT raw_path FROM captures WHERE id=?", (d,)).fetchone()[0]
    ).unlink()
    r = ev.warc_sync()
    assert (r.scanned, r.written, r.skipped_missing, r.failed) == (3, 2, 1, 0)
    rows = {row["id"]: row for row in ev.conn.execute("SELECT * FROM captures")}
    assert rows[a]["warc_record_id"] and rows[b]["warc_record_id"] and rows[c]["warc_record_id"]
    assert rows[d]["warc_record_id"] is None
    assert rows[b]["warc_path"] == rows[a]["warc_path"] == "warc/archiver/2026-09-24.warc.gz"
    # idempotent
    r2 = ev.warc_sync()
    assert (r2.scanned, r2.written, r2.skipped_missing) == (1, 0, 1)
    assert all(c.result == "ok" for c in ev.warc_verify())
    assert len(ev.warc_verify()) == 3


def test_verify_detects_tampered_body_and_missing_file(ev, data_dir):
    a = add_capture(ev, b"first body")
    b = add_capture(ev, b"second body", tool="official-watch")
    ok = ev.warc_verify()
    assert [(c.capture_id, c.result) for c in ok] == [(a, "ok"), (b, "ok")]
    rows = {r["id"]: r for r in ev.conn.execute("SELECT * FROM captures")}
    # a row whose recorded hash no longer matches the record payload is a mismatch
    ev.conn.execute("UPDATE captures SET sha256 = ? WHERE id = ?", ("f" * 64, a))
    ev.conn.commit()
    checks = ev.warc_verify()
    assert [(c.capture_id, c.result) for c in checks] == [(a, "mismatch"), (b, "ok")]
    (data_dir / rows[b]["warc_path"]).unlink()
    checks = ev.warc_verify(since="7d")
    assert [(c.capture_id, c.result) for c in checks] == [(a, "mismatch"), (b, "missing")]
    assert checks[1].detail == "warc file missing"


def test_verify_detects_tampered_warc_payload(ev, data_dir):
    import gzip

    from warcio.warcwriter import WARCWriter

    a = add_capture(ev, b"honest body")
    row = ev.conn.execute("SELECT * FROM captures WHERE id=?", (a,)).fetchone()
    path = data_dir / row["warc_path"]
    # rewrite the file with the same record id but a different payload
    from io import BytesIO

    out = BytesIO()
    w = WARCWriter(out, gzip=True)
    rec = w.create_warc_record(
        row["final_url"],
        "resource",
        payload=BytesIO(b"tampered body"),
        length=13,
        warc_headers_dict={
            "WARC-Record-ID": f"<{row['warc_record_id']}>",
            "WARC-Payload-Digest": "sha256:" + row["sha256"],
        },
    )
    w.write_record(rec)
    path.write_bytes(out.getvalue())
    assert gzip.decompress(path.read_bytes())
    checks = ev.warc_verify()
    assert checks[0].result == "mismatch" and checks[0].detail.startswith("payload sha256")


def test_verify_since_filters_old_captures(ev):
    add_capture(ev, b"old", at="2026-01-01T00:00:00Z")
    new = add_capture(ev, b"new")
    assert [c.capture_id for c in ev.warc_verify(since="7d")] == [new]
    assert len(ev.warc_verify()) == 2


def test_cli_warc_sync_and_verify(ev, data_dir):
    add_capture(ev, b"cli body", with_warc=False)
    runner = CliRunner()
    r = runner.invoke(main, ["warc", "sync"], obj=ev)
    assert r.exit_code == 0 and "written 1" in r.output
    r = runner.invoke(main, ["warc", "verify"], obj=ev)
    assert r.exit_code == 0 and "1 records checked, 0 not ok" in r.output
