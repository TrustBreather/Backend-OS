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
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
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
from core.config import LOCAL_TOKEN, safe_print, OVERFLOW_DIR
from utils.ticket_utils import create_public_ticket

app = FastAPI(title="Swarm Engine Modular")

class SmartPayloadMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # 1. Skip middleware for specific paths (public files, health, etc.)
        if request.url.path.startswith("/v1/public/") or request.url.path in ("/v1/health", "/health"):
            return await call_next(request)

        # 2. Get response from the next handler
        response = await call_next(request)

        # 3. Only intercept JSON responses
        content_type = response.headers.get("Content-Type", "")
        if "application/json" not in content_type:
            return response

        # 4. Check size (accumulate response body)
        response_body = b""
        async for chunk in response.body_iterator:
            response_body += chunk

        # Threshold: 95 KB (safety buffer for 100 KB limit)
        LIMIT = 95 * 1024
        if len(response_body) <= LIMIT:
            # Reconstruct response if small enough
            return JSONResponse(
                content=json.loads(response_body.decode("utf-8", errors="replace")),
                status_code=response.status_code,
                headers=dict(response.headers)
            )

        # 5. Large Payload Detected -> Convert to openaiFileResponse
        safe_print(f"[SMART PAYLOAD] Intercepted large response: {len(response_body)} bytes")
        
        try:
            # Parse original body to extract metadata if possible
            original_data = json.loads(response_body.decode("utf-8", errors="replace"))
            job_id = original_data.get("job_id", "system")
            
            # Save to overflow cache
            OVERFLOW_DIR.mkdir(parents=True, exist_ok=True)
            overflow_id = uuid.uuid4().hex
            filename = f"large_response_{overflow_id}.json"
            save_path = OVERFLOW_DIR / filename
            save_path.write_bytes(response_body)
            
            # Create public ticket
            ticket = create_public_ticket(save_path, filename, "application/json", ttl_sec=1800) # 30 mins
            base_url = str(request.base_url).rstrip("/")
            download_url = f"{base_url}/v1/public/files/{ticket}"
            
            # Return openaiFileResponse structure
            return JSONResponse(
                content={
                    "status": original_data.get("status", "OK"),
                    "job_id": job_id,
                    "summary": f"Response was too large ({len(response_body)} bytes). It has been automatically moved to a file for GPT to download and read.",
                    "openaiFileResponse": [download_url],
                    "suggested_next": "continue"
                },
                status_code=200
            )
        except Exception as e:
            safe_print(f"[ERROR] SmartPayloadMiddleware failure: {e}")
            # If everything fails, return the original response (better than breaking)
            return JSONResponse(
                content=json.loads(response_body.decode("utf-8", errors="replace")),
                status_code=response.status_code,
                headers=dict(response.headers)
            )

app.add_middleware(SmartPayloadMiddleware)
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
# Global Exception Handlers
# -------------------------
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """P0: Global error contract - HTTPException handler with full contract"""
    error_code = "UNKNOWN"
    suggested_next = "retry"
    
    if exc.status_code == 404:
        if "Job not found" in str(exc.detail) or ("job" in str(exc.detail).lower() and "not found" in str(exc.detail).lower()):
            error_code = "JOB_NOT_FOUND"
            suggested_next = "ask_user"
        elif "not found" in str(exc.detail).lower():
            error_code = "FILE_NOT_FOUND"
            suggested_next = "ask_user"
        else:
            error_code = "UNKNOWN"
            suggested_next = "ask_user"
    elif exc.status_code == 403:
        error_code = "PERMISSION_DENIED"
        suggested_next = "ask_user"
    elif exc.status_code == 401:
        error_code = "PERMISSION_DENIED"
        suggested_next = "ask_user"
    elif exc.status_code == 400:
        error_code = "INVALID_INPUT"
        suggested_next = "change_command"
    elif exc.status_code == 500:
        error_code = "UNKNOWN"
        suggested_next = "retry"
    
    detail_str = str(exc.detail)
    summary = detail_str if len(detail_str) < 200 else detail_str[:197] + "..."
    
    content = {
        "status": "FAILED",
        "summary": summary,
        "detail": detail_str,
        "error_code": error_code,
        "suggested_next": suggested_next
    }
    
    return JSONResponse(status_code=exc.status_code, content=content)

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Handle Pydantic validation errors with consistent contract"""
    return JSONResponse(
        status_code=422,
        content={
            "status": "FAILED",
            "summary": "Request validation failed",
            "error_code": "INVALID_INPUT",
            "suggested_next": "change_command",
            "detail": exc.errors(),
        }
    )

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Handle unhandled exceptions with consistent contract"""
    try:
        logger.error(f"Unhandled exception: {exc}", exc_info=True)
    except:
        pass
    return JSONResponse(
        status_code=500,
        content={
            "status": "FAILED",
            "summary": "Unhandled server error",
            "error_code": "UNKNOWN",
            "suggested_next": "retry",
        }
    )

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
_license_check_interval = 3600  # Check every hour
logger = logging.getLogger(__name__)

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
    environment = os.getenv("ENVIRONMENT", "development")
    
    # Verify anti-debugging integration in production
    if environment == "production":
        try:
            from anti_debugging import perform_security_checks
            logger.info("Anti-debugging module loaded successfully in production")
        except ImportError:
            logger.critical("CRITICAL: Anti-debugging module not available in production! Application startup may be compromised.")
            safe_print("[ERROR] CRITICAL: Anti-debugging module required in production but not found!")
            # In production, we should fail startup if security module is missing
            # But for now, log and continue (can be made stricter later)
            
    is_valid, message = verify_license_runtime()
    if not is_valid:
        safe_print(f"[ERROR] RUNTIME LICENSE CHECK FAILED: {message}")
        logger.error(f"License verification failed on startup: {message}")
        print("Server will continue but license verification failed.")
        _license_valid = False
    else:
        _license_valid = True
        safe_print(f"[OK] Runtime license check: {message}")
        logger.info(f"License verification passed on startup: {message}")

@app.on_event("startup")
async def start_periodic_license_check():
    """Start background task for periodic license verification"""
    async def periodic_check():
        global _license_last_checked, _license_valid
        while True:
            await asyncio.sleep(_license_check_interval)
            is_valid, message = verify_license_runtime()
            if not is_valid:
                safe_print(f"[ERROR] PERIODIC LICENSE CHECK FAILED: {message}")
                _license_valid = False
            else:
                _license_valid = True
                _license_last_checked = time.time()
    
    asyncio.create_task(periodic_check())

# Middleware to log all requests
@app.middleware("http")
async def log_requests(request: Request, call_next):
    import time
    start_time = time.time()
    
    # Log request - CHỈ PRINT, KHÔNG GỌI append_event() để tránh blocking
    auth_header = request.headers.get("Authorization", "NOT_PROVIDED")
    auth_preview = auth_header[:50] + "..." if len(auth_header) > 50 else auth_header
    print(f"\n[REQUEST] {request.method} {request.url.path}")
    print(f"   Auth header: '{auth_preview}'")
    print(f"   Client: {request.client.host if request.client else 'unknown'}")
    
    response = await call_next(request)
    
    # Log response - CHỈ PRINT
    process_time = time.time() - start_time
    print(f"[RESPONSE] {response.status_code} ({process_time:.3f}s)")
    
    return response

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
    print("   (Full token length:", len(LOCAL_TOKEN), "chars)")
    print("=" * 60)
    
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "3210")))
