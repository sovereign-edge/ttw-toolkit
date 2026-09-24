"""RFC 3161 helpers on top of rfc3161ng: build a request, parse and verify a response.

The HTTP exchange itself goes through ttw_core.fetch.Fetcher.post so the TSA call is
rate limited and recorded like every other request. rfc3161ng's own RemoteTimestamper
is not used because it brings its own HTTP stack (requests) and no capture.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import rfc3161ng
from pyasn1.codec.der import decoder, encoder

from ttw_core.fetch import Fetcher
from ttw_core.timeutil import iso_z, to_utc

DEFAULT_TSA_URL = "https://freetsa.org/tsr"
DEFAULT_CERT_URLS = {
    "tsa.crt": "https://freetsa.org/files/tsa.crt",
    "cacert.pem": "https://freetsa.org/files/cacert.pem",
}
HASHNAME = "sha256"
PKI_STATUS = {
    0: "granted",
    1: "grantedWithMods",
    2: "rejection",
    3: "waiting",
    4: "revocationWarning",
    5: "revocationNotification",
}


def tsa_url() -> str:
    return os.environ.get("TTW_TSA_URL", "").strip() or DEFAULT_TSA_URL


def cert_urls(url: str | None = None) -> dict[str, str]:
    """Certificate files to cache for the TSA. Override with TTW_TSA_CERT_URL (signer cert)."""
    override = os.environ.get("TTW_TSA_CERT_URL", "").strip()
    if override:
        return {"tsa.crt": override}
    if (url or tsa_url()) == DEFAULT_TSA_URL:
        return dict(DEFAULT_CERT_URLS)
    return {}


def new_nonce() -> int:
    return secrets.randbits(63)


def build_request(digest: bytes, nonce: int | None = None) -> bytes:
    """DER TimeStampReq for a SHA-256 digest, asking the TSA to include its certificate."""
    req = rfc3161ng.make_timestamp_request(
        digest=digest, hashname=HASHNAME, include_tsa_certificate=True, nonce=nonce
    )
    return rfc3161ng.encode_timestamp_request(req)


@dataclass
class ParsedResponse:
    status: int
    status_text: str
    token: bytes | None  # DER TimeStampToken, present when granted
    failure: str | None = None


def parse_response(body: bytes) -> ParsedResponse:
    tsr = rfc3161ng.decode_timestamp_response(body)
    status = int(tsr["status"]["status"])
    text = PKI_STATUS.get(status, str(status))
    failure = None
    if status not in (0, 1):
        strings = tsr["status"]["statusString"]
        parts = [str(s) for s in strings] if strings.isValue else []
        info = tsr["status"]["failInfo"]
        if info.isValue:
            parts.append(f"failInfo={info}")
        failure = "; ".join(parts) or text
        return ParsedResponse(status, text, None, failure)
    token = encoder.encode(tsr.time_stamp_token)
    return ParsedResponse(status, text, token)


def token_from_tsr(body: bytes) -> bytes:
    """The DER TimeStampToken inside a stored .tsr (a full TimeStampResp)."""
    parsed = parse_response(body)
    if parsed.token is None:
        raise ValueError(f"response carries no token: {parsed.failure}")
    return parsed.token


def verify_token(
    token: bytes, digest: bytes, certificate: bytes | None = None, nonce: int | None = None
) -> datetime:
    """Check imprint, nonce and signature; return the token's genTime as aware UTC.

    certificate is the TSA signer certificate (PEM or DER). Without it the certificate
    embedded in the token is used, which proves integrity but not who signed.
    """
    if certificate:
        rfc3161ng.check_timestamp(
            token, certificate=certificate, digest=digest, hashname=HASHNAME, nonce=nonce
        )
        return to_utc(rfc3161ng.get_timestamp(token, naive=False))
    # No signer certificate given: try every certificate embedded in the token. rfc3161ng
    # would only try the first, which is the CA when the TSA includes its chain.
    candidates = embedded_certificates(token)
    if not candidates:
        raise ValueError("token carries no certificate and none was given")
    last: Exception | None = None
    for der in candidates:
        try:
            rfc3161ng.check_timestamp(
                token, certificate=der, digest=digest, hashname=HASHNAME, nonce=nonce
            )
            return to_utc(rfc3161ng.get_timestamp(token, naive=False))
        except Exception as exc:  # noqa: BLE001 - try the next certificate
            last = exc
            if isinstance(exc, ValueError):  # imprint or nonce mismatch: no point continuing
                raise
    raise ValueError(f"no embedded certificate verifies the signature: {last}")


def embedded_certificates(token: bytes) -> list[bytes]:
    """DER certificates carried inside a TimeStampToken, in order."""
    tst, _ = decoder.decode(token, asn1Spec=rfc3161ng.TimeStampToken())
    certs = tst.content["certificates"]
    if not certs.isValue:
        return []
    return [encoder.encode(c[0]) for c in certs]


def token_time(token: bytes) -> str:
    return iso_z(to_utc(rfc3161ng.get_timestamp(token, naive=False)))


def ensure_certificates(
    fetcher: Fetcher, cache_dir: Path, url: str | None = None
) -> tuple[Path | None, list[str]]:
    """Cache the TSA certificate files; return (signer cert path or None, notes)."""
    notes: list[str] = []
    cache_dir.mkdir(parents=True, exist_ok=True)
    signer: Path | None = None
    for name, cert_url in cert_urls(url).items():
        path = cache_dir / name
        if not path.is_file():
            result = fetcher.get(cert_url, check_robots=False, retries=0)
            if result.ok and result.body:
                path.write_bytes(result.body)
            else:
                notes.append(f"could not fetch {cert_url}: {result.error or result.status}")
                continue
        if name == "tsa.crt":
            signer = path
    return signer, notes
