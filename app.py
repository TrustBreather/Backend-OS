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
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from dotenv import load_dotenv

# Modular Routers
from api.routers import (
    fs, artifacts, jobs, commands,
    catalog, actions, system, public, internal, update
)
from api.routers import computer_use_client
import openai_bridge
import swarm

# Integrity & Auth
import auth_verifier
from api.deps import auth_dep
from core.security import verify_auth_verifier_runtime_integrity as _verify_auth_verifier_runtime_integrity
from core.config import LOCAL_TOKEN, safe_print, OVERFLOW_DIR
from mcp_oauth import (
    OAuthProtocolError,
    authorization_codes as _oauth_codes,
    authorize_request,
    exchange_token,
    oauth_enabled,
    oauth_error_response,
    purge_expired,
    router as mcp_oauth_router,
)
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
_mcp_ingress_manager = None
_mcp_ingress_refresh_task = None
_packaged_electron_started = False
_packaged_scanner_started = False
MCP_INGRESS_STATUS_REFRESH_SECONDS = 15.0


def _new_mcp_ingress_manager():
    from mcp_core.mcp_ingress import McpIngressManager, default_mcp_state_root

    state_root = default_mcp_state_root()
    runtime_root = pathlib.Path(__file__).resolve().parent
    return McpIngressManager(
        state_root,
        runtime_root=runtime_root if getattr(sys, "frozen", False) else state_root,
    )


async def _refresh_mcp_ingress_status_loop() -> None:
    """Refresh the external tunnel state off the request path.

    ``tunnel-client runtimes status`` is intentionally allowed to take longer
    than a dashboard HTTP request. The UI reads ``cached_status()`` instead of
    waiting on this subprocess.
    """
    while True:
        try:
            await asyncio.sleep(MCP_INGRESS_STATUS_REFRESH_SECONDS)
            manager = _mcp_ingress_manager
            if manager is None:
                continue
            try:
                await asyncio.to_thread(manager.status)
            except Exception as exc:
                # ``McpIngressManager.status`` records a redacted error snapshot
                # before re-raising. Keep the monitor alive for recovery.
                logger.warning("MCP ingress background status refresh failed: %s", exc)
        except asyncio.CancelledError:
            raise


async def _start_packaged_electron_when_backend_healthy(config: dict[str, Any]) -> None:
    """Start Electron provider host once BackendOS HTTP health is confirmed.

    Starting Electron while Uvicorn is still binding port 3210 causes Electron's
    initial provider registration to fail with ECONNREFUSED and quarantine the
    worker with start_failed.
    """

    global _packaged_electron_started
    try:
        from backend_os_supervisor import repair_electron, service_status, wait_until

        healthy = await asyncio.to_thread(
            wait_until,
            lambda: service_status(config)["backend"]["health_http"] == 200,
            30.0,
        )
        if not healthy:
            logger.warning("BackendOS did not become healthy within 30s; attempting Electron repair anyway.")
        electron_result = await asyncio.to_thread(repair_electron, config)
        _packaged_electron_started = electron_result.get("action") in {
            "started_missing_host",
            "restarted_quarantined_host",
        }
        logger.info(
            "Packaged Electron provider host ready: action=%s managed_root=%s",
            electron_result.get("action"),
            config.get("electron_root"),
        )
    except Exception as exc:
        logger.error("Failed to start packaged Electron provider host: %s", exc)


