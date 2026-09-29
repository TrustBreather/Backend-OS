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
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.exceptions import RequestValidationError
from dotenv import load_dotenv

# Modular Routers
from api.routers import (
    devices, fs, artifacts, jobs, commands,
    catalog, actions, playbooks, verbs, system, public, internal
)
from api.routers import computer_use_client
import openai_bridge
import swarm

# Integrity & Auth
import auth_verifier
from api.deps import auth_dep
from core.config import LOCAL_TOKEN, safe_print, OVERFLOW_DIR
from utils.ticket_utils import create_public_ticket
from bridge_core.console_ribbon import (
    RuntimeLogFormatter,
    build_uvicorn_log_config,
    print_section_banner,
)


# ---------------------------------------------------------------------------
# Module-level logger (must be before first use)
# ---------------------------------------------------------------------------
_console_handler = logging.StreamHandler()
_console_handler.setFormatter(RuntimeLogFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_console_handler])
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Lifespan — replaces deprecated @app.on_event("startup")
# ---------------------------------------------------------------------------

@asynccontextmanager
async def _lifespan(app: FastAPI):
    # ---- startup ----
    _startup_integrity_check()

    _startup_optimize_thread_pools()
    _startup_license_check()
    asyncio.create_task(_periodic_license_check())

    worker_reaper_task = None
    swarm_engine_instance = None
    try:
        from swarm_engine import run_worker_reaper, swarm_engine as swarm_engine_instance
        worker_reaper_task = asyncio.create_task(run_worker_reaper())
    except Exception as e:
        logger.error(f"Failed to start Swarm worker reaper: {e}")
    
    # Start QA Watchdog Daemon
    try:
        from bridge_core.watchdog import start_qa_watchdog
        asyncio.create_task(start_qa_watchdog())
    except Exception as e:
        logger.error(f"Failed to start QA Watchdog: {e}")
        
    try:
        yield
    finally:
        if worker_reaper_task:
            worker_reaper_task.cancel()
            await asyncio.gather(worker_reaper_task, return_exceptions=True)
        if swarm_engine_instance:
            # Drain the ordered persistence writer before the process exits so
            # the last lifecycle mutation is not lost during graceful shutdown.
            await asyncio.to_thread(swarm_engine_instance.stop_state_writer)


app = FastAPI(title="Swarm Engine Modular", version="1.0.0-RC", lifespan=_lifespan)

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
        #    - /v1/swarm/  : Internal swarm orchestration (Bridge, Workers) expect strict JSON schemas
        #    - /v1/chat/completions : OpenAI streaming, not plain JSON
        #    - /health     : tiny response, no need to intercept
        if (
            request.url.path.startswith("/v1/public/")
            or request.url.path.startswith("/mcp/")
            or request.url.path.startswith("/v1/swarm/")
            or request.url.path in ("/v1/health", "/health", "/v1/chat/completions", "/openapi.json")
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
        logger.info("[SMART PAYLOAD] Intercepted large response: %d bytes", final_size)
        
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
            logger.error("[ERROR] SmartPayloadMiddleware failure: %s", e)
            return JSONResponse(
                content={"status": "FAILED", "summary": f"Middleware error: {e}"},
                status_code=500,
                headers=headers
            )

app.add_middleware(SmartPayloadMiddleware)

# ---------------------------------------------------------------------------
# CORS — env-gated, no wildcard+credentials in production
# ---------------------------------------------------------------------------
_environment = os.getenv("ENVIRONMENT", "development").lower()
_cors_origins_raw = os.getenv("CORS_ALLOWED_ORIGINS", "")
_cors_credentials = os.getenv("CORS_ALLOW_CREDENTIALS", "true").lower() == "true"

if _cors_origins_raw.strip():
    _cors_origins = [o.strip() for o in _cors_origins_raw.split(",") if o.strip()]
else:
    # Default safe origins for local development
    _cors_origins = ["http://localhost:3000", "http://127.0.0.1:3000",
                     "http://localhost:3210", "http://127.0.0.1:3210"]

if "*" in _cors_origins and _cors_credentials and _environment == "production":
    logger.critical(
        "FATAL: Wildcard CORS origins with credentials=true is forbidden in production. "
        "Set CORS_ALLOWED_ORIGINS to specific origins or CORS_ALLOW_CREDENTIALS=false."
    )
    sys.exit(1)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=r"^chrome-extension://.*",
    allow_credentials=_cors_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register Routers
app.include_router(openai_bridge.router)
app.include_router(swarm.router)
app.include_router(devices.router)
app.include_router(public.router)
app.include_router(fs.router)

app.include_router(artifacts.router)
app.include_router(computer_use_client.router)
app.include_router(internal.router)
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
    print_section_banner("Starting Model Context Protocol (MCP) Router")
    logger.info("[OK] MCP SSE Router successfully included.")
except Exception as e:
    logger.exception("Failed to include MCP SSE Router")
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
    logger.error("Unhandled exception: %s", exc, exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "status": "FAILED",
            "summary": "Unhandled server error",
            "error_code": "INTERNAL_ERROR",
            "suggested_next": "retry",
        }
    )

