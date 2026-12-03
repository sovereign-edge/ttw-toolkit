from datetime import timedelta

import pytest
from ttw_reddit import client as cl
from ttw_reddit.client import (
    CredentialsMissing,
    FixtureClient,
    RequestCapReached,
    RequestCounter,
    credentials_status,
    from_env,
    public_dict,
    query_terms,
    resolve_id,
    time_filter_for,
)

from .conftest import CD, FIXTURES, GEO, NOW, QUERY, SUBS, Clock


@pytest.mark.parametrize(
    "ref",
    [
        "1nkq7xa",
        "t3_1nkq7xa",
        "1NKQ7XA",
        "https://www.reddit.com/r/CredibleDefense/comments/1nkq7xa/cnn_us_military/",
        "https://old.reddit.com/r/CredibleDefense/comments/1nkq7xa/",
        "https://www.reddit.com/comments/1nkq7xa?utm_source=share",
        "/r/CredibleDefense/comments/1nkq7xa/cnn_us_military/nlq1c4d/",
        "https://redd.it/1nkq7xa",
        "redd.it/1nkq7xa",
    ],
)
def test_resolve_id_forms(ref):
    assert resolve_id(ref) == "1nkq7xa"


def test_resolve_id_rejects_garbage():
    with pytest.raises(ValueError):
        resolve_id("https://www.reddit.com/r/CredibleDefense/")
    with pytest.raises(ValueError):
        resolve_id("not an id at all")


def test_query_terms_and_time_filter():
    assert query_terms(QUERY) == ["ai", "chinese ship", "cnn"]
    assert time_filter_for(3600) == "hour"
    assert time_filter_for(7 * 86400) == "week"
    assert time_filter_for(8 * 86400) == "month"
    assert time_filter_for(400 * 86400) == "all"


def test_fixture_search_filters_subreddits_terms_and_window(client):
    ids = [s.id for s in client.search(QUERY, SUBS, "week", 100)]
    # ordered by score desc; r/Sino (not in the list) and the 13 day old post are excluded
    assert ids == ["1nkn8ab", "1nkm5rt", CD, GEO, "1nkw3pz"]
    everything = [s.id for s in client.search(QUERY, [], "all", 100)]
    assert "1nkp2qq" in everything and "1n9x2ab" in everything
    assert [s.id for s in client.search(QUERY, SUBS, "week", 2)] == ["1nkn8ab", "1nkm5rt"]
    assert [s.id for s in client.search('"nothing matches this"', SUBS, "week", 10)] == []
    assert [s.id for s in client.search(QUERY, ["OSINT"], "week", 10)] == ["1nkw3pz"]


def test_fixture_submission_and_comment_forest(client):
    sub = client.submission(CD)
    assert sub.subreddit == "CredibleDefense" and sub.score == 412 and not sub.is_self
    assert sub.raw["name"] == "t3_1nkq7xa" and sub.absolute_url.startswith(
        "https://www.reddit.com/r/"
    )
    comments = list(client.comments(CD))
    assert len(comments) == 23
    assert max(c.depth for c in comments) == 4
    roots = [c for c in comments if c.parent_id == "t3_1nkq7xa"]
    assert all(c.depth == 0 for c in roots) and len(roots) == 9
    by_id = {c.id: c for c in comments}
    deep = by_id["nlq2n2s"]
    assert deep.depth == 4 and by_id[deep.parent_id[3:]].depth == 3
    assert len(list(client.comments(CD, depth=1))) == 14


def test_fixture_snapshots_advance_per_fetch(client):
    first = client.submission(CD)
    assert first.score == 412 and len(list(client.comments(CD))) == 23
    second = client.submission(CD)
    assert second.score == 468 and len(list(client.comments(CD))) == 28
    third = client.submission(CD)
    assert third.score == 468  # stays on the last snapshot
    assert client.snapshot_path(CD).name == "1nkq7xa.2.json"
    primed = FixtureClient(FIXTURES)
    primed.prime({CD: 1, "nope": 3})
    assert primed.submission(CD).score == 468
    pinned = FixtureClient(FIXTURES, snapshot=0)
    pinned.submission(CD)
    assert pinned.submission(CD).score == 412


def test_fixture_search_honours_time_filter_against_clock():
    old = Clock(NOW + timedelta(days=10))
    client = FixtureClient(FIXTURES, now=old)
    assert [s.id for s in client.search(QUERY, SUBS, "week", 100)] == []
    assert len([s.id for s in client.search(QUERY, SUBS, "month", 100)]) == 6


def test_request_counter_cap_raises_before_sending(client):
    client.counter.cap = 3
    client.submission(CD)
    list(client.comments(CD))
    client.submission(GEO)
    with pytest.raises(RequestCapReached) as exc:
        list(client.comments(GEO))
    assert exc.value.count == 3 and exc.value.cap == 3
    assert "request cap reached" in str(exc.value)
    assert client.counter.remaining == 0
    unlimited = RequestCounter(None)
    for _ in range(1000):
        unlimited.hit()
    assert unlimited.remaining is None


def test_unknown_fixture_is_a_lookup_error(client):
    with pytest.raises(LookupError):
        client.submission("zzzzzz")


def test_public_dict_drops_private_members_and_names_objects():
    class Redditor:
        def __init__(self, name):
            self.name = name

    class Sub:
        display_name = "CredibleDefense"

    class Fake:
        def __init__(self):
            self._reddit = object()
            self.id = "abc"
            self.author = Redditor("someone")
            self.subreddit = Sub()
            self.score = 3
            self.edited = False
            self.awards = [{"name": "x", "_hidden": 1}]

    d = public_dict(Fake())
    assert d == {
        "id": "abc",
        "author": "someone",
        "subreddit": "CredibleDefense",
        "score": 3,
        "edited": False,
        "awards": [{"name": "x"}],
    }


def test_credentials_missing_explains_what_to_set(monkeypatch):
    for var in cl.REQUIRED_VARS:
        monkeypatch.delenv(var, raising=False)
    present, reason = credentials_status()
    assert not present
    assert "REDDIT_CLIENT_ID" in reason and cl.REGISTER_URL in reason
    assert "research account" in reason
    built, why = from_env()
    assert built is None and why == reason
    with pytest.raises(CredentialsMissing):
        cl.PrawClient.from_env()


def test_praw_client_builds_with_counting_requestor(monkeypatch):
    monkeypatch.setenv("REDDIT_CLIENT_ID", "id")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "secret")
    monkeypatch.setenv("REDDIT_USER_AGENT", "ttw-test/0.1 (research)")
    monkeypatch.delenv("REDDIT_RESEARCH_USERNAME", raising=False)
    built, why = from_env(request_cap=7)
    assert built is not None and built.counter.cap == 7
    assert built.reddit.read_only is True
    assert "praw client" in built.describe() and "cap 7" in built.describe()
    requestor = built.reddit._core.requestor
    assert type(requestor).__name__ == "CountingRequestor"
    # offline (every test run is): refused before the cap is even counted
    from ttw_core.offline import Offline

    with pytest.raises(Offline, match="no request to reddit.com"):
        requestor.request("GET", "https://example.invalid/")
    assert built.counter.count == 0
    # the requestor increments the shared counter before delegating to prawcore; at the
    # cap it refuses before any request, so this stays off the network even online
    monkeypatch.delenv("TTW_OFFLINE")
    built.counter.count = 7
    with pytest.raises(RequestCapReached):
        requestor.request("GET", "https://example.invalid/")
    assert built.request_url("thread", CD).endswith(f"/comments/{CD}")
