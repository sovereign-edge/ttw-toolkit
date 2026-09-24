from __future__ import annotations

from pathlib import Path

import pytest

from ttw_core import store

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("TTW_DATA_DIR", str(d))
    return d


@pytest.fixture
def conn(data_dir):
    c = store.connect(data_dir / "ttw.db")
    store.migrate(c)
    yield c
    c.close()