async def _start_packaged_services_if_requested() -> None:
    """Start verified bundled sidecars from the packaged server.

    Source launches keep their existing explicit supervisor flow.  The
    one-file production artifact cannot assume system Python or Node exists,
    so its own authenticated server process owns the packaged Scanner and
    Electron starts.
    """

    global _packaged_scanner_started
    if not getattr(sys, "frozen", False):
        return

    from backend_os_supervisor import configured, start_scanner, stop_service

    config = configured()
    try:
        if config["auto_start_scanner"]:
            scanner_result = await asyncio.to_thread(start_scanner, config)
            _packaged_scanner_started = scanner_result.get("action") == "started"
            logger.info(
                "Packaged MCP Scanner ready: action=%s managed_root=%s",
                scanner_result.get("action"),
                config.get("scanner_root"),
            )
        if config["auto_start_electron"]:
            asyncio.create_task(_start_packaged_electron_when_backend_healthy(config))
    except Exception:
        if _packaged_scanner_started:
            await asyncio.to_thread(stop_service, config, "scanner")
            _packaged_scanner_started = False
        raise


async def _stop_packaged_services_if_started() -> None:
    global _packaged_electron_started, _packaged_scanner_started
    source_scanner_owner = (
        not getattr(sys, "frozen", False)
        and os.environ.get("BACKENDOS_SOURCE_SCANNER_OWNER", "").strip() == "1"
    )
    if not _packaged_electron_started and not _packaged_scanner_started and not source_scanner_owner:
        return
    try:
        from backend_os_supervisor import configured, stop_service

        config = configured()
        if _packaged_electron_started:
            await asyncio.to_thread(stop_service, config, "electron")
            logger.info("Packaged Electron provider host stopped with BackendOS.")
        if _packaged_scanner_started:
            await asyncio.to_thread(stop_service, config, "scanner")
            logger.info("Packaged MCP Scanner stopped with BackendOS.")
        if source_scanner_owner:
            await asyncio.to_thread(stop_service, config, "scanner")
            logger.info("Source-owned MCP Scanner stopped with BackendOS.")
    except Exception as exc:
        logger.warning("Failed to stop packaged packaged sidecars: %s", exc)
    finally:
        _packaged_electron_started = False
        _packaged_scanner_started = False

# ---------------------------------------------------------------------------
# Lifespan — replaces deprecated @app.on_event("startup")
# ---------------------------------------------------------------------------

@asynccontextmanager
async def _lifespan(app: FastAPI):
    global _mcp_ingress_manager, _mcp_ingress_refresh_task
    # ---- startup ----
    _startup_integrity_check()

    _startup_optimize_thread_pools()
    _startup_license_check()
    # This is deliberately after license/integrity checks and before yielding
    # the application lifespan: auto-start cannot create a browser host when
    # the packaged trust gate has not passed.
    await _start_packaged_services_if_requested()
    asyncio.create_task(_periodic_license_check())

    try:
        _mcp_ingress_manager = _new_mcp_ingress_manager()
        app.state.mcp_ingress_manager = _mcp_ingress_manager
        try:
            ingress_status = await asyncio.to_thread(_mcp_ingress_manager.start)
            logger.info(
                "MCP ingress startup: provider=%s status=%s ready=%s",
                ingress_status.provider,
                ingress_status.status,
                ingress_status.ready,
            )
        except Exception as exc:
            # MCP ingress is an optional external transport. A failed tunnel
            # must remain visible as degraded state, but must not take the
            # BackendOS API and Electron workers down with it.
            logger.error("MCP ingress startup degraded; BackendOS will continue: %s", exc)

        _mcp_ingress_refresh_task = asyncio.create_task(_refresh_mcp_ingress_status_loop())
    except Exception as exc:
        # Invalid ingress configuration should not make the core HTTP API
        # unavailable. There is no manager to monitor in this case.
        logger.error("MCP ingress initialization degraded; BackendOS will continue: %s", exc)
        _mcp_ingress_manager = None
        app.state.mcp_ingress_manager = None

    try:
        from mcp_oauth import configured_gemini_mcp_tunnel_provider
        from mcp_core.mcp_ingress import TailscaleMcpIngress

        if configured_gemini_mcp_tunnel_provider() == "tailscale":
            gemini_ingress = TailscaleMcpIngress()
            gemini_status = gemini_ingress.status()
            if not gemini_status.ready:
                logger.info("Auto-starting Gemini MCP Tailscale Funnel on startup...")
                await asyncio.to_thread(gemini_ingress.start_background_funnel)
    except Exception as exc:
        logger.warning("Gemini MCP startup auto-start degraded; BackendOS will continue: %s", exc)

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
        await _stop_packaged_services_if_started()
        if _mcp_ingress_refresh_task:
            _mcp_ingress_refresh_task.cancel()
            await asyncio.gather(_mcp_ingress_refresh_task, return_exceptions=True)
            _mcp_ingress_refresh_task = None
        if worker_reaper_task:
            worker_reaper_task.cancel()
            await asyncio.gather(worker_reaper_task, return_exceptions=True)
        if swarm_engine_instance:
            # Drain the ordered persistence writer before the process exits so
            # the last lifecycle mutation is not lost during graceful shutdown.
            await asyncio.to_thread(swarm_engine_instance.stop_state_writer)
        try:
            await openai_bridge.close_bridge_http_clients()
        except Exception as exc:
            logger.warning("Failed to close bridge HTTP clients: %s", exc)
        if _mcp_ingress_manager is not None:
            try:
                ingress_status = await asyncio.to_thread(_mcp_ingress_manager.stop)
                logger.info(
                    "MCP ingress shutdown: provider=%s status=%s",
                    ingress_status.provider,
                    ingress_status.status,
                )
            except Exception as exc:
                logger.warning("Failed to stop BackendOS-owned MCP ingress: %s", exc)
            finally:
                _mcp_ingress_manager = None
                app.state.mcp_ingress_manager = None


