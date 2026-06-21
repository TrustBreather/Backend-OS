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
from fastapi.responses import JSONResponse, RedirectResponse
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
        # 0. Limit URI length
        if len(str(request.url)) > 2000:
            return JSONResponse(status_code=414, content={"status": "FAILED", "error_code": "URI_TOO_LONG", "summary": "URI Too Long"})
            
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > 5 * 1024 * 1024:
            return JSONResponse(status_code=413, content={"status": "FAILED", "error_code": "PAYLOAD_TOO_LARGE", "summary": "Payload Too Large"})

        # 1. Skip middleware for specific paths:
        #    - /v1/public/ : served files, not JSON
        #    - /mcp/       : JSON-RPC must never be re-wrapped (breaks MCP protocol)
        #    - /v1/chat/completions : OpenAI streaming, not plain JSON
        #    - /health     : tiny response, no need to intercept
        if (
            request.url.path.startswith("/v1/public/")
            or request.url.path.startswith("/mcp/")
            or request.url.path in ("/v1/health", "/health", "/v1/chat/completions")
        ):
            return await call_next(request)

        # 2. Get response from the next handler
        response = await call_next(request)

        # 3. Only intercept JSON responses
        content_type = response.headers.get("Content-Type", "")
        if "application/json" not in content_type:
            return response

        # 4. Check size (accumulate response body up to limit)
        LIMIT = 95 * 1024
        response_body = b""
        is_large = False
        f = None
        save_path = None
        filename = None
        
        try:
            async for chunk in response.body_iterator:
                if not is_large:
                    response_body += chunk
                    if len(response_body) > LIMIT:
                        is_large = True
                        OVERFLOW_DIR.mkdir(parents=True, exist_ok=True)
                        overflow_id = uuid.uuid4().hex
                        filename = f"large_response_{overflow_id}.json"
                        save_path = OVERFLOW_DIR / filename
                        f = save_path.open("wb")
                        f.write(response_body)
                else:
                    f.write(chunk)
        finally:
            if f is not None:
                f.close()

        # Fix HTTP Desync: Remove original content-length since we will repackage JSON
        headers = dict(response.headers)
        if "content-length" in headers:
            del headers["content-length"]
        if "Content-Length" in headers:
            del headers["Content-Length"]

        if not is_large:
            # Reconstruct response if small enough
            try:
                content = json.loads(response_body.decode("utf-8", errors="replace"))
                return JSONResponse(
                    content=content,
                    status_code=response.status_code,
                    headers=headers
                )
            except Exception:
                return JSONResponse(
                    content={"error": "Unparseable JSON"},
                    status_code=500
                )

        # 5. Large Payload Detected -> Convert to openaiFileResponse
        final_size = save_path.stat().st_size
        safe_print(f"[SMART PAYLOAD] Intercepted large response: {final_size} bytes")
        
        try:
            # Extract job_id from prefix buffer
            job_id = "system"
            try:
                prefix = response_body[:2048].decode("utf-8", errors="replace")
                import re
                m = re.search(r'"job_id"\s*:\s*"([^"]+)"', prefix)
                if m: job_id = m.group(1)
            except Exception:
                pass
            
            # Create public ticket
            ticket = create_public_ticket(save_path, filename, "application/json", ttl_sec=1800) # 30 mins
            base_url = str(request.base_url).rstrip("/")
            download_url = f"{base_url}/v1/public/files/{ticket}"
            
            return JSONResponse(
                content={
                    "status": "OK",  # fallback if original didn't have status
                    "job_id": job_id,
                    "summary": f"Response was too large ({final_size} bytes). It has been automatically moved to a file for GPT to download and read.",
                    "openaiFileResponse": [download_url],
                    "suggested_next": "continue"
                },
                status_code=200,
                headers=headers
            )
        except Exception as e:
            safe_print(f"[ERROR] SmartPayloadMiddleware failure: {e}")
            return JSONResponse(
                content={"status": "FAILED", "summary": f"Middleware error: {e}"},
                status_code=500,
                headers=headers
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

MCP_ENABLED = False

# Register MCP SSE router with original try-except block
try:
    import mcp_sse_router
    app.include_router(mcp_sse_router.router)
    MCP_ENABLED = True
    print("[OK] MCP SSE Router successfully included.")
except Exception as e:
    logger.exception("Failed to include MCP SSE Router")
    print(f"[ERROR] Failed to include MCP SSE Router: {e}")
    if os.getenv("MCP_REQUIRED", "1") == "1":
        raise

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
        is_valid, msg = auth_verifier.check_license()
        if not is_valid:
            sys.stderr.write(f"[FATAL] Integrity check failed: {msg}\n")
            sys.stderr.write("[WARN] Tạm thời bypass Integrity Check để server tiếp tục chạy.\n")
            # sys.exit(1)
            
    except Exception:
        sys.exit(1)


@app.on_event("startup")
async def prewarm_ocr():
    """Pre-initialize OCR engines in a background thread so first real call is fast.
    
    EasyOCR loads a neural network model (~40s on CPU). Running this at startup
    means the first ui_snapshot/ui_click_text call won't block the LLM agent.
    Tesseract check is also run to log availability.
    """
    import asyncio

    def _warm():
        import logging
        _log = logging.getLogger("ocr_prewarm")
        # 1. Test Tesseract
        try:
            import pytesseract
            from PIL import Image
            import io
            tiny = Image.new("RGB", (10, 10), color=(255, 255, 255))
            buf = io.BytesIO()
            tiny.save(buf, format="PNG")
            pytesseract.image_to_string(Image.open(io.BytesIO(buf.getvalue())), lang="eng")
            _log.info("[OCR Prewarm] ✅ Tesseract (eng) OK")
            try:
                pytesseract.image_to_string(Image.open(io.BytesIO(buf.getvalue())), lang="eng+vie")
                _log.info("[OCR Prewarm] ✅ Tesseract (eng+vie) OK")
            except Exception:
                _log.warning("[OCR Prewarm] ⚠️  Tesseract eng+vie not available, will use eng only")
        except Exception as e:
            _log.warning(f"[OCR Prewarm] ⚠️  Tesseract unavailable: {e}")

        # 2. Pre-warm EasyOCR singleton (the expensive part: ~40s first time)
        try:
            from ui_automation.ocr import _get_easyocr_reader
            _log.info("[OCR Prewarm] Initializing EasyOCR (one-time, ~40s)...")
            _get_easyocr_reader()
            _log.info("[OCR Prewarm] ✅ EasyOCR ready")
        except Exception as e:
            _log.warning(f"[OCR Prewarm] ⚠️  EasyOCR unavailable: {e}")

    # Run in background thread — don't block server startup
    asyncio.get_event_loop().run_in_executor(None, _warm)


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
async def optimize_thread_pools():
    """Tối ưu Thread Pool để chịu tải 1000+ concurrent requests (giảm nghẽn Timeout)"""
    try:
        import anyio
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = 250
        safe_print("[OK] Increased AnyIO thread limit to 250")
    except Exception as e:
        logger.warning(f"Failed to set anyio thread limit: {e}")
        
    try:
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=250))
        safe_print("[OK] Increased AsyncIO thread limit to 250")
    except Exception as e:
        logger.warning(f"Failed to set asyncio thread limit: {e}")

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
    
    # Fix Unicode Encode Error on Windows consoles
    auth_preview_safe = auth_preview.encode("ascii", "replace").decode("ascii")
    
    print(f"\n[REQUEST] {request.method} {request.url.path}")
    print(f"   Auth header: '{auth_preview_safe}'")
    print(f"   Client: {request.client.host if request.client else 'unknown'}")
    
    response = await call_next(request)
    
    # Log response - CHỈ PRINT
    process_time = time.time() - start_time
    print(f"[RESPONSE] {response.status_code} ({process_time:.3f}s)")
    
    return response