# -------------------------
# Integrity Check (Anti-Tamper)
# -------------------------
def _startup_integrity_check():
    """
    Fail-closed integrity check.
    Production: invalid license aborts startup unconditionally.
    Development: abort unless ALLOW_LICENSE_BYPASS_FOR_DEV=1 is explicitly set.
    """
    environment = os.getenv("ENVIRONMENT", "development").lower()
    allow_bypass = os.getenv("ALLOW_LICENSE_BYPASS_FOR_DEV", "0") == "1"

    try:
        is_valid, msg = auth_verifier.check_license()
        if not is_valid:
            if environment == "production":
                logger.critical(
                    "[FATAL] Integrity check failed in PRODUCTION: %s — aborting startup.", msg
                )
                sys.stderr.write(f"[FATAL] Integrity check failed in production: {msg}\n")
                sys.exit(1)
            elif not allow_bypass:
                logger.error(
                    "[FATAL] Integrity check failed in development: %s — "
                    "set ALLOW_LICENSE_BYPASS_FOR_DEV=1 to bypass.", msg
                )
                sys.stderr.write(
                    f"[FATAL] Integrity check failed: {msg}\n"
                    "Set ALLOW_LICENSE_BYPASS_FOR_DEV=1 to allow dev bypass.\n"
                )
                sys.exit(1)
            else:
                logger.warning(
                    "[WARN] Integrity check failed but dev bypass is active: %s "
                    "(ALLOW_LICENSE_BYPASS_FOR_DEV=1). DO NOT use in production.", msg
                )
    except Exception as exc:
        logger.critical("[FATAL] Integrity check raised exception: %s — aborting.", exc)
        sys.exit(1)





# -------------------------
# License Verification state
# -------------------------
_license_valid = True
_license_last_checked = 0
_license_check_interval = 3600  # Check every hour

def verify_license_runtime() -> Tuple[bool, Optional[str]]:
    """Runtime license verification (called periodically)"""
    try:
        environment = os.getenv("ENVIRONMENT", "development")
        try:
            from anti_debugging import perform_security_checks
            is_secure, security_message = perform_security_checks()
            if not is_secure:
                _logger = logging.getLogger("security")
                _logger.error(f"SECURITY VIOLATION: {security_message}")
                if environment == "production":
                    _logger.critical(f"CRITICAL: Security check failed in production mode.")
                return False, f"Security check failed: {security_message}"
        except ImportError:
            if environment == "production":
                return False, "Anti-debugging module required in production"

        from auth_verifier import check_license
        return check_license()
    except Exception as e:
        return False, f"License verification error: {e}"


def _startup_optimize_thread_pools():
    """Tối ưu Thread Pool để chịu tải 1000+ concurrent requests (giảm nghẽn Timeout)"""
    try:
        import anyio
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = 250
        logger.info("[OK] Increased AnyIO thread limit to 250")
    except Exception as e:
        logger.warning(f"Failed to set anyio thread limit: {e}")

    try:
        loop = asyncio.get_running_loop()
        from concurrent.futures import ThreadPoolExecutor
        loop.set_default_executor(ThreadPoolExecutor(max_workers=250))
        logger.info("[OK] Increased AsyncIO thread limit to 250")
    except Exception as e:
        logger.warning(f"Failed to set asyncio thread limit: {e}")


