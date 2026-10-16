import os
import sys
import logging
from fastapi import HTTPException, Header, Query, Request

logger = logging.getLogger("security")

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

import auth_verifier
from core.config import LOCAL_TOKEN
from mcp_oauth import bearer_challenge, mcp_oauth_enabled, validate_mcp_access_token


async def verify_integrity():
    """
    Fail-closed secondary license check.

    This module is part of the production compiled security boundary. There is
    intentionally no runtime environment or bypass flag here: an invalid
    license always aborts the process.
    """
    try:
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

    is_mcp_request = bool(request is not None and getattr(request, "url", None) and request.url.path.startswith("/mcp/"))

    if not extracted_token:
        logger.warning("[AUTH FAIL] Missing Authorization header or token query")
        headers = {"WWW-Authenticate": bearer_challenge(request)} if is_mcp_request and mcp_oauth_enabled() else None
        raise HTTPException(
            status_code=401,
            detail="Missing Authorization header or token query parameter",
            headers=headers,
        )

    # Keep the existing internal token contract for local/legacy clients.  A
    # remote MCP client may instead present an opaque OAuth access token whose
    # scope is restricted to the MCP resource.
    if extracted_token == LOCAL_TOKEN:
        is_valid, message = auth_verifier.verify_session(extracted_token)
    elif is_mcp_request and mcp_oauth_enabled() and validate_mcp_access_token(extracted_token):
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