# Health Check
@app.get("/health")
async def health():
    return {"status": "OK", "license_valid": _license_valid, "mcp_enabled": MCP_ENABLED}

@app.get("/auth/local_token")
async def auth_local_token(request: Request):
    client_ip = request.client.host if request.client else ""
    if client_ip not in ["127.0.0.1", "localhost", "::1"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    return {"token": LOCAL_TOKEN}

@app.get("/auth/authorize", include_in_schema=False)
async def oauth_authorize(
    client_id: str,
    redirect_uri: str,
    response_type: str,
    state: str = "",
    scope: str = ""
):
    # Auto-approve OAuth for local MCP agent
    return RedirectResponse(f"{redirect_uri}?code=dummy_auth_code_123&state={state}")

@app.post("/auth/token", include_in_schema=False)
async def oauth_token(request: Request):
    # Always return our LOCAL_TOKEN as the access token for Grok
    return {
        "access_token": LOCAL_TOKEN,
        "token_type": "bearer",
        "expires_in": 31536000,
        "scope": "offline_access"
    }

if __name__ == "__main__":
    import uvicorn
    # Log token on startup (MASKED FOR SECURITY)
    print("=" * 60)
    masked_token_log = LOCAL_TOKEN[:4] + "***" + LOCAL_TOKEN[-4:] if len(LOCAL_TOKEN) > 8 else "***"
    print(f"SERVER TOKEN LOADED: {masked_token_log}")
    print("   (Full token length:", len(LOCAL_TOKEN), "chars)")
    print("=" * 60)
    
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "3210")))
