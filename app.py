from __future__ import annotations
import os
import sys
import json
import uuid
import time
import pathlib
import subprocess
import logging
import threading
import asyncio
from typing import Optional, List, Dict, Any, Tuple
from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

# Modular Routers
from api.routers import (
    devices, fs, term, artifacts, ui, jobs, commands,
    catalog, actions, playbooks, verbs, system, public
)
import openai_bridge
import swarm

# Integrity & Auth
import auth_verifier
from api.deps import auth_dep
from core.config import LOCAL_TOKEN, safe_print

app = FastAPI(title="Swarm Engine Modular")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register Routers
app.include_router(openai_bridge.router)
app.include_router(swarm.router)
app.include_router(devices.router)
app.include_router(public.router)
app.include_router(fs.router)
app.include_router(term.router)
app.include_router(artifacts.router)
app.include_router(ui.router)
app.include_router(jobs.router)
app.include_router(commands.router)
app.include_router(catalog.router)
app.include_router(actions.router)
app.include_router(playbooks.router)
app.include_router(verbs.router)
app.include_router(system.router)

# Register MCP SSE router with original try-except block
try:
    import mcp_sse_router
    app.include_router(mcp_sse_router.router)
    print("[OK] MCP SSE Router successfully included.")
except Exception as e:
    print(f"[ERROR] Failed to include MCP SSE Router: {e}")

# -------------------------
# Integrity Check (Anti-Tamper)
# -------------------------
@app.on_event("startup")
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

# -------------------------
# License Verification logic
# -------------------------
_license_valid = True
_license_last_checked = 0

def verify_license_runtime() -> Tuple[bool, Optional[str]]:
    """Runtime license verification (called periodically)"""
    try:
        environment = os.getenv("ENVIRONMENT", "development")
        try:
            from anti_debugging import perform_security_checks
            is_secure, security_message = perform_security_checks()
            if not is_secure:
                logger = logging.getLogger("security")
                logger.error(f"SECURITY VIOLATION: {security_message}")
                if environment == "production":
                    logger.critical(f"CRITICAL: Security check failed in production mode.")
                return False, f"Security check failed: {security_message}"
        except ImportError:
            if environment == "production":
                return False, "Anti-debugging module required in production"
        
        from auth_verifier import check_license
        return check_license()
    except Exception as e:
        return False, f"License verification error: {e}"

@app.on_event("startup")
async def startup_license_check():
    """Verify license on startup"""
    global _license_valid
    is_valid, message = verify_license_runtime()
    if not is_valid:
        safe_print(f"[ERROR] RUNTIME LICENSE CHECK FAILED: {message}")
        print("Server will continue but license verification failed.")
        _license_valid = False
    else:
        _license_valid = True
        safe_print(f"[OK] Runtime license check: {message}")

@app.on_event("startup")
async def start_periodic_license_check():
    """Start background task for periodic license verification"""
    async def periodic_check():
        global _license_last_checked, _license_valid
        while True:
            await asyncio.sleep(3600) # 1 hour
            is_valid, message = verify_license_runtime()
            if not is_valid:
                safe_print(f"[ERROR] PERIODIC LICENSE CHECK FAILED: {message}")
                _license_valid = False
            else:
                _license_valid = True
                _license_last_checked = time.time()
    
    asyncio.create_task(periodic_check())

# Health Check
@app.get("/health")
async def health():
    return {"status": "OK", "license_valid": _license_valid}

if __name__ == "__main__":
    import uvicorn
    # Log token on startup (MASKED FOR SECURITY)
    print("=" * 60)
    masked_token_log = LOCAL_TOKEN[:4] + "***" + LOCAL_TOKEN[-4:] if len(LOCAL_TOKEN) > 8 else "***"
    print(f"SERVER TOKEN LOADED: {masked_token_log}")
    print("=" * 60)
    
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "3210")))
