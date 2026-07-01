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


async def verify_integrity():
    """
    Silent secondary license check.
    Calls auth_verifier.check_license() which is the canonical public API.
    Aborts the process if license is invalid.
    """
    environment = os.getenv("ENVIRONMENT", "development").lower()
    allow_bypass = os.getenv("ALLOW_LICENSE_BYPASS_FOR_DEV", "0") == "1"

    try:
        is_valid, msg = auth_verifier.check_license()
        if not is_valid:
            if environment == "production" or not allow_bypass:
                sys.stderr.write(f"[FATAL] Integrity check failed: {msg}\n")
                sys.exit(1)
            else:
                logger.warning("[WARN] Integrity check failed (dev bypass active): %s", msg)
    except Exception as exc:  # noqa: BLE001 — broad catch intentional
        sys.stderr.write(f"[FATAL] Integrity check raised exception: {exc}\n")
        sys.exit(1)


def auth_dep(
    request: Request = None,
    authorization: str = Header(default=""),
    token: str = Query(default=""),
):
    verbose_auth = os.getenv("VERBOSE_AUTH", "0") == "1"

    request_obj = request if isinstance(request, Request) else None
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

    if not extracted_token:
        logger.warning("[AUTH FAIL] Missing Authorization header or token query")
        raise HTTPException(status_code=401, detail="Missing Authorization header or token query parameter")

    if extracted_token != LOCAL_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")

    is_valid, message = auth_verifier.verify_session(extracted_token)

    if not is_valid:
        allow_invalid_license = os.getenv("BACKEND_OS_ALLOW_INVALID_LICENSE_AUTH", "0") == "1"
        environment = os.getenv("ENVIRONMENT", "development").lower()
        client_host = request_obj.client.host if request_obj and request_obj.client else ""
        is_local_client = request_obj is None or client_host in {"127.0.0.1", "localhost", "::1"}

        if allow_invalid_license and environment != "production" and is_local_client:
            logger.warning("[AUTH WARN] Local dev/test license bypass enabled: %s", message)
            return True

        logger.warning("[AUTH FAIL] %s", message)
        if verbose_auth:
            # Only log that we received a token — never log the token value itself
            logger.debug("[AUTH VERBOSE] Token present but invalid (length=%d)", len(extracted_token))
        raise HTTPException(status_code=403, detail=f"Authentication Failed: {message}")

    if verbose_auth:
        logger.debug("[AUTH SUCCESS] Token validated")
    return True