def _startup_license_check():
    """Verify license on startup — fail-closed in production."""
    global _license_valid
    environment = os.getenv("ENVIRONMENT", "development").lower()
    allow_bypass = os.getenv("ALLOW_LICENSE_BYPASS_FOR_DEV", "0") == "1"

    if environment == "production":
        try:
            from anti_debugging import perform_security_checks
            logger.info("Anti-debugging module loaded successfully in production")
        except ImportError:
            logger.critical(
                "CRITICAL: Anti-debugging module not available in production! Aborting."
            )
            sys.exit(1)

    is_valid, message = verify_license_runtime()
    if not is_valid:
        logger.error("License verification failed on startup: %s", message)
        if environment == "production":
            logger.critical("[FATAL] License invalid in production — aborting startup.")
            sys.exit(1)
        elif not allow_bypass:
            logger.error(
                "[FATAL] License invalid in development — set ALLOW_LICENSE_BYPASS_FOR_DEV=1 to bypass."
            )
            sys.exit(1)
        else:
            logger.warning(
                "[WARN] License invalid but dev bypass active (ALLOW_LICENSE_BYPASS_FOR_DEV=1). "
                "DO NOT use in production."
            )
            logger.warning(
                "[WARN] Dev license bypass active — license_valid=False"
            )
        _license_valid = False
    else:
        _license_valid = True
        logger.info("[OK] Runtime license check passed: %s", message)
        logger.info("License verification passed on startup: %s", message)


async def _periodic_license_check():
    """Background task for periodic license verification"""
    global _license_last_checked, _license_valid
    while True:
        await asyncio.sleep(_license_check_interval)
        is_valid, message = verify_license_runtime()
        if not is_valid:
            logger.error("[ERROR] PERIODIC LICENSE CHECK FAILED: %s", message)
            _license_valid = False
        else:
            _license_valid = True
            _license_last_checked = time.time()


# Middleware to log all requests
@app.middleware("http")
async def log_requests(request: Request, call_next):
    import time
    start_time = time.time()

    # Log request with structured logger — DO NOT log auth header value
    # to prevent accidental token leakage in log files.
    has_auth = "Authorization" in request.headers
    logger.debug(
        "[REQUEST] %s %s auth=%s client=%s",
        request.method,
        request.url.path,
        "present" if has_auth else "absent",
        request.client.host if request.client else "unknown",
    )

    response = await call_next(request)

    process_time = time.time() - start_time
    logger.debug(
        "[RESPONSE] %s %s -> %s (%.3fs)",
        request.method,
        request.url.path,
        response.status_code,
        process_time,
    )

    return response

# Health Check
@app.get("/health", tags=["System"])
async def health():
    return {"status": "OK", "license_valid": _license_valid, "mcp_enabled": MCP_ENABLED}

