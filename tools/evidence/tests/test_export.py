import csv
import io
import zipfile

import pytest
from click.testing import CliRunner
from ttw_evidence.cli import main
from ttw_evidence.core import STORY_MISSING
from warcio.archiveiterator import ArchiveIterator

from ttw_core import store

from .conftest import FIXTURES, add_capture


def _track(ev, url: str, capture_ids: list[int]) -> int:
    cur = ev.conn.execute(
        "INSERT INTO tracked_urls(url, label, created_at) VALUES (?,?,?)",
        (url, "lbl", "2026-09-24T00:00:00Z"),
    )
    for cid in capture_ids:
        ev.conn.execute(
            "INSERT INTO archiver_captures(capture_id, tracked_id, kind) VALUES (?,?,'fetch')",
            (cid, cur.lastrowid),
        )
    ev.conn.commit()
    return int(cur.lastrowid)


def test_export_bundle_contents_and_determinism(ev, data_dir, tmp_path):
    a = add_capture(ev, b"<p>alpha</p>", url="https://a.test/1")
    b = add_capture(
        ev, b"<p>beta</p>", url="https://a.test/2", at="2026-09-23T09:00:00Z", text=None
    )
    add_capture(ev, b"<p>not selected</p>", url="https://a.test/3")
    ev.manifest("2026-09-24")
    (data_dir / "manifests" / "2026-09-24.sha256.tsr").write_bytes(
        (FIXTURES / "tsa" / "manifest.sha256.tsr").read_bytes()
    )
    (data_dir / "manifests" / "tsa").mkdir()
    (data_dir / "manifests" / "tsa" / "tsa.crt").write_bytes(b"cert")
    out = tmp_path / "bundle.zip"
    r = ev.export(out, capture_ids=[b, a])
    assert r.capture_ids == [a, b] and r.manifest_dates == ["2026-09-24"]
    ra, rb = store.get_capture(ev.conn, a), store.get_capture(ev.conn, b)
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert names == sorted(names) == r.files
        assert set(names) == {
            "README.md",
            "bundle.warc.gz",
            "captures.csv",
            "manifest.sha256",
            "manifests/2026-09-24.sha256",
            "manifests/2026-09-24.sha256.tsr",
            "manifests/tsa/tsa.crt",
            ra["raw_path"],
            ra["text_path"],
            rb["raw_path"],
        }
        assert zf.read(ra["raw_path"]) == b"<p>alpha</p>"
        # manifest covers every other file
        entries = dict(
            reversed(line.split("  ", 1))
            for line in zf.read("manifest.sha256").decode().splitlines()
        )
        assert set(entries) == set(names) - {"manifest.sha256"}
        for name, digest in entries.items():
            assert store.sha256_hex(zf.read(name)) == digest
        rows = list(csv.DictReader(io.StringIO(zf.read("captures.csv").decode())))
        assert [int(x["id"]) for x in rows] == [a, b]
        assert rows[0]["warc_record_id"] == ra["warc_record_id"]
        recs = [
            (x.rec_type, dict(x.rec_headers.headers), x.content_stream().read())
            for x in ArchiveIterator(io.BytesIO(zf.read("bundle.warc.gz")))
        ]
        assert [x[0] for x in recs] == ["warcinfo", "response", "response"]
        ids = {h["WARC-Record-ID"].strip("<>"): (h, body) for _, h, body in recs[1:]}
        assert set(ids) == {ra["warc_record_id"], rb["warc_record_id"]}
        assert ids[ra["warc_record_id"]][1] == b"<p>alpha</p>"
        assert ids[ra["warc_record_id"]][0]["WARC-Payload-Digest"] == "sha256:" + ra["sha256"]
        assert ids[ra["warc_record_id"]][0]["WARC-X-TTW-Note"] == "body stored decoded"
        readme = zf.read("README.md").decode()
        assert "sha256sum -c manifest.sha256" in readme and "openssl ts -verify" in readme
        assert f"ids {a}, {b}" in readme and "2026-09-24T12:00:00Z" in readme
        assert all(zi.date_time == (2026, 9, 24, 12, 0, 0) for zi in zf.infolist())
    again = tmp_path / "bundle2.zip"
    ev.export(again, capture_ids=[a, b])
    assert again.read_bytes() == out.read_bytes()
    assert r.sha256 == store.sha256_hex(out.read_bytes())


def test_export_selection_by_url_tool_since_and_story(ev, tmp_path):
    a = add_capture(ev, b"one", url="https://a.test/1")
    b = add_capture(ev, b"two", url="https://a.test/1", at="2026-09-01T00:00:00Z")
    c = add_capture(ev, b"three", tool="official-watch")
    tid = _track(ev, "https://a.test/1", [a, b])
    assert [r["id"] for r in ev.select_captures(url="https://a.test/1")] == [a, b]
    assert [r["id"] for r in ev.select_captures(url=tid)] == [a, b]
    assert [r["id"] for r in ev.select_captures(tool="archiver", since="7d")] == [a]
    assert [r["id"] for r in ev.select_captures(tool="archiver")] == [a, b]
    assert [r["id"] for r in ev.select_captures(tool="official-watch", capture_ids=[a])] == [a, c]
    with pytest.raises(LookupError, match="not a tracked URL"):
        ev.select_captures(url="https://nope.test/")
    with pytest.raises(LookupError, match=STORY_MISSING):
        ev.select_captures(story="ship")
    ev.conn.executescript(
        """CREATE TABLE stories(id INTEGER PRIMARY KEY, slug TEXT);
           CREATE TABLE story_links(story_id INTEGER, kind TEXT, ref TEXT);
           INSERT INTO stories VALUES (1, 'ship');"""
    )
    ev.conn.executemany(
        "INSERT INTO story_links VALUES (1, ?, ?)",
        [("capture", str(c)), ("tracked_url", str(tid)), ("post", "x")],
    )
    ev.conn.commit()
    assert [r["id"] for r in ev.select_captures(story="ship")] == [a, b, c]
    with pytest.raises(LookupError, match="no story"):
        ev.select_captures(story="other")
    r = ev.export(tmp_path / "s.zip", story="ship")
    assert r.capture_ids == [a, b, c] and r.manifest_dates == []


def test_export_cli(ev, tmp_path):
    a = add_capture(ev, b"one")
    runner = CliRunner()
    out = tmp_path / "x.zip"
    r = runner.invoke(main, ["export", "--capture", str(a), "--out", str(out)], obj=ev)
    assert r.exit_code == 0 and "1 captures" in r.output and out.is_file()
    r = runner.invoke(main, ["export", "--story", "ship", "--out", str(out)], obj=ev)
    assert r.exit_code == 1 and STORY_MISSING in r.output
    r = runner.invoke(main, ["export", "--out", str(out)], obj=ev)
    assert r.exit_code == 2
    r = runner.invoke(main, ["export", "--capture", "999", "--out", str(out)], obj=ev)
    assert r.exit_code == 1 and "no captures selected" in r.output