app = FastAPI(title="Swarm Engine Modular", version="1.0.0-RC", lifespan=_lifespan)
app.state.mcp_ingress_manager = None


@app.get("/v1/system/mcp-ingress", dependencies=[Depends(auth_dep)])
async def mcp_ingress_status() -> Dict[str, Any]:
    """Return bounded, redacted MCP ingress lifecycle state."""
    manager = _mcp_ingress_manager
    if manager is None:
        from mcp_oauth import configured_chatgpt_mcp_tunnel_provider

        return {
            "provider": configured_chatgpt_mcp_tunnel_provider() or "disabled",
            "status": "starting",
            "ready": False,
            "detail": "MCP ingress manager is not initialized",
            "credentials_configured": False,
            "tunnel_id_configured": False,
            "runtime_key_configured": False,
            "runtime_binary_configured": False,
        }
    status = manager.cached_status()
    return {**status.public_dict(), **manager.configuration_status()}


@app.post("/v1/system/mcp-ingress/configure", dependencies=[Depends(auth_dep)])
async def mcp_ingress_configure(request: Request) -> Dict[str, Any]:
    """Persist BackendOS-owned tunnel credentials and connect the local ingress."""
    global _mcp_ingress_manager
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="MCP ingress setup body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="MCP ingress setup body must be a JSON object")
    tunnel_id = payload.get("tunnel_id")
    runtime_api_key = payload.get("runtime_api_key")
    if not isinstance(tunnel_id, str) or not isinstance(runtime_api_key, str):
        raise HTTPException(status_code=400, detail="Tunnel ID and runtime API key are required strings")
    if len(tunnel_id) > 128 or len(runtime_api_key) > 4096:
        raise HTTPException(status_code=400, detail="MCP ingress setup value exceeds the allowed size")
    manager = _mcp_ingress_manager
    if manager is None:
        try:
            manager = _new_mcp_ingress_manager()
            _mcp_ingress_manager = manager
            request.app.state.mcp_ingress_manager = manager
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"MCP ingress manager could not be initialized: {exc}") from exc
    try:
        configured = await asyncio.to_thread(manager.configure_openai_tunnel, tunnel_id, runtime_api_key)
        from update_tunnel_config import get_setup_dir, update_mcp_tunnel_selection

        persisted = await asyncio.to_thread(
            update_mcp_tunnel_selection,
            get_setup_dir(),
            "chatgpt",
            "openai_tunnel",
        )
        if not persisted:
            return {
                **configured,
                "connected": False,
                "detail": "OpenAI tunnel was configured but the ChatGPT MCP transport selection was not persisted",
            }
        return configured
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error during MCP ingress configure: %s", exc)
        return {
            "provider": "openai_tunnel",
            "status": "error",
            "ready": False,
            "connected": False,
            "detail": f"Failed to configure MCP ingress: {exc}",
        }