@app.get("/auth/local_token", tags=["System"])
async def auth_local_token(request: Request):
    client_ip = request.client.host if request.client else ""
    if client_ip not in ["127.0.0.1", "localhost", "::1"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    return {"token": LOCAL_TOKEN}

# ---------------------------------------------------------------------------
# Local OAuth — disabled by default, localhost-only, validated
# ---------------------------------------------------------------------------
import secrets as _secrets_module
import time as _time_module
from typing import Dict as _Dict

# In-memory code store: {code: {client_id, redirect_uri, scope, state, expires_at}}
_oauth_codes: _Dict[str, dict] = {}
_OAUTH_CODE_TTL_SEC = 120  # codes expire in 2 minutes
_ALLOWED_CLIENT_IDS = {os.getenv("OAUTH_CLIENT_ID", "mcp-local-client")}
_ALLOWED_REDIRECT_URIS = set(
    uri.strip()
    for uri in os.getenv("OAUTH_REDIRECT_URIS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if uri.strip()
)
_ALLOWED_SCOPES = {"offline_access", "read", "write"}


def _oauth_enabled() -> bool:
    return os.getenv("ENABLE_LOCAL_OAUTH", "0") == "1"


def _require_local_client(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(
            status_code=403,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "PERMISSION_DENIED",
                "suggested_next": "ask_user",
                "detail": {"reason": "Local OAuth is only available from localhost"},
            },
        )


def _purge_expired_codes() -> None:
    now = _time_module.time()
    expired = [k for k, v in _oauth_codes.items() if v["expires_at"] < now]
    for k in expired:
        _oauth_codes.pop(k, None)


@app.get("/auth/authorize", include_in_schema=False)
async def oauth_authorize(
    request: Request,
    client_id: str,
    redirect_uri: str,
    response_type: str,
    state: str = "",
    scope: str = "",
):
    """Local OAuth authorization endpoint — disabled by default."""
    if not _oauth_enabled():
        raise HTTPException(
            status_code=404,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "PERMISSION_DENIED",
                "suggested_next": "ask_user",
                "detail": {"reason": "Local OAuth is disabled. Set ENABLE_LOCAL_OAUTH=1 to enable."},
            },
        )

    _require_local_client(request)

    # Validate inputs
    if client_id not in _ALLOWED_CLIENT_IDS:
        raise HTTPException(
            status_code=400,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "PERMISSION_DENIED",
                "suggested_next": "ask_user",
                "detail": {"reason": f"Unknown client_id: {client_id}"},
            },
        )

    if redirect_uri not in _ALLOWED_REDIRECT_URIS:
        raise HTTPException(
            status_code=400,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "INVALID_INPUT",
                "suggested_next": "ask_user",
                "detail": {"reason": f"redirect_uri not in allowed list: {redirect_uri}"},
            },
        )

    if response_type != "code":
        raise HTTPException(
            status_code=400,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "INVALID_INPUT",
                "suggested_next": "ask_user",
                "detail": {"reason": f"Unsupported response_type: {response_type}"},
            },
        )

    # Validate requested scopes
    requested_scopes = set(s.strip() for s in scope.split() if s.strip()) if scope else {"offline_access"}
    unknown_scopes = requested_scopes - _ALLOWED_SCOPES
    if unknown_scopes:
        raise HTTPException(
            status_code=400,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "INVALID_INPUT",
                "suggested_next": "ask_user",
                "detail": {"reason": f"Unknown scopes: {unknown_scopes}"},
            },
        )

    # Issue single-use code
    _purge_expired_codes()
    code = _secrets_module.token_urlsafe(32)
    _oauth_codes[code] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(sorted(requested_scopes)),
        "state": state,
        "expires_at": _time_module.time() + _OAUTH_CODE_TTL_SEC,
    }
    logger.info("[OAuth] Issued authorization code for client_id=%s", client_id)
    return RedirectResponse(f"{redirect_uri}?code={code}&state={state}")


@app.post("/auth/token", include_in_schema=False)
async def oauth_token(request: Request):
    """Local OAuth token endpoint — exchanges a single-use code for a token."""
    if not _oauth_enabled():
        raise HTTPException(
            status_code=404,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "PERMISSION_DENIED",
                "suggested_next": "ask_user",
                "detail": {"reason": "Local OAuth is disabled. Set ENABLE_LOCAL_OAUTH=1 to enable."},
            },
        )

    _require_local_client(request)

    # Parse form or JSON body
    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            body = await request.json()
        else:
            form = await request.form()
            body = dict(form)
    except Exception:
        body = {}

    code = body.get("code", "")
    client_id = body.get("client_id", "")
    redirect_uri = body.get("redirect_uri", "")

    _purge_expired_codes()
    entry = _oauth_codes.pop(code, None)  # single-use: remove immediately

    if not entry:
        raise HTTPException(
            status_code=400,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "INVALID_INPUT",
                "suggested_next": "ask_user",
                "detail": {"reason": "Invalid, expired, or already used authorization code."},
            },
        )

    if entry["client_id"] != client_id or entry["redirect_uri"] != redirect_uri:
        raise HTTPException(
            status_code=400,
            detail={
                "status": "FAILED",
                "summary": "OAuth request rejected",
                "error_code": "PERMISSION_DENIED",
                "suggested_next": "ask_user",
                "detail": {"reason": "client_id or redirect_uri mismatch."},
            },
        )

    logger.info("[OAuth] Token issued for client_id=%s scope=%s", client_id, entry["scope"])
    return {
        "access_token": LOCAL_TOKEN,
        "token_type": "bearer",
        "expires_in": 31536000,
        "scope": entry["scope"],
    }

if __name__ == "__main__":
    import uvicorn
    # Log token presence on startup — masked, never log full token
    masked_token_log = LOCAL_TOKEN[:4] + "***" + LOCAL_TOKEN[-4:] if len(LOCAL_TOKEN) > 8 else "***"
    logger.info("SERVER TOKEN LOADED: %s (length=%d)", masked_token_log, len(LOCAL_TOKEN))
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.getenv("PORT", "3210")),
        log_config=build_uvicorn_log_config(),
    )
