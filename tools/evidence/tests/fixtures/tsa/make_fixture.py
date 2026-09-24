"""Regenerate the offline RFC 3161 fixture with the openssl CLI (not run by pytest).

Creates a throwaway CA and TSA certificate, builds the deterministic manifest that
test_timestamp.py builds, and signs a timestamp response for its SHA-256 with the
fixed nonce below. Run from the repo root:

    uv run python tools/evidence/tests/fixtures/tsa/make_fixture.py

Needed again only if the manifest format, the toolkit version or the test data change.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
NONCE = 1234567890
TSA_CNF = """
[ req ]
distinguished_name = dn
prompt = no
[ dn ]
CN = ttw-toolkit test TSA
[ tsa_ext ]
extendedKeyUsage = critical,timeStamping
keyUsage = digitalSignature,nonRepudiation
[ ca_ext ]
basicConstraints = critical,CA:true
keyUsage = keyCertSign,cRLSign
[ tsa ]
default_tsa = tsa_config1
[ tsa_config1 ]
dir = {dir}
serial = $dir/serial
signer_cert = $dir/tsa.crt
certs = $dir/cacert.pem
signer_key = $dir/tsa.key
signer_digest = sha256
default_policy = 1.3.6.1.4.1.99999.1
other_policies = 1.3.6.1.4.1.99999.2
digests = sha256, sha512
accuracy = secs:1, millisecs:0, microsecs:0
ordering = no
tsa_name = yes
ess_cert_id_chain = no
ess_cert_id_alg = sha256
"""


def manifest_digest() -> str:
    """Build the exact manifest test_timestamp.py builds and return its SHA-256."""
    sys.path.insert(0, str(HERE.parents[1]))
    from conftest import NOW, add_capture  # type: ignore[import-not-found]
    from ttw_evidence.core import Evidence

    from ttw_core import store

    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        data_dir.mkdir()
        conn = store.connect(data_dir / "ttw.db")
        ev = Evidence(conn=conn, data_dir=data_dir, now=NOW)
        add_capture(ev, b"alpha", with_warc=False)
        r = ev.manifest("2026-09-24")
        text = (data_dir / r.path).read_bytes()
        (HERE / "manifest.sha256").write_bytes(text)
        return hashlib.sha256(text).hexdigest()


def sh(*args: str, cwd: Path) -> None:
    subprocess.run(list(args), cwd=cwd, check=True, capture_output=True)


def build(digest: str, out_dir: Path, key: str) -> None:
    """key is an openssl -newkey argument: rsa:2048, or ec -pkeyopt ec_paramgen_curve:P-256."""
    out_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "tsa.cnf").write_text(TSA_CNF.format(dir=str(work)))
        (work / "serial").write_text("01\n")
        cnf = str(work / "tsa.cnf")
        newkey = key.split()
        sh(
            "openssl",
            "req",
            "-x509",
            "-newkey",
            *newkey,
            "-nodes",
            "-keyout",
            "ca.key",
            "-out",
            "cacert.pem",
            "-days",
            "3650",
            "-subj",
            "/CN=ttw-toolkit test CA",
            "-config",
            cnf,
            "-extensions",
            "ca_ext",
            cwd=work,
        )
        sh(
            "openssl",
            "req",
            "-newkey",
            *newkey,
            "-nodes",
            "-keyout",
            "tsa.key",
            "-out",
            "tsa.csr",
            "-config",
            cnf,
            cwd=work,
        )
        sh(
            "openssl",
            "x509",
            "-req",
            "-in",
            "tsa.csr",
            "-CA",
            "cacert.pem",
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-out",
            "tsa.crt",
            "-days",
            "3650",
            "-extfile",
            cnf,
            "-extensions",
            "tsa_ext",
            cwd=work,
        )
        from ttw_evidence import tsa

        # the query is built exactly as ttw-evidence builds it (sha256, nonce, certReq)
        (work / "manifest.sha256.tsq").write_bytes(tsa.build_request(bytes.fromhex(digest), NONCE))
        sh(
            "openssl",
            "ts",
            "-reply",
            "-queryfile",
            "manifest.sha256.tsq",
            "-config",
            cnf,
            "-out",
            "manifest.sha256.tsr",
            cwd=work,
        )
        for name in ("cacert.pem", "tsa.crt", "manifest.sha256.tsq", "manifest.sha256.tsr"):
            (out_dir / name).write_bytes((work / name).read_bytes())


def main() -> None:
    digest = manifest_digest()
    build(digest, HERE, "rsa:2048")
    build(digest, HERE / "ec", "ec -pkeyopt ec_paramgen_curve:P-256")  # freetsa signs with EC
    (HERE / "DIGEST").write_text(digest + "\n")
    print("fixtures written for manifest sha256", digest)


if __name__ == "__main__":
    main()
