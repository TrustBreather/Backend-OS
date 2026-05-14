import os
import sys
from fastapi import HTTPException, Header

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

def auth_dep(authorization: str = Header(default="")):
    verbose_auth = os.getenv("VERBOSE_AUTH", "0") == "1"
    
    if not authorization:
        print("[AUTH FAIL] Missing Authorization header")
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    
    token = authorization[7:].strip()
    
    if token != LOCAL_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")
    
    is_valid, message = auth_verifier.verify_session(token)
    
    if not is_valid:
        print(f"[AUTH FAIL] {message}")
        if verbose_auth:
            token_masked = token[:4] + "***" + token[-4:] if len(token) > 8 else "***"
            print(f"   Received: '{token_masked}'")
        raise HTTPException(status_code=403, detail=f"Authentication Failed: {message}")

    if verbose_auth:
        print("[AUTH SUCCESS] Token validated")
    return True
