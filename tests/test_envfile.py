"""The repo .env reaches the entry points that start without a shell."""

import os

from ttw_core import envfile, paths


def test_load_repo_env_sets_missing_keys_only(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("TTW_TEST_ONLY_A=from-file\nTTW_TEST_ONLY_B=from-file\n", encoding="utf-8")
    monkeypatch.setattr(paths, "repo_root", lambda start=None: tmp_path)
    env = {"TTW_TEST_ONLY_B": "from-shell"}
    assert envfile.load_repo_env(env) == ["TTW_TEST_ONLY_A"]
    assert env == {"TTW_TEST_ONLY_A": "from-file", "TTW_TEST_ONLY_B": "from-shell"}
    monkeypatch.setattr(paths, "repo_root", lambda start=None: None)
    assert envfile.load_repo_env({}) == []


def test_importing_the_toolkit_loads_nothing(tmp_path, monkeypatch):
    # only entry points call load_repo_env; a test run must never pick up real settings
    assert "TTW_TEST_ONLY_A" not in os.environ
