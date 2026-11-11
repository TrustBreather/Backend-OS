"""Canonical signing primitives for the public BackendOS artifact manifest.

The public manifest is a transport artifact, not a license file.  It proves
which artifact bytes were released by the offline release signer.  The signer
keeps its private Ed25519 key outside this repository; clients only receive a
build-injected public-key ring.
"""

from __future__ import annotations

import base64
import json
from typing import Any, Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519


MANIFEST_FORMAT_V2 = "backendos-artifact-v2"
RELEASE_PROOF_DOMAIN = b"BACKENDOS_RELEASE_MANIFEST_V2\0"


class ManifestProofError(ValueError):
    """Raised when a release-manifest proof cannot be verified."""


def canonical_manifest_bytes(payload: dict[str, Any]) -> bytes:
    """Return the exact unsigned byte sequence covered by ``proof.data``."""
    if not isinstance(payload, dict):
        raise ManifestProofError("manifest payload must be an object")
    unsigned = {key: value for key, value in payload.items() if key != "proof"}
    return RELEASE_PROOF_DOMAIN + json.dumps(
        unsigned,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _load_public_key(pem: str) -> ed25519.Ed25519PublicKey:
    try:
        key = serialization.load_pem_public_key(pem.encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ManifestProofError("invalid public proof key") from exc
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise ManifestProofError("public proof key must be Ed25519")
    return key


def _load_private_key(pem: str) -> ed25519.Ed25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    except (TypeError, ValueError) as exc:
        raise ManifestProofError("invalid private proof key") from exc
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise ManifestProofError("private proof key must be Ed25519")
    return key


def verify_manifest_proof(payload: dict[str, Any], public_keys: Iterable[str]) -> None:
    """Verify a v2 manifest against any trusted embedded public key.

    Key selection is intentionally not published in the manifest.  A small
    client keyring supports rotation without exposing a key identifier as
    release metadata.
    """
    proof = payload.get("proof") if isinstance(payload, dict) else None
    if not isinstance(proof, dict) or set(proof) != {"data"}:
        raise ManifestProofError("manifest proof must contain only data")
    encoded = proof.get("data")
    if not isinstance(encoded, str) or not encoded:
        raise ManifestProofError("manifest proof data is missing")
    try:
        signature = base64.b64decode(encoded, validate=True)
    except (TypeError, ValueError) as exc:
        raise ManifestProofError("manifest proof is not valid base64") from exc
    if len(signature) != 64:
        raise ManifestProofError("manifest proof has an invalid Ed25519 length")

    canonical = canonical_manifest_bytes(payload)
    usable_keys = tuple(key for key in public_keys if isinstance(key, str) and key.strip())
    if not usable_keys:
        raise ManifestProofError("no trusted public release proof key is configured")
    for pem in usable_keys:
        try:
            _load_public_key(pem).verify(signature, canonical)
            return
        except (InvalidSignature, ManifestProofError):
            continue
    raise ManifestProofError("manifest proof did not verify against a trusted key")


def sign_manifest_payload(payload: dict[str, Any], private_key_pem: str) -> dict[str, Any]:
    """Return a copy of a v2 payload with its embedded detached proof."""
    if not isinstance(payload, dict):
        raise ManifestProofError("manifest payload must be an object")
    unsigned = {key: value for key, value in payload.items() if key != "proof"}
    if unsigned.get("format") != MANIFEST_FORMAT_V2:
        raise ManifestProofError("only backendos-artifact-v2 payloads may be signed")
    signature = _load_private_key(private_key_pem).sign(canonical_manifest_bytes(unsigned))
    signed = dict(unsigned)
    signed["proof"] = {"data": base64.b64encode(signature).decode("ascii")}
    return signed
