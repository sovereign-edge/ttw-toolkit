"""RFC 3161 helpers on top of rfc3161ng: build a request, parse and verify a response.

The HTTP exchange itself goes through ttw_core.fetch.Fetcher.post so the TSA call is
rate limited and recorded like every other request. rfc3161ng's own RemoteTimestamper
is not used because it brings its own HTTP stack (requests) and no capture.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import rfc3161ng
import rfc3161ng.api
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from pyasn1.codec.der import decoder, encoder
from pyasn1.type import univ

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

    certificate is the TSA signer certificate (PEM or DER). Without it every certificate
    embedded in the token is tried, which proves integrity but not who signed.
    rfc3161ng.check_timestamp is not used: it only handles RSA signatures and freetsa
    signs with an EC key.
    """
    if certificate:
        candidates = [_load_certificate(certificate)]
    else:
        candidates = [x509.load_der_x509_certificate(der) for der in embedded_certificates(token)]
        if not candidates:
            raise ValueError("token carries no certificate and none was given")
    tst, _ = decoder.decode(token, asn1Spec=rfc3161ng.TimeStampToken())
    signature, data, hash_name = _signed_material(tst, digest, nonce)
    hash_cls = getattr(hashes, hash_name.upper())
    last: Exception | None = None
    for cert in candidates:
        pub = cert.public_key()
        try:
            if isinstance(pub, rsa.RSAPublicKey):
                pub.verify(signature, data, padding.PKCS1v15(), hash_cls())
            elif isinstance(pub, ec.EllipticCurvePublicKey):
                pub.verify(signature, data, ec.ECDSA(hash_cls()))
            else:
                raise ValueError(f"unsupported signer key type {type(pub).__name__}")
        except InvalidSignature as exc:
            last = exc
            continue
        return to_utc(rfc3161ng.get_timestamp(token, naive=False))
    raise ValueError(f"signature does not verify with the given or embedded certificate: {last!r}")


def _load_certificate(data: bytes) -> x509.Certificate:
    if b"-----BEGIN CERTIFICATE-----" in data:
        return x509.load_pem_x509_certificate(data)
    return x509.load_der_x509_certificate(data)


def _signed_material(tst, digest: bytes, nonce: int | None) -> tuple[bytes, bytes, str]:
    """Validate the token structure (as rfc3161ng does) and return what was signed.

    Returns (signature bytes, signed data bytes, digest algorithm name).
    """
    imprint = tst.tst_info.message_imprint
    if imprint.hash_algorithm[0] != rfc3161ng.get_hash_oid(HASHNAME):
        raise ValueError("message imprint uses another hash algorithm")
    if bytes(imprint.hashed_message) != digest:
        raise ValueError("Message imprint mismatch")
    if nonce is not None and int(tst.tst_info["nonce"]) != int(nonce):
        raise ValueError("nonce is different or missing")
    signed = tst.content
    if not len(signed["signerInfos"]):
        raise ValueError("No signature")
    if signed["contentInfo"]["contentType"] != rfc3161ng.id_ct_TSTInfo:
        raise ValueError("Signed content type is wrong")
    signer = signed["signerInfos"][0]
    content = bytes(
        decoder.decode(bytes(signed["contentInfo"]["content"]), asn1Spec=univ.OctetString())[0]
    )
    hash_name = rfc3161ng.api.get_hash_from_oid(signer["digestAlgorithm"]["algorithm"])
    attrs = signer["authenticatedAttributes"]
    if len(attrs):
        content_digest = hashlib.new(hash_name, content).digest()
        for attr in attrs:
            if attr[0] == rfc3161ng.api.id_attribute_messageDigest:
                signed_digest = bytes(
                    decoder.decode(bytes(attr[1][0]), asn1Spec=univ.OctetString())[0]
                )
                if signed_digest != content_digest:
                    raise ValueError("Content digest != signed digest")
                attr_set = univ.SetOf()
                for i, x in enumerate(attrs):
                    attr_set.setComponentByPosition(i, x)
                data = encoder.encode(attr_set)
                break
        else:
            raise ValueError("No signed digest")
    else:
        data = content
    return bytes(signer["encryptedDigest"]), data, hash_name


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
