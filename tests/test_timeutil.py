from datetime import UTC, datetime, timedelta

import pytest

from ttw_core import timeutil


def test_iso_z_roundtrip():
    dt = datetime(2026, 9, 18, 14, 5, 9, tzinfo=UTC)
    assert timeutil.iso_z(dt) == "2026-09-18T14:05:09Z"
    assert timeutil.parse_dt("2026-09-18T14:05:09Z") == dt


def test_parse_variety():
    assert timeutil.normalise("Fri, 18 Sep 2026 14:05:09 GMT") == "2026-09-18T14:05:09Z"
    assert timeutil.normalise("20260918140509") == "2026-09-18T14:05:09Z"
    assert timeutil.normalise("2026-09-18 16:05:09+02:00") == "2026-09-18T14:05:09Z"
    assert timeutil.normalise(1789999999) == "2026-09-21T14:13:19Z"
    assert timeutil.normalise("") is None
    assert timeutil.normalise("not a date") is None


def test_naive_is_utc():
    assert timeutil.iso_z(datetime(2026, 1, 1, 0, 0, 0)) == "2026-01-01T00:00:00Z"


@pytest.mark.parametrize(
    "text,seconds", [("6h", 21600), ("30m", 1800), ("2d", 172800), ("1w", 604800), ("90s", 90)]
)
def test_parse_interval(text, seconds):
    assert timeutil.parse_interval(text) == seconds
    assert timeutil.parse_interval(timeutil.format_interval(seconds)) == seconds


def test_parse_interval_rejects_garbage():
    with pytest.raises(ValueError):
        timeutil.parse_interval("soon")


def test_is_due():
    now = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)
    assert timeutil.is_due(None, 3600, now)
    assert not timeutil.is_due(timeutil.iso_z(now - timedelta(minutes=59)), 3600, now)
    assert timeutil.is_due(timeutil.iso_z(now - timedelta(minutes=60)), 3600, now)
    assert not timeutil.is_due(timeutil.iso_z(now - timedelta(days=9)), None, now)
    assert not timeutil.is_due(None, 0, now)
