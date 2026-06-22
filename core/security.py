import os
import sys
from fastapi import HTTPException, Header, Query, Request

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

import auth_verifier
from core.config import LOCAL_TOKEN, safe_print

async def verify_integrity():
    """
    Silent secondary license check.
    If launcher is bypassed, this will stop the app.
    """
    try:
        key = auth_verifier.get_license_key()
        if not key:
            sys.stderr.write("[FATAL] License key missing.\n")
            sys.exit(1)
            
        if not auth_verifier.verify_license_key(key):
            sys.stderr.write("[FATAL] Integrity check failed.\n")
            sys.exit(1)
            
    except Exception:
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
        # FIX WARN-005: Validate 'Bearer ' prefix explicitly before slicing
        if not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Invalid Authorization format. Use 'Bearer <token>'")
        extracted_token = authorization[7:].strip()
    elif token:
        extracted_token = token.strip()
        
    if not extracted_token:
        print("[AUTH FAIL] Missing Authorization header or token query")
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
            print(f"[AUTH WARN] Local dev/test license bypass enabled: {message}")
            return True

        print(f"[AUTH FAIL] {message}")
        if verbose_auth:
            token_masked = extracted_token[:4] + "***" + extracted_token[-4:] if len(extracted_token) > 8 else "***"
            token_masked_safe = token_masked.encode("ascii", "replace").decode("ascii")
            print(f"   Received: '{token_masked_safe}'")
        raise HTTPException(status_code=403, detail=f"Authentication Failed: {message}")

    if verbose_auth:
        print("[AUTH SUCCESS] Token validated")
    return True
