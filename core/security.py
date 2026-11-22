import os
import sys
import logging
import hashlib
from fastapi import HTTPException, Header, Query, Request

logger = logging.getLogger("security")

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

import auth_verifier
from core.config import LOCAL_TOKEN
from mcp_oauth import bearer_challenge, mcp_oauth_enabled, protected_resource_metadata, validate_mcp_access_token


# These references are captured while the compiled security boundary is being
# initialized.  In the packaged build, a later replacement of the verifier
# module, trust anchor, or security-critical callable is a tamper signal.  This
# is deliberately a detection/fail-closed layer, not a claim that a privileged
# administrator cannot replace the entire executable before startup.
_AUTH_VERIFIER_MODULE = auth_verifier
_AUTH_VERIFIER_ORIGIN = getattr(auth_verifier, "__file__", None)
_AUTH_VERIFIER_FUNCTIONS = {
    name: getattr(auth_verifier, name)
    for name in (
        "check_license",
        "verify_license_file",
        "verify_session",
        "load_public_key",
        "verify_signature",
        "read_license_file",
        "get_trusted_time",
        "generate_hdid",
    )
}
_AUTH_TRUST_ANCHOR_DIGEST = hashlib.sha256(
    auth_verifier.PUBLIC_KEY_PEM.encode("utf-8")
).digest()


def verify_auth_verifier_runtime_integrity() -> tuple[bool, str]:
    """Detect post-import mutation of the license verifier in a packaged build."""
    if sys.modules.get("auth_verifier") is not _AUTH_VERIFIER_MODULE:
        return False, "auth_verifier module identity changed"

    if getattr(auth_verifier, "__file__", None) != _AUTH_VERIFIER_ORIGIN:
        return False, "auth_verifier module origin changed"

    trust_anchor = getattr(auth_verifier, "PUBLIC_KEY_PEM", None)
    if not isinstance(trust_anchor, str):
        return False, "license trust anchor type changed"
    if hashlib.sha256(trust_anchor.encode("utf-8")).digest() != _AUTH_TRUST_ANCHOR_DIGEST:
        return False, "license trust anchor changed"

    for name, original in _AUTH_VERIFIER_FUNCTIONS.items():
        if getattr(auth_verifier, name, None) is not original:
            return False, f"auth_verifier callable changed: {name}"

    return True, "auth_verifier runtime integrity verified"


_RUNTIME_INTEGRITY_CHECK = verify_auth_verifier_runtime_integrity


async def verify_integrity():
    """
    Fail-closed secondary license check.

    This module is part of the production compiled security boundary. There is
    intentionally no runtime environment or bypass flag here: an invalid
    license always aborts the process.
    """
    try:
        if getattr(sys, "frozen", False):
            integrity_ok, integrity_message = _RUNTIME_INTEGRITY_CHECK()
            if not integrity_ok:
                sys.stderr.write(f"[FATAL] Runtime integrity failed: {integrity_message}\n")
                sys.exit(1)
        is_valid, msg = auth_verifier.check_license()
        if not is_valid:
            sys.stderr.write(f"[FATAL] Integrity check failed: {msg}\n")
            sys.exit(1)
    except Exception as exc:  # noqa: BLE001 — broad catch intentional
        sys.stderr.write(f"[FATAL] Integrity check raised exception: {exc}\n")
        sys.exit(1)


def auth_dep(
    request: Request = None,
    authorization: str = Header(default=""),
    token: str = Query(default=""),
):
    verbose_auth = os.getenv("VERBOSE_AUTH", "0") == "1"

    if isinstance(request, str):
        authorization = request
    if not isinstance(authorization, str):
        authorization = ""
    if not isinstance(token, str):
        token = ""

    extracted_token = None
    if authorization:
        # Validate 'Bearer ' prefix explicitly before slicing
        if not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Invalid Authorization format. Use 'Bearer <token>'")
        extracted_token = authorization[7:].strip()
    elif token:
        extracted_token = token.strip()

    is_mcp_request = bool(request is not None and getattr(request, "url", None) and (request.url.path == "/mcp" or request.url.path.startswith("/mcp/")))

    if not extracted_token:
        logger.warning("[AUTH FAIL] Missing Authorization header or token query")
        headers = {"WWW-Authenticate": bearer_challenge(request)} if is_mcp_request and mcp_oauth_enabled() else None
        raise HTTPException(
            status_code=401,
            detail="Missing Authorization header or token query parameter",
            headers=headers,
        )

    if getattr(sys, "frozen", False):
        integrity_ok, integrity_message = _RUNTIME_INTEGRITY_CHECK()
        if not integrity_ok:
            logger.critical("[AUTH BLOCKED] Runtime integrity failed: %s", integrity_message)
            raise HTTPException(status_code=503, detail="Security integrity check failed")

    # Keep the existing internal token contract for local/legacy clients.  A
    # remote MCP client may instead present an opaque OAuth access token whose
    # scope is restricted to the MCP resource.
    if extracted_token == LOCAL_TOKEN:
        is_valid, message = auth_verifier.verify_session(extracted_token)
    elif (
        is_mcp_request
        and mcp_oauth_enabled()
        and validate_mcp_access_token(
            extracted_token,
            resource=protected_resource_metadata(request)["resource"],
        )
    ):
        if verbose_auth:
            logger.debug("[AUTH SUCCESS] MCP OAuth token validated")
        return True
    else:
        headers = {"WWW-Authenticate": bearer_challenge(request)} if is_mcp_request and mcp_oauth_enabled() else None
        raise HTTPException(status_code=401, detail="Invalid token", headers=headers)

    if not is_valid:
        logger.warning("[AUTH FAIL] %s", message)
        if verbose_auth:
            # Only log that we received a token — never log the token value itself
            logger.debug("[AUTH VERBOSE] Token present but invalid (length=%d)", len(extracted_token))
        headers = {"WWW-Authenticate": bearer_challenge(request)} if is_mcp_request and mcp_oauth_enabled() else None
        raise HTTPException(status_code=403, detail=f"Authentication Failed: {message}", headers=headers)

    if verbose_auth:
        logger.debug("[AUTH SUCCESS] Token validated")
    return True