@app.post("/v1/system/mcp-ingress/select", dependencies=[Depends(auth_dep)])
async def mcp_ingress_select(request: Request) -> Dict[str, Any]:
    """Select the explicit MCP ingress transport without deleting saved credentials."""
    global _mcp_ingress_manager
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="MCP ingress selection body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="MCP ingress selection body must be a JSON object")
    provider = payload.get("provider")
    if not isinstance(provider, str) or len(provider) > 64:
        raise HTTPException(status_code=400, detail="MCP ingress provider must be a bounded string")
    manager = _mcp_ingress_manager
    if manager is None:
        try:
            manager = _new_mcp_ingress_manager()
            _mcp_ingress_manager = manager
            request.app.state.mcp_ingress_manager = manager
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"MCP ingress manager could not be initialized: {exc}") from exc
    try:
        from update_tunnel_config import get_setup_dir, update_mcp_tunnel_selection

        normalized_provider = provider.strip().lower()
        persisted = await asyncio.to_thread(
            update_mcp_tunnel_selection,
            get_setup_dir(),
            "chatgpt",
            normalized_provider,
        )
        if not persisted:
            return {
                "provider": normalized_provider,
                "status": "error",
                "ready": False,
                "selected": False,
                "detail": "Failed to persist the ChatGPT MCP ingress selection",
            }
        return await asyncio.to_thread(manager.select_provider, normalized_provider)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error during MCP ingress provider selection: %s", exc)
        return {
            "provider": str(provider).strip().lower() or "unknown",
            "status": "error",
            "ready": False,
            "selected": False,
            "detail": f"Failed to select MCP ingress provider: {exc}",
        }


@app.post("/v1/system/mcp-ingress/configure-ngrok", dependencies=[Depends(auth_dep)])
async def mcp_ingress_configure_ngrok(request: Request) -> Dict[str, Any]:
    """Ensure ngrok is running, persist its public origin, then select ngrok ingress."""

    global _mcp_ingress_manager
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="ngrok setup body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="ngrok setup body must be a JSON object")
    public_url = payload.get("public_url", "")
    if not isinstance(public_url, str) or len(public_url) > 2048:
        raise HTTPException(status_code=400, detail="ngrok public URL must be a bounded string")

    from mcp_core.mcp_ingress import NgrokMcpIngress
    from update_tunnel_config import get_setup_dir, update_ngrok_oauth_env

    try:
        origin, background_started = await asyncio.to_thread(
            NgrokMcpIngress.ensure_background_tunnel,
            public_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    setup_dir = get_setup_dir()
    persisted = await asyncio.to_thread(
        update_ngrok_oauth_env,
        origin,
        setup_dir,
    )
    if not persisted:
        return {
            "provider": "ngrok",
            "status": "error",
            "ready": False,
            "configured": False,
            "public_url": origin,
            "background_started": background_started,
            "detail": "Failed to persist ngrok public URL into the BackendOS runtime environment",
        }

    manager = _mcp_ingress_manager
    if manager is None:
        try:
            manager = _new_mcp_ingress_manager()
            _mcp_ingress_manager = manager
            request.app.state.mcp_ingress_manager = manager
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"MCP ingress manager could not be initialized: {exc}") from exc
    try:
        selected = await asyncio.to_thread(manager.select_provider, "ngrok")
    except Exception as exc:
        logger.exception("Unexpected error during ngrok MCP ingress configuration: %s", exc)
        return {
            "provider": "ngrok",
            "status": "error",
            "ready": False,
            "configured": True,
            "public_url": origin,
            "background_started": background_started,
            "detail": f"ngrok URL was saved but ingress selection failed: {exc}",
        }
    return {
        **selected,
        "configured": True,
        "public_url": origin,
        "background_started": background_started,
    }


