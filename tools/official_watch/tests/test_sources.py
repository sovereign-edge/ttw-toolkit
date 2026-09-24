from pathlib import Path

import pytest
import yaml
from ttw_watch import sources as S

from .conftest import FIXTURES


def test_shipped_sources_are_valid():
    sf = S.load_file(S.SHIPPED)
    names = [s.name for s in sf.specs]
    assert {
        "mfa-zh",
        "mfa-en",
        "mfa-top",
        "mnd-zh",
        "whitehouse-briefings",
        "pentagon-transcripts",
        "state-briefings",
        "xinhua-en-china",
    } <= set(names)
    for s in sf.specs:
        assert s.type in S.TYPES and s.lang in S.LANGS
        assert s.type != "html-index" or s.selector
        assert s.verified is False  # verification state lives in the DB
    mfa = {s.name: s for s in sf.specs}
    assert mfa["mfa-zh"].pair_key == mfa["mfa-en"].pair_key == "mfa"
    assert mfa["mfa-zh"].interval_seconds == 1800
    text = S.SHIPPED.read_text(encoding="utf-8")
    assert "\u2014" not in text


def test_add_and_disable_write_operator_copy_only(watch, data_dir):
    shipped_before = (FIXTURES / "sources.yaml").read_bytes()
    src = watch.add_source(
        "new-feed", "https://new.test/feed/", "rss", "en", pair_key="p", every="2h"
    )
    assert src.interval_seconds == 7200 and src.enabled and not src.verified
    copy = S.data_copy_path(data_dir)
    assert copy.exists()
    assert (FIXTURES / "sources.yaml").read_bytes() == shipped_before
    names = [s.name for s in watch.sources()]
    assert names[-1] == "new-feed" and "mfa-zh" in names
    watch.set_enabled("mfa-zh", False)
    assert not watch.source("mfa-zh").enabled
    doc = yaml.safe_load(copy.read_text())
    by = {e["name"]: e for e in doc["sources"]}
    assert by["mfa-zh"]["enabled"] is False and by["new-feed"]["every"] == "2h"
    # replacing by name is idempotent
    watch.add_source("new-feed", "https://new.test/feed2/", "rss", "en")
    assert [s.name for s in watch.sources()].count("new-feed") == 1
    assert watch.source("new-feed").url == "https://new.test/feed2/"
    with pytest.raises(LookupError):
        watch.set_enabled("nope", True)
    with pytest.raises(ValueError):
        watch.add_source("bad", "https://x.test/", "html-index", "en")


def test_bad_yaml_entries_rejected(tmp_path: Path):
    p = tmp_path / "s.yaml"
    p.write_text(
        "sources:\n  - name: a\n    url: https://a.test/\n    type: html-index\n    lang: en\n"
    )
    with pytest.raises(ValueError):
        S.load_file(p)
    p.write_text(
        "sources:\n  - {name: a, url: https://a.test/, type: rss, lang: en}\n  - {name: a, url: https://b.test/, type: rss, lang: en}\n"
    )
    with pytest.raises(ValueError):
        S.load_file(p)
