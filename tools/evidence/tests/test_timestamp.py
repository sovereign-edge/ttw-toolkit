import httpx
import pytest
from click.testing import CliRunner
from ttw_evidence import tsa
from ttw_evidence.cli import main
from ttw_evidence.core import Evidence

from ttw_core import store
from ttw_core.testing import make_fetcher

from .conftest import FIXTURES, NOW, add_capture

TSA_FX = FIXTURES / "tsa"
NONCE = 1234567890  # the nonce make_fixture.py signed
DIGEST = (TSA_FX / "DIGEST").read_text().strip()


def _routes(tsr: bytes | None = None, status: int = 200) -> dict:
    body = tsr if tsr is not None else (TSA_FX / "manifest.sha256.tsr").read_bytes()
    return {
        tsa.DEFAULT_TSA_URL: httpx.Response(
            status, content=body, headers={"content-type": "application/timestamp-reply"}
        ),
        tsa.DEFAULT_CERT_URLS["tsa.crt"]: httpx.Response(
            200, content=(TSA_FX / "tsa.crt").read_bytes()
        ),
        tsa.DEFAULT_CERT_URLS["cacert.pem"]: httpx.Response(
            200, content=(TSA_FX / "cacert.pem").read_bytes()
        ),
    }


@pytest.fixture
def stamped(data_dir):
    """An Evidence whose deterministic 2026-09-24 manifest matches the signed fixture."""
    conn = store.connect(data_dir / "ttw.db")
    routes = _routes()
    ev = Evidence(conn=conn, data_dir=data_dir, now=NOW, fetcher=make_fetcher(routes))
    add_capture(ev, b"alpha", with_warc=False)
    r = ev.manifest("2026-09-24")
    assert r.sha256 == DIGEST, "test data no longer matches the fixture; rerun make_fixture.py"
    yield ev, routes
    conn.close()


@pytest.mark.parametrize("keytype", ["rsa", "ec"])
def test_fixture_token_parses_and_verifies(keytype):
    fx = TSA_FX if keytype == "rsa" else TSA_FX / "ec"
    tsr = (fx / "manifest.sha256.tsr").read_bytes()
    parsed = tsa.parse_response(tsr)
    assert parsed.status == 0 and parsed.status_text == "granted" and parsed.token
    cert = (fx / "tsa.crt").read_bytes()
    when = tsa.verify_token(parsed.token, bytes.fromhex(DIGEST), cert, NONCE)
    assert when.tzinfo is not None and when.year == 2026
    with pytest.raises(ValueError, match="imprint"):
        tsa.verify_token(parsed.token, bytes.fromhex("00" * 32), cert)
    with pytest.raises(ValueError, match="nonce"):
        tsa.verify_token(parsed.token, bytes.fromhex(DIGEST), None, nonce=NONCE + 1)
    # without a certificate the embedded ones are tried (the CA comes first in the chain)
    assert len(tsa.embedded_certificates(parsed.token)) == 2
    assert tsa.verify_token(parsed.token, bytes.fromhex(DIGEST)).year == 2026
    # the wrong signer certificate does not verify
    other = (TSA_FX / ("ec" if keytype == "rsa" else ".") / "tsa.crt").read_bytes()
    with pytest.raises(ValueError, match="signature does not verify"):
        tsa.verify_token(parsed.token, bytes.fromhex(DIGEST), other)


def test_ec_signed_token_through_the_timestamp_command(data_dir):
    fx = TSA_FX / "ec"
    conn = store.connect(data_dir / "ttw.db")
    routes = _routes(tsr=(fx / "manifest.sha256.tsr").read_bytes())
    routes[tsa.DEFAULT_CERT_URLS["tsa.crt"]] = httpx.Response(
        200, content=(fx / "tsa.crt").read_bytes()
    )
    routes[tsa.DEFAULT_CERT_URLS["cacert.pem"]] = httpx.Response(
        200, content=(fx / "cacert.pem").read_bytes()
    )
    ev = Evidence(conn=conn, data_dir=data_dir, now=NOW, fetcher=make_fetcher(routes))
    add_capture(ev, b"alpha", with_warc=False)
    ev.manifest("2026-09-24")
    r = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)[0]
    assert r.verified and r.error is None
    assert [ln.result for ln in ev.verify("2026-09-24") if ln.kind == "timestamp"] == ["ok"]
    conn.close()


def test_verify_marks_a_previously_unverified_token(stamped, data_dir):
    ev, _ = stamped
    r = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)[0]
    ev.conn.execute(
        "UPDATE evidence_timestamps SET verified = 0, error = 'old verifier' WHERE id = ?", (r.id,)
    )
    ev.conn.commit()
    lines = [ln for ln in ev.verify("2026-09-24") if ln.kind == "timestamp"]
    assert lines[0].result == "ok" and "row marked verified" in lines[0].detail
    row = ev.timestamps()[0]
    assert row["verified"] and row["error"] is None


def test_build_request_is_sha256_with_nonce_and_cert_request():
    import rfc3161ng

    req = rfc3161ng.decode_timestamp_request(tsa.build_request(bytes.fromhex(DIGEST), NONCE))
    assert int(req["nonce"]) == NONCE and bool(req["certReq"]) is True
    assert bytes(req["messageImprint"]["hashedMessage"]).hex() == DIGEST
    assert str(req["messageImprint"]["hashAlgorithm"]["algorithm"]) == str(rfc3161ng.id_sha256)