@app.post("/v1/system/mcp-ingress/verify", dependencies=[Depends(auth_dep)])
async def mcp_ingress_verify() -> Dict[str, Any]:
    """Run an explicit bounded verification for the selected MCP ingress."""
    manager = _mcp_ingress_manager
    if manager is None:
        from mcp_oauth import configured_chatgpt_mcp_tunnel_provider

        return {
            "provider": configured_chatgpt_mcp_tunnel_provider() or "disabled",
            "status": "starting",
            "ready": False,
            "transport_verified": False,
            "detail": "MCP ingress manager is not initialized",
        }
    return await asyncio.to_thread(manager.verify)


@app.get("/v1/system/gemini-mcp", dependencies=[Depends(auth_dep)])
async def gemini_mcp_status() -> Dict[str, Any]:
    """Return the Gemini MCP Tailscale Funnel and OAuth status."""
    from mcp_core.mcp_ingress import TailscaleMcpIngress
    from mcp_oauth import configured_gemini_mcp_tunnel_provider

    selected = configured_gemini_mcp_tunnel_provider() or "disabled"
    enabled = selected == "tailscale"
    ingress = TailscaleMcpIngress()
    status = ingress.status()
    cfg = ingress.configuration_status()
    res = {
        "enabled": enabled,
        **status.public_dict(),
        **cfg,
    }
    res["selected_provider"] = selected
    return res


@app.post("/v1/system/gemini-mcp/enable", dependencies=[Depends(auth_dep)])
async def gemini_mcp_enable(request: Request) -> Dict[str, Any]:
    """Select Gemini's MCP transport and optionally start its Tailscale Funnel."""
    from mcp_core.mcp_ingress import TailscaleMcpIngress
    from update_tunnel_config import get_setup_dir, update_mcp_tunnel_selection

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    enabled = bool(payload.get("enabled", True))
    auto_start = bool(payload.get("auto_start", True))
    selected = "tailscale" if enabled else "disabled"
    persisted = await asyncio.to_thread(
        update_mcp_tunnel_selection,
        get_setup_dir(),
        "gemini",
        selected,
    )
    if not persisted:
        return {
            "enabled": enabled,
            "provider": selected,
            "selected_provider": selected,
            "status": "error",
            "ready": False,
            "background_started": False,
            "start_error": "Gemini MCP tunnel selection could not be persisted",
            "verification": None,
        }

    ingress = TailscaleMcpIngress()
    background_started = False
    start_error = None

    if enabled and auto_start:
        current_status = ingress.status()
        if not current_status.ready:
            try:
                background_started, start_error = await asyncio.to_thread(ingress.start_background_funnel)
            except Exception as exc:
                start_error = str(exc)

    status = ingress.status()
    cfg = ingress.configuration_status()
    verification = None
    if enabled and status.ready:
        try:
            verification = await asyncio.to_thread(ingress.verify_transport, runtime_status=status)
        except Exception as exc:
            verification = {"verified": False, "transport_verified": False, "detail": str(exc)}

    return {
        "enabled": enabled,
        "selected_provider": selected,
        **status.public_dict(),
        **cfg,
        "background_started": background_started,
        "start_error": start_error,
        "verification": verification,
    }


