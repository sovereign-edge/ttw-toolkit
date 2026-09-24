import json
from datetime import timedelta

from ttw_bsky import xrpc

from ttw_core.testing import json_response

from .conftest import ALICE_POST, BC_POST, CMP_POST, NOW, fx, html_403, make_monitor, url

LATER = NOW + timedelta(hours=6)


def _get_posts_url(uris, base=xrpc.PUBLIC_APPVIEW):
    return url(xrpc.GET_POSTS, {"uris": uris}, base)


def _stored_uris(mon):
    return [r[0] for r in mon.conn.execute("SELECT uri FROM bsky_posts ORDER BY created_at")]


def test_snapshot_adds_rows_without_altering_old_ones(watched, routes, data_dir):
    watched.pull("ship-story", since_seconds=7 * 86400)
    before = watched.conn.execute("SELECT * FROM bsky_engagement ORDER BY id").fetchall()
    assert len(before) == 5
    uris = _stored_uris(watched)
    routes[_get_posts_url(uris)] = json_response(fx("get_posts_later.json"))
    later = make_monitor(data_dir, routes, now=LATER)
    assert later.snapshot(days=7) == 3
    after = watched.conn.execute("SELECT * FROM bsky_engagement ORDER BY id").fetchall()
    assert [tuple(r) for r in after[:5]] == [tuple(r) for r in before]
    new = {r["uri"]: r for r in after[5:]}
    assert set(new) == {BC_POST, ALICE_POST, CMP_POST}
    assert (new[BC_POST]["likes"], new[BC_POST]["reposts"]) == (190, 70)
    assert new[BC_POST]["snapshot_at"] == "2026-09-23T18:00:00Z"
    cap = watched.conn.execute(
        "SELECT * FROM captures WHERE id = ?", (new[BC_POST]["capture_id"],)
    ).fetchone()
    assert cap["note"] == "getPosts snapshot batch 1" and cap["status"] == 200
    # running the snapshot again at the same time is a no-op
    assert later.snapshot(days=7) == 0
    assert watched.conn.execute("SELECT COUNT(*) FROM bsky_engagement").fetchone()[0] == 8


def test_snapshot_batches_by_25_and_skips_old_posts(data_dir, routes):
    mon = make_monitor(data_dir, routes)
    base = json.loads(fx("search_ai_chinese_ship.json"))["posts"][0]
    views = []
    for i in range(30):
        v = json.loads(json.dumps(base))
        v["uri"] = f"at://did:plc:sb54dpdfefflykmf5bcfvr7t/app.bsky.feed.post/3mwbatch{i:02d}"
        v["record"]["createdAt"] = "2026-09-20T00:00:00.000Z"
        views.append(v)
    old = json.loads(json.dumps(base))
    old["uri"] = "at://did:plc:sb54dpdfefflykmf5bcfvr7t/app.bsky.feed.post/3mwold"
    old["record"]["createdAt"] = "2026-08-01T00:00:00.000Z"
    for v in views + [old]:
        mon._store_post(v, None, "2026-09-23T11:00:00Z")
    mon.conn.commit()
    uris = [v["uri"] for v in views]
    routes[_get_posts_url(uris[:25])] = json_response(json.dumps({"posts": views[:25]}))
    routes[_get_posts_url(uris[25:])] = json_response(json.dumps({"posts": views[25:]}))
    assert mon.snapshot(days=7) == 30
    notes = [r[0] for r in mon.conn.execute("SELECT note FROM captures ORDER BY id")]
    assert notes == ["getPosts snapshot batch 1", "getPosts snapshot batch 2"]


def test_snapshot_reports_refusal_and_continues(watched, routes):
    watched.pull("ship-story", since_seconds=7 * 86400)
    uris = _stored_uris(watched)
    routes[_get_posts_url(uris)] = html_403()
    routes[_get_posts_url(uris, base=xrpc.FALLBACK_APPVIEW)] = html_403()
    assert watched.snapshot(days=7) == 0
    assert len(watched.last_errors) == 1 and "403" in watched.last_errors[0]