def test_timestamp_stores_token_row_and_certs(stamped, data_dir):
    ev, _ = stamped
    results = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)
    assert len(results) == 1
    r = results[0]
    assert r.method == "rfc3161" and r.verified and r.error is None
    assert r.tsa_url == "https://freetsa.org/tsr"
    assert r.token_path == "manifests/2026-09-24.sha256.tsr"
    assert r.timestamp_utc.startswith("2026-09-24T") and r.timestamp_utc.endswith("Z")
    assert (data_dir / r.token_path).read_bytes() == (TSA_FX / "manifest.sha256.tsr").read_bytes()
    assert (data_dir / "manifests" / "2026-09-24.sha256.tsq").read_bytes() == (
        TSA_FX / "manifest.sha256.tsq"
    ).read_bytes()
    assert (data_dir / "manifests" / "tsa" / "tsa.crt").is_file()
    assert (data_dir / "manifests" / "tsa" / "cacert.pem").is_file()
    rows = ev.timestamps()
    assert len(rows) == 1 and rows[0]["verified"] and rows[0]["date"] == "2026-09-24"
    # idempotent: a verified token is not requested again
    again = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)[0]
    assert again.id == r.id and again.notes == ["already timestamped"]
    assert len(ev.timestamps()) == 1
    # verify reports the token
    lines = {(ln.kind, ln.path): ln for ln in ev.verify("2026-09-24")}
    tok = lines[("timestamp", r.token_path)]
    assert tok.result == "ok" and "freetsa" in tok.detail and "embedded" not in tok.detail
    assert all(ln.result == "ok" for ln in lines.values())


def test_verify_flags_a_token_for_another_manifest(stamped, data_dir):
    ev, _ = stamped
    r = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)[0]
    add_capture(ev, b"beta", at="2026-09-24T18:00:00Z", with_warc=False)
    ev.manifest("2026-09-24")  # supersedes; the token moves with the old manifest
    assert ev.timestamps(r.manifest_id)[0]["token_path"].endswith("Z.tsr")
    # pretend the old token belongs to the new manifest
    new = ev.current_manifest("2026-09-24")
    ev.conn.execute(
        "INSERT INTO evidence_timestamps(manifest_id, method, tsa_url, token_path, verified, created_at) "
        "VALUES (?,?,?,?,1,?)",
        (
            new["id"],
            "rfc3161",
            "https://freetsa.org/tsr",
            ev.timestamps(r.manifest_id)[0]["token_path"],
            "2026-09-24T19:00:00Z",
        ),
    )
    ev.conn.commit()
    lines = [ln for ln in ev.verify("2026-09-24") if ln.kind == "timestamp"]
    assert lines[0].result == "mismatch" and "imprint" in lines[0].detail


def test_timestamp_failures_are_recorded_not_retried(data_dir):
    conn = store.connect(data_dir / "ttw.db")
    routes = _routes(tsr=b"busy", status=503)
    calls = []
    ev = Evidence(conn=conn, data_dir=data_dir, now=NOW, fetcher=make_fetcher(routes))
    add_capture(ev, b"alpha", with_warc=False)
    ev.manifest("2026-09-24")
    r = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)[0]
    assert not r.verified and r.error == "HTTP 503 from TSA" and r.token_path is None
    routes[tsa.DEFAULT_TSA_URL] = httpx.ConnectError("no route")
    r = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)[0]
    assert r.error.startswith("network: ConnectError")
    routes[tsa.DEFAULT_TSA_URL] = httpx.Response(200, content=b"not asn1")
    r = ev.timestamp("2026-09-24", nonce=NONCE, ots=False)[0]
    assert r.error.startswith("unparseable TSA response")
    rows = ev.timestamps()
    assert len(rows) == 3 and all(not row["verified"] and row["error"] for row in rows)
    assert calls == []
    lines = [ln for ln in ev.verify("2026-09-24") if ln.kind == "timestamp"]
    assert [ln.result for ln in lines] == ["missing"] * 3
    conn.close()


def test_timestamp_requires_a_manifest_and_an_unchanged_file(ev, data_dir):
    with pytest.raises(LookupError):
        ev.timestamp("2026-09-24", ots=False)
    add_capture(ev, b"alpha")
    r = ev.manifest("2026-09-24")
    (data_dir / r.path).write_text("edited")
    with pytest.raises(RuntimeError):
        ev.timestamp("2026-09-24", ots=False)


def test_tsa_url_from_environment(monkeypatch):
    assert tsa.tsa_url() == "https://freetsa.org/tsr"
    assert set(tsa.cert_urls()) == {"tsa.crt", "cacert.pem"}
    monkeypatch.setenv("TTW_TSA_URL", "https://tsa.example/tsr")
    assert tsa.tsa_url() == "https://tsa.example/tsr"
    assert tsa.cert_urls() == {}
    monkeypatch.setenv("TTW_TSA_CERT_URL", "https://tsa.example/tsa.crt")
    assert tsa.cert_urls() == {"tsa.crt": "https://tsa.example/tsa.crt"}


def test_cli_timestamp_and_verify(stamped, monkeypatch):
    ev, _ = stamped
    monkeypatch.setattr(tsa, "new_nonce", lambda: NONCE)  # the fixture token carries this nonce
    runner = CliRunner()
    r = runner.invoke(main, ["timestamp", "--date", "2026-09-24", "--no-ots"], obj=ev)
    assert r.exit_code == 0 and "rfc3161: verified 2026-09-24T" in r.output
    r = runner.invoke(main, ["verify", "--date", "2026-09-24"], obj=ev)
    assert r.exit_code == 0 and "ok       timestamp manifests/2026-09-24.sha256.tsr" in r.output
    r = runner.invoke(main, ["timestamps"], obj=ev)
    assert "rfc3161" in r.output and "verified" in r.output
