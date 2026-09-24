from datetime import UTC, datetime

from ttw_core import report


def test_header_and_write(data_dir):
    run_at = datetime(2026, 9, 23, 10, 0, 0, tzinfo=UTC)
    path = report.write_report(
        "archiver",
        "Example Story!",
        "Title",
        "body text",
        params={"url": "https://x"},
        counts={"captures": 3},
        run_at=run_at,
        data_dir=data_dir,
    )
    assert path == data_dir / "reports" / "archiver" / "2026-09-23_example-story.md"
    text = path.read_text()
    assert text.startswith("# Title\n")
    assert "- Tool: `archiver`" in text
    assert "2026-09-23T10:00:00Z" in text
    assert "(local)" in text
    assert "- url: https://x" in text
    assert "- captures: 3" in text
    assert "—" not in text


def test_table_escapes_pipes():
    t = report.table(["a", "b"], [["x|y", "line\nbreak"]])
    assert "x\\|y" in t and "line break" in t


def test_code_block_grows_fence():
    assert report.code_block("has ``` inside").startswith("````")
