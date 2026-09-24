import json
from pathlib import Path

from ttw_core import store


def test_migrate_is_idempotent(conn):
    assert store.migrate(conn) == []
    names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations")]
    assert "ttw_core/0001_captures.sql" in names
    cols = {r[1] for r in conn.execute("PRAGMA table_info(captures)")}
    assert {
        "tool",
        "requested_url",
        "final_url",
        "status",
        "captured_at",
        "sha256",
        "raw_path",
    } <= cols


def test_extra_migration_dir(conn, tmp_path):
    mig = tmp_path / "mytool" / "migrations"
    mig.mkdir(parents=True)
    (mig / "0001_x.sql").write_text("CREATE TABLE x(id INTEGER PRIMARY KEY);")
    assert store.migrate(conn, [mig]) == ["mytool/0001_x.sql"]
    assert store.migrate(conn, [mig]) == []


def test_raw_path_layout(data_dir):
    p = store.raw_path_for("archiver", "ab" * 32, "html", "2026-09-18T14:05:09Z", data_dir)
    assert p == data_dir / "raw" / "archiver" / "2026" / "09" / "18" / ("ab" * 32 + ".html")
    assert store.text_path_for(p) == data_dir / "text" / "archiver" / "2026" / "09" / "18" / (
        "ab" * 32 + ".txt"
    )


def test_write_raw_never_modifies(tmp_path: Path):
    p = tmp_path / "x.html"
    store.write_raw(p, b"hello")
    store.write_raw(p, b"hello")
    assert p.read_bytes() == b"hello"
    try:
        store.write_raw(p, b"changed")
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected refusal to overwrite raw file")
    assert p.read_bytes() == b"hello"


def test_ext_for():
    assert store.ext_for("text/html; charset=utf-8") == "html"
    assert store.ext_for("application/pdf") == "pdf"
    assert store.ext_for(None, "https://x/y/file.JSON?x=1") == "json"
    assert store.ext_for("application/octet-stream", "https://x/y/") == "bin"


def test_insert_and_get_capture(conn):
    row = store.CaptureRow(
        tool="t",
        requested_url="https://a",
        final_url="https://b",
        status=200,
        captured_at="2026-09-18T14:05:09Z",
        sha256="0" * 64,
        raw_path="data/raw/x",
        headers_json=store.headers_to_json(
            [("Content-Type", "text/html"), ("Set-Cookie", "a"), ("set-cookie", "b")]
        ),
    )
    cid = store.insert_capture(conn, row)
    got = store.get_capture(conn, cid)
    assert got["final_url"] == "https://b"
    assert json.loads(got["headers_json"])["set-cookie"] == ["a", "b"]