@app.post("/v1/system/gemini-mcp/verify", dependencies=[Depends(auth_dep)])
async def gemini_mcp_verify() -> Dict[str, Any]:
    """Run an explicit bounded verification for Gemini MCP over Tailscale Funnel."""
    from mcp_core.mcp_ingress import TailscaleMcpIngress
    from mcp_oauth import configured_gemini_mcp_tunnel_provider

    selected = configured_gemini_mcp_tunnel_provider() or "disabled"
    if selected != "tailscale":
        return {
            "verified": False,
            "transport_verified": False,
            "observed": False,
            "fatal": False,
            "provider": selected,
            "detail": "Gemini MCP verification requires GEMINI_MCP_TUNNEL_PROVIDER=tailscale",
        }
    ingress = TailscaleMcpIngress()
    status = ingress.status()
    if not status.ready:
        try:
            started, err = await asyncio.to_thread(ingress.start_background_funnel)
            if not started:
                return {
                    "verified": False,
                    "transport_verified": False,
                    "observed": False,
                    "fatal": False,
                    "provider": ingress.provider,
                    "detail": err or "Failed to start Tailscale Funnel",
                }
            status = ingress.status()
        except Exception as exc:
            return {
                "verified": False,
                "transport_verified": False,
                "observed": False,
                "fatal": False,
                "provider": ingress.provider,
                "detail": f"Failed to start Tailscale Funnel: {exc}",
            }
    if not status.ready:
        return {
            "verified": False,
            "transport_verified": False,
            "observed": False,
            "fatal": False,
            "provider": ingress.provider,
            "detail": status.detail or "Tailscale Funnel is not active",
        }
    return await asyncio.to_thread(ingress.verify_transport, runtime_status=status)

class SmartPayloadMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # 0. Limit URI length
        if len(str(request.url)) > 2000:
            return JSONResponse(status_code=414, content={"status": "FAILED", "error_code": "URI_TOO_LONG", "summary": "URI Too Long"})

        content_length = request.headers.get("content-length")
        if (
            request.url.path != "/v1/chat/completions"
            and content_length
            and int(content_length) > 5 * 1024 * 1024
        ):
            return JSONResponse(status_code=413, content={"status": "FAILED", "error_code": "PAYLOAD_TOO_LARGE", "summary": "Payload Too Large"})

        # 1. Skip middleware for specific paths:
        #    - /v1/public/ : served files, not JSON
        #    - /mcp/       : JSON-RPC must never be re-wrapped (breaks MCP protocol)
        #    - /v1/swarm/  : Internal swarm orchestration (Bridge, Workers) expect strict JSON schemas
        #    - /v1/chat/completions : OpenAI streaming, not plain JSON
        #    - /health     : tiny response, no need to intercept
        if (
            request.url.path.startswith("/v1/public/")
            or request.url.path == "/mcp"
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
app.include_router(public.router)
app.include_router(fs.router)

app.include_router(artifacts.router)
app.include_router(computer_use_client.router)
app.include_router(internal.router)
app.include_router(jobs.router)
app.include_router(commands.router)
app.include_router(catalog.router)
app.include_router(actions.router)
app.include_router(system.router)
app.include_router(update.router)
app.include_router(mcp_oauth_router)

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
    
    return JSONResponse(
        status_code=exc.status_code,
        content=content,
        headers=dict(exc.headers or {}),
    )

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
    Fail-closed integrity check for every environment.

    License bypass is intentionally not runtime-configurable. A production
    artifact must not ship a flag that converts an invalid license into a
    successful startup.
    """
    try:
        if getattr(sys, "frozen", False):
            integrity_ok, integrity_message = _verify_auth_verifier_runtime_integrity()
            if not integrity_ok:
                logger.critical(
                    "[FATAL] Runtime integrity failed: %s — aborting startup.",
                    integrity_message,
                )
                sys.stderr.write(
                    f"[FATAL] Runtime integrity failed: {integrity_message}\n"
                )
                sys.exit(1)
        # This is the same signature/expiry/HDID verification as
        # ``check_license()``, but it also primes the fingerprint-bound session
        # lease before the HTTP listener accepts Electron/client traffic. That
        # keeps a blocking trusted-time refresh off the first chat request.
        is_valid, msg = auth_verifier.verify_session(LOCAL_TOKEN)
        if not is_valid:
            logger.critical("[FATAL] Integrity check failed: %s — aborting startup.", msg)
            sys.stderr.write(f"[FATAL] Integrity check failed: {msg}\n")
            sys.exit(1)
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

        # Reuse the same request-bound verifier as startup. On a cache miss it
        # still performs full signature/expiry/HDID validation; on a hit it
        # keeps periodic checks from competing with the Electron hot path.
        return auth_verifier.verify_session(LOCAL_TOKEN)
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
    """Verify license on startup — fail-closed in every environment."""
    global _license_valid
    environment = os.getenv("ENVIRONMENT", "development").lower()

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
        logger.critical("[FATAL] License invalid — aborting startup.")
        sys.exit(1)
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
# OAuth — legacy localhost flow plus opt-in remote MCP OAuth for Gemini
# ---------------------------------------------------------------------------
_OAUTH_CODE_TTL_SEC = 120  # codes are owned by mcp_oauth and expire in 2 minutes
_ALLOWED_CLIENT_IDS = {os.getenv("OAUTH_CLIENT_ID", "mcp-local-client")}
_ALLOWED_REDIRECT_URIS = {
    uri.strip()
    for uri in os.getenv(
        "OAUTH_REDIRECT_URIS",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if uri.strip()
}
_ALLOWED_SCOPES = {"offline_access", "read", "write", "mcp"}


def _oauth_enabled() -> bool:
    # Keep the legacy helper name for existing callers/tests.  Remote MCP
    # OAuth is separately opt-in through ENABLE_MCP_OAUTH.  The legacy
    # ENABLE_LOCAL_OAUTH switch remains the localhost-only compatibility gate.
    return oauth_enabled()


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
    purge_expired()


@app.get("/auth/authorize", include_in_schema=False)
async def oauth_authorize(
    request: Request,
    client_id: str,
    redirect_uri: str,
    response_type: str,
    state: str = "",
    scope: str = "",
    code_challenge: str = "",
    code_challenge_method: str = "",
    nonce: str = "",
    resource: str = "",
):
    """Authorization Code endpoint used by remote MCP and legacy OAuth clients."""
    try:
        return authorize_request(
            request,
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": response_type,
                "state": state,
                "scope": scope,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
                "nonce": nonce,
                "resource": resource,
            },
        )
    except OAuthProtocolError as error:
        raise HTTPException(status_code=error.status_code, detail=error.description) from error


async def _read_oauth_body(request: Request) -> dict:
    """Read OAuth form-urlencoded or JSON without requiring multipart support."""
    content_type = request.headers.get("content-type", "")
    try:
        if "application/json" in content_type:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        raw = await request.body()
        from urllib.parse import parse_qsl

        return dict(parse_qsl(raw.decode("utf-8"), keep_blank_values=True))
    except Exception:
        return {}


@app.post("/auth/authorize/consent", include_in_schema=False)
async def oauth_consent(request: Request):
    """Finish the browser consent step when auto-approval is disabled."""
    body = await _read_oauth_body(request)
    try:
        return authorize_request(request, body, force_approval=True)
    except OAuthProtocolError as error:
        raise HTTPException(status_code=error.status_code, detail=error.description) from error


@app.post("/auth/token", include_in_schema=False)
async def oauth_token(request: Request):
    """Token endpoint for authorization-code and refresh-token grants."""
    body = await _read_oauth_body(request)
    try:
        return exchange_token(body, request.headers, request=request)
    except OAuthProtocolError as error:
        # Do not pass token endpoint errors through the app's canonical error
        # wrapper: OAuth clients require the RFC-style ``error`` field.
        return oauth_error_response(error)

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
