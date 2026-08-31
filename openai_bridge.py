import json
import logging
import re
import uuid
import os
import time
import asyncio
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime

import httpx
from fastapi import APIRouter, Request, HTTPException, Header, Depends
from fastapi.responses import JSONResponse, StreamingResponse

from dotenv import load_dotenv

# Enable Windows VT100 ANSI processing for console colors
if os.name == 'nt':
    os.system('')

load_dotenv()


from bridge_core.logger import logger, log_to_file, colorize_json_for_log
from bridge_core.settings_manager import get_bridge_settings, save_bridge_settings
from bridge_core.prompt_formatter import build_initial_system_prompt, build_tool_guidance
from bridge_core.parsers import parse_grammar_to_json, repair_json, apply_prompt_shield
from bridge_core.utils import get_tool_signature, add_line_numbers, clean_user_message, extract_sender_info, extract_fallback_model_from_plugin, validate_safe_url
from bridge_core.auth import get_base_url, get_app_token, verify_bridge_auth

# Session Hijacking State: Maps Hub tab ID -> (active Worker tab ID, job_id)
hijacked_sessions: Dict[int, Tuple[int, str]] = {}

router = APIRouter()

from pydantic import BaseModel
class ProviderCookiesPayload(BaseModel):
    provider_id: str
    cookies: list
    
@router.post("/v1/bridge_settings/provider_cookies", tags=["OpenAI Bridge"])
async def save_provider_cookies(payload: ProviderCookiesPayload, request: Request):
    """Save provider cookies uploaded from the extension dashboard.
    Looks up the provider plugin's data_dir from bridge_settings to determine where to write."""
    try:
        import pathlib
        bridge_settings = get_bridge_settings()
        
        # Find the matching provider plugin
        target_plugin = None
        for plugin in bridge_settings.get("plugins", []):
            if plugin.get("type") == "provider" and plugin.get("id") == payload.provider_id:
                target_plugin = plugin
                break
        
        if not target_plugin:
            raise HTTPException(status_code=404, detail=f"Provider plugin '{payload.provider_id}' not found in loaded plugins.")
        
        # Resolve data_dir from plugin manifest
        plugin_data_dir = target_plugin.get("provider", {}).get("data_dir")
        if not plugin_data_dir:
            raise HTTPException(status_code=400, detail=f"Provider plugin '{payload.provider_id}' does not declare a 'data_dir' in its manifest.")
        
        data_dir = pathlib.Path(plugin_data_dir).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        session_file = data_dir / "session.json"
        
        # Cookie-Editor often exports an array of cookies.
        # Playwright storageState expects {"cookies": [...]}
        sanitized_cookies = []
        for cookie in payload.cookies:
            # Playwright sameSite must be "Strict", "Lax", or "None". If null/invalid, remove it or set to None.
            same_site = cookie.get("sameSite")
            if not same_site or str(same_site).capitalize() not in ["Strict", "Lax", "None"]:
                cookie.pop("sameSite", None)
            else:
                cookie["sameSite"] = str(same_site).capitalize()
            sanitized_cookies.append(cookie)
            
        session_data = {"cookies": sanitized_cookies}
        session_file.write_text(json.dumps(session_data, indent=2), encoding='utf-8')

        plugin_label = target_plugin.get("provider", {}).get("label", payload.provider_id)
        log_to_file(f"[Bridge] Saved provider cookies for {plugin_label} to {session_file}")
        return {"status": "success", "message": f"Cookies saved for {plugin_label}."}
    except HTTPException:
        raise
    except Exception as e:
        log_to_file(f"[Bridge] Error saving provider cookies: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# Tự động tìm Tab ID (Fallback nếu không tìm thấy tab 'hub')
# Giữ giống server.js
cached_tab_id = None

# Nhớ các tab đã được gửi System Prompt
initiated_tabs = set()
tab_tool_signatures: Dict[int, str] = {}
# Nhớ các tab đã được inject "2nd turn" backend system prompt (chỉ inject 1 lần/tab)
second_turn_injected_tabs: set = set()
# Nhớ các job đã hoàn thành để tránh lặp lại logic kết thúc
finished_job_ids = set()
BRIDGE_WORKER_ROLE = "backend-os-browser"


async def _provision_new_tab(
    client: httpx.AsyncClient,
    role: str = BRIDGE_WORKER_ROLE,
    enable_stream_sync: bool = False,
    provider: Optional[str] = None,
) -> Optional[int]:
    """Auto-provision: gọi /swarm/tabs/provision để yêu cầu Extension mở tab mới.
    Chờ tối đa 35s (provision timeout 30s + buffer). Trả None nếu thất bại.
    Yêu cầu Extension phải đang kết nối SSE.
    """
    try:
        payload = {"role": role, "enable_stream_sync": enable_stream_sync}
        if provider:
            payload["provider"] = provider

        res = await client.post(
            "/swarm/tabs/provision",
            json=payload,
            headers={"Authorization": f"Bearer {get_app_token()}"},
            timeout=35.0
        )
        if res.status_code == 200:
            tab_id = res.json().get("tab_id")
            log_to_file(f"[Bridge] Auto-provisioned new tab: {tab_id} (role={role})")
            return tab_id
        else:
            log_to_file(f"[Bridge] Provision failed: HTTP {res.status_code} - {res.text[:100]}")
            raise HTTPException(status_code=res.status_code, detail=f"Provision failed: HTTP {res.status_code} - {res.text[:100]}")
    except HTTPException:
        raise
    except Exception as e:
        log_to_file(f"[Bridge] Provision error: {e}")
        raise HTTPException(status_code=500, detail=f"Provision error: {e}")


def is_idle_bridge_worker(worker: dict) -> bool:
    return (
        worker.get("role") == BRIDGE_WORKER_ROLE
        and str(worker.get("status", "idle")).lower() == "idle"
        and not worker.get("current_task_payload")
        and not worker.get("current_mission")
    )


async def get_target_tab_id(client: httpx.AsyncClient, require_stream_sync: bool = False) -> int:
    global cached_tab_id
    try:
        res = await client.get("/swarm/workers", headers={"Authorization": f"Bearer {get_app_token()}"})
        res.raise_for_status()
        data = res.json()
        workers = data.get("workers", [])
        
        if cached_tab_id:
            for w in workers:
                if w.get("tab_id") == cached_tab_id and w.get("role") == BRIDGE_WORKER_ROLE:
                    # Keep using the cached tab even if it's busy, to prevent crossing chat streams!
                    return cached_tab_id
                    
        bridge_worker = next((w for w in workers if is_idle_bridge_worker(w)), None)
        if bridge_worker:
            tab_id = bridge_worker.get("tab_id")
            role = bridge_worker.get("role")
            log_to_file(f"[Bridge] Found new idle bridge Tab: {tab_id} (Role: {role})")
            cached_tab_id = tab_id
            return tab_id
        # GUARD 1 (Proactive): No workers found → try auto-provision if enabled
        bridge_settings = get_bridge_settings()
        if bridge_settings.get("auto_provision_on_missing", False):
            if workers:
                log_to_file("[Bridge] No idle bridge worker. auto_provision_on_missing=ON; provisioning bridge tab.")
            else:
                log_to_file("[Bridge] No workers registered. auto_provision_on_missing=ON; provisioning bridge tab.")
            new_tab_id = await _provision_new_tab(
                client,
                role=BRIDGE_WORKER_ROLE,
                enable_stream_sync=require_stream_sync,
                provider=bridge_settings.get("preferred_provider", "deepseek"),
            )
            if new_tab_id:
                cached_tab_id = new_tab_id
                return new_tab_id
            log_to_file("[Bridge] Auto-provision failed (Extension offline?).")
            raise HTTPException(status_code=500, detail="Auto-provision failed. Extension offline?")

    except HTTPException:
        raise
    except Exception as err:
        log_to_file(f"[Bridge] Failed to fetch workers: {err}. Using cached Tab ID: {cached_tab_id}")
    
    if cached_tab_id is None:
        raise HTTPException(status_code=503, detail="No bridge worker available and auto-provision is disabled/failed.")
        
    return cached_tab_id


@router.get("/v1/models", tags=["OpenAI Bridge"])
@router.get("/v1/models/info", tags=["OpenAI Bridge"])
@router.get("/v1/model/info", tags=["OpenAI Bridge"])
async def list_models(request: Request):
    auth_err = verify_bridge_auth(request)
    if auth_err: return auth_err
    
    log_to_file("[Bridge] Models list requested")
    base_url = get_base_url(request.url.port or 3210)
    
    models = []
    try:
        async with httpx.AsyncClient(base_url=base_url) as client:
            res = await client.get("/swarm/workers", headers={"Authorization": f"Bearer {get_app_token()}"})
            res.raise_for_status()
            workers = res.json().get("workers", [])
            
            for w in workers:
                models.append({
                    "id": f"backend-os-tab-{w.get('tab_id')}",
                    "object": "model",
                    "created": int(datetime.now().timestamp()),
                    "owned_by": "backend-os",
                    "role": w.get("role")
                })
    except Exception as err:
        log_to_file(f"[Bridge] Failed to fetch models from backend: {err}")
        
    if not models:
        log_to_file("[Bridge] No workers found or failed, returning fallback backend-os-browser")
        models.append({"id": "backend-os-browser", "object": "model", "created": int(datetime.now().timestamp()), "owned_by": "backend-os"})
    else:
        log_to_file(f"[Bridge] Found {len(workers)} workers, returning models: {[m['id'] for m in models]}")

    return {"object": "list", "data": models}

@router.get("/v1/bridge_settings", tags=["OpenAI Bridge"])
async def api_get_bridge_settings(request: Request):
    # No auth required for internal settings fetch from local extension
    return get_bridge_settings()

@router.post("/v1/bridge_settings", tags=["OpenAI Bridge"])
async def api_set_bridge_settings(request: Request):
    # No auth required for internal settings fetch from local extension
    try:
        data = await request.json()
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": f"Invalid JSON payload: {str(e)}"})
    new_settings = save_bridge_settings(data)
    colored_settings = colorize_json_for_log(new_settings)
    log_to_file(f"[Bridge] Settings updated:\n{colored_settings}")
    return new_settings


@router.post("/v1/chat/completions", tags=["OpenAI Bridge"])
async def chat_completions(request: Request):
    auth_err = verify_bridge_auth(request)
    if auth_err: return auth_err
    
    try:
        body = await request.json()
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": f"Invalid JSON payload: {str(e)}"})
    messages = body.get("messages", [])
    stream = body.get("stream", False)
    model = body.get("model", "backend-os-browser")
    tools = body.get("tools", [])
    if not isinstance(tools, list):
        tools = []
    tools = tools.copy()
    
    bridge_settings = get_bridge_settings()
    plugin_configs = {}
    for plugin in bridge_settings.get("plugins", []):
        if plugin.get("enabled"):
            for p_tool in plugin.get("tools", []):
                tools.append(p_tool)
                name = p_tool.get("function", {}).get("name")
                if name:
                    plugin_configs[name] = {
                        "endpoint": plugin.get("execute_endpoint"),
                        "format": plugin.get("execute_format", "generic")
                    }
            if "tool" in plugin and "endpoints" in plugin:
                p_tool = plugin["tool"]
                if "function" not in p_tool:
                    p_tool = {"type": "function", "function": p_tool}
                tools.append(p_tool)
                name = p_tool.get("function", {}).get("name")
                if name:
                    plugin_configs[name] = {
                        "is_omnibus": True,
                        "base_url": plugin.get("base_url", "").rstrip("/"),
                        "endpoints": plugin.get("endpoints", {})
                    }
                    
    if tools:
        colored_sample = colorize_json_for_log(tools[0])
    else:
        colored_sample = "{}"
    log_to_file(f"[Bridge][DEBUG] Received {len(tools)} tools. First tool sample:\n{colored_sample}")
    
    log_to_file(f"[Bridge] Incoming request from 3rd-Party Client (Model: {model})")
    
    system_msg = ""
    for m in messages:
        if m.get("role") == "system":
            system_msg = m.get("content", "")
            
    # TODO(Feature): Implement stateless fallback flag (e.g. `stateless_mode=True`)
    # Currently, we only take messages[-1] assuming the Web UI maintains chat history state.
    # If the Web UI crashes or gets out of sync with the Client context, we might lose history.
    # We should add a flag to conditionally pass the entire `messages` array or rebuild context if needed.
    
    # [BUG FIX]: Stateless clients (like Cline) send multiple tool results as separate trailing messages.
    # If we only grab messages[-1], we drop all previous tool results in the same turn.
    # We must traverse backward to aggregate all consecutive trailing 'tool' messages.
    if messages and messages[-1].get("role") == "tool":
        tool_contents_msg = []
        for msg in reversed(messages):
            if msg.get("role") == "tool":
                tool_contents_msg.insert(0, msg)
            else:
                break
                
        if len(tool_contents_msg) == 1:
            content = str(tool_contents_msg[0].get("content", ""))
            try:
                parsed = json.loads(content)
                last_raw = json.dumps(parsed, indent=2, ensure_ascii=False)
            except Exception:
                last_raw = content
        else:
            # Aggregate multiple tool JSON arrays safely into a dictionary grouped by tool_name
            merged_results = {}
            for msg in tool_contents_msg:
                content = str(msg.get("content", ""))
                tool_name = msg.get("name", msg.get("tool_call_id", "unknown_tool"))
                
                # --- ERROR INTERCEPTOR & SCHEMA INJECTOR ---
                content_lower = content.lower()
                is_error = (
                    "422" in content or 
                    "unprocessable entity" in content_lower or 
                    "validation error" in content_lower or 
                    "field required" in content_lower or 
                    "missing" in content_lower
                )
                
                if is_error:
                    target_tool = None
                    for t in tools:
                        t_func = t.get("function", {}) if isinstance(t, dict) else {}
                        if t_func.get("name") == tool_name:
                            target_tool = t
                            break
                    if target_tool:
                        hint_schema = build_tool_guidance([target_tool])
                        if hint_schema:
                            hint_schema = hint_schema.replace("\n\n[AVAILABLE TOOLS]\n\n", "").replace("\n\n[END OF TOOLS]", "").strip()
                            content = f"{content}\n\n[SYSTEM HINT: Execution failed. Remember the EBNF Signature for `{tool_name}`:]\n{hint_schema}"
                            msg["content"] = content
                # --- END INTERCEPTOR ---
                try:
                    parsed = json.loads(content)
                except Exception:
                    # Fallback if not JSON
                    parsed = content
                    
                if tool_name not in merged_results:
                    merged_results[tool_name] = []
                    
                # Prevent nested arrays [ [ {...} ] ] if the tool already returns an array
                if isinstance(parsed, list):
                    merged_results[tool_name].extend(parsed)
                else:
                    merged_results[tool_name].append(parsed)
                
            if bridge_settings.get("use_output_compression", False):
                from bridge_core.aecon import apply_aecon_compression
                compressed_results = apply_aecon_compression(merged_results)
                
                last_raw = json.dumps(compressed_results, indent=2, ensure_ascii=False)
            else:
                last_raw = json.dumps(merged_results, indent=2, ensure_ascii=False)
    else:
        last_msg = messages[-1] if messages else {}
        last_raw = last_msg.get("content", "")
    
    image_payloads = []
    if isinstance(last_raw, list):
        text_parts = []
        for p in last_raw:
            if p.get("type") == "image_url":
                img_url = p.get("image_url", {}).get("url")
                if img_url:
                    image_payloads.append(f"\n\n[3RD_PARTY_IMAGE: {img_url}]")
            else:
                text_parts.append(p.get("text", ""))
        last_user_message = " ".join([t for t in text_parts if t])
    else:
        last_user_message = str(last_raw)
        
    if image_payloads:
        last_user_message += "".join(image_payloads)
        log_to_file(f"[Bridge] Injected {len(image_payloads)} image(s) via in-band tags.")

    request_id = "req-" + str(uuid.uuid4())[:8]
    log_to_file(f"[Bridge] Prompt: \"{last_user_message[:50]}...\" (Stream: {stream})")

    base_url = get_base_url(request.url.port or 3210)
    
    async with httpx.AsyncClient(base_url=base_url) as client:
        bridge_settings = get_bridge_settings()
        
        # Check if we should use a Provider Plugin (Dynamic Routing)
        preferred_provider = bridge_settings.get("preferred_provider", "")
        # The model might also specify the provider (e.g., from Cline)
        target_provider_id = model.lower() if preferred_provider == "auto" else preferred_provider
        
        target_provider_plugin = None
        for plugin in bridge_settings.get("plugins", []):
            if plugin.get("type") == "provider" and plugin.get("enabled", True):
                if plugin.get("id") == target_provider_id or plugin.get("id") == preferred_provider:
                    target_provider_plugin = plugin
                    break
                    
        if target_provider_plugin and target_provider_plugin.get("provider", {}).get("api_base"):
            provider_info = target_provider_plugin["provider"]
            api_base = provider_info["api_base"].rstrip("/")
            chat_url = f"{api_base}/chat/completions"
            plugin_label = provider_info.get("label", target_provider_plugin.get("id"))
            
            log_to_file(f"[Bridge] Routing request to Provider Plugin: {plugin_label} at {chat_url}")
            try:
                # Forward directly to the provider proxy/endpoint
                proxy_payload = {
                    "model": target_provider_plugin.get("id"),
                    "messages": messages,
                    "stream": stream
                }
                
                if stream:
                    async def proxy_sse_generator():
                        try:
                            async with httpx.AsyncClient() as proxy_client:
                                async with proxy_client.stream("POST", chat_url, json=proxy_payload, headers={"Authorization": f"Bearer {get_app_token()}"}, timeout=120.0) as proxy_res:
                                    if proxy_res.status_code != 200:
                                        body = await proxy_res.aread()
                                        try:
                                            error_data = json.loads(body)
                                        except:
                                            error_data = {"error": {"message": body.decode(errors="ignore"), "type": "api_error"}}
                                        yield f"data: {json.dumps(error_data)}\n\n"
                                        return
                                    
                                    async for line in proxy_res.aiter_lines():
                                        if line:
                                            yield f"{line}\n"
                        except Exception as e:
                            log_to_file(f"[Bridge] Error streaming from Provider Plugin ({plugin_label}): {e}")
                            yield f"data: {json.dumps({'error': str(e)})}\n\n"
                    
                    return StreamingResponse(proxy_sse_generator(), media_type="text/event-stream")
                else:
                    async with httpx.AsyncClient() as proxy_client:
                        proxy_res = await proxy_client.post(chat_url, json=proxy_payload, headers={"Authorization": f"Bearer {get_app_token()}"}, timeout=120.0)
                        if proxy_res.status_code != 200:
                            try:
                                error_data = proxy_res.json()
                            except:
                                error_data = {"error": {"message": proxy_res.text, "type": "api_error"}}
                            return JSONResponse(status_code=proxy_res.status_code, content=error_data)
                        return JSONResponse(content=proxy_res.json())
            except Exception as e:
                log_to_file(f"[Bridge] Failed to connect to Provider Plugin ({plugin_label}): {e}")
                return JSONResponse(status_code=502, content={"error": {"message": f"Provider Plugin connection failed: {e}", "type": "api_error"}})

        # Resolve Tab ID
        target_tab_id = None
        tab_match = re.search(r'backend-os-tab-(\d+)', model)
        if tab_match:
            target_tab_id = int(tab_match.group(1))
            log_to_file(f"[Bridge] Using explicit Tab ID from model name: {target_tab_id}")
        else:
            target_tab_id = await get_target_tab_id(client, require_stream_sync=stream)

        # Step 1: Chuẩn bị Prompt cuối cùng
        cleaned_msg = clean_user_message(last_user_message)
        
        # [Line Numbering] Đánh số dòng toàn bộ thông tin sau khi dọn rác (Tùy chọn)
        if bridge_settings.get("inject_line_numbers", True):
            numbered_msg = add_line_numbers(cleaned_msg)
        else:
            numbered_msg = cleaned_msg
            log_to_file("[Bridge] Line numbering is DISABLED by user settings.")

        # Pull pending system notes (from QA Daemon or Parity Checker) for this Tab
        try:
            from swarm_engine import swarm_engine as engine
            if target_tab_id in engine.pending_injections and engine.pending_injections[target_tab_id]:
                pending_notes_str = ""
                with engine.lock:
                    while engine.pending_injections[target_tab_id]:
                        task = engine.pending_injections[target_tab_id].pop(0)
                        if task and task.get("prompt"):
                            pending_notes_str += f"{task['prompt']}\n\n"
                
                if pending_notes_str:
                    numbered_msg = f"{pending_notes_str}{numbered_msg}"
                    log_to_file(f"[Bridge] Successfully injected pending system notes into Cline's prompt.")
        except Exception as e:
            log_to_file(f"[Bridge] Failed to fetch pending injections from engine: {e}")

        # Check Session Hijacking early to prevent Hub context injection into Worker
        is_hijacked = target_tab_id in hijacked_sessions
        
        is_new_tab = target_tab_id not in initiated_tabs
        user_msg_count = sum(1 for m in messages if m.get("role") == "user")
        initial_system_prompt = build_initial_system_prompt(system_msg, bridge_settings, is_new_tab=is_new_tab, user_msg_count=user_msg_count)
        shield_system_prompt = initial_system_prompt or system_msg
        tool_signature = get_tool_signature(tools)
        previous_tool_signature = tab_tool_signatures.get(target_tab_id)
        tools_changed = previous_tool_signature is not None and previous_tool_signature != tool_signature
        tool_guidance = build_tool_guidance(tools)
        if tools_changed and previous_tool_signature and not tool_guidance:
            tool_guidance = (
                "\n\n[AVAILABLE TOOLS]\n"
                "No tools are currently available for this turn. Do not emit tool calls."
            )

        # Fix: Chỉ inject "2nd turn" đúng 1 lần/tab, tránh re-inject trên mỗi retry
        is_second_turn_inject = (
            bridge_settings.get("backend_system_prompt_enabled")
            and bridge_settings.get("backend_system_prompt_second_turn_enabled")
            and not is_new_tab
            and user_msg_count == 2
            and target_tab_id not in second_turn_injected_tabs
        )

        if is_hijacked:
            # We fetch the sub_job_id directly from the hijacked session state!
            _, worker_job_id = hijacked_sessions.get(target_tab_id, (None, "unknown"))
                    
            # If hijacked, the Worker already has its own context. We pass the raw user input (tool results)
            # plus a tiny reminder so the LLM doesn't forget its role in long contexts.
            final_prompt = f"{numbered_msg}\n\n(Worker Note: When you finish, remember to use `swarmExternalHarvest` with job_id: \"{worker_job_id}\" to submit the final result to the Hub.)"
        elif (is_new_tab or tools_changed or is_second_turn_inject) and (initial_system_prompt or tool_guidance):
            if is_new_tab:
                log_to_file(f"[Bridge] First time for Tab {target_tab_id}, prepending initial context...")
            elif is_second_turn_inject:
                log_to_file(f"[Bridge] 2nd turn for Tab {target_tab_id}, prepending backend system prompt (once-only).")
            elif tools_changed:
                log_to_file(f"[Bridge] Toolset changed for Tab {target_tab_id}, refreshing tool guidance...")
            
            identity_info = ""
            sender = extract_sender_info(last_user_message)
            if sender:
                identity_info = f"\n\n[USER IDENTITY]\nYou are chatting with {sender['name']} (ID: {sender['id']})."

            # Chỉ gộp tool_guidance nếu thực sự có thay đổi tool hoặc tab mới
            actual_tool_guidance = tool_guidance if (is_new_tab or tools_changed) else ""
            final_prompt = f"{initial_system_prompt}{identity_info}{actual_tool_guidance}\n\n[TURN INPUT]\n{numbered_msg}"
            initiated_tabs.add(target_tab_id)
            tab_tool_signatures[target_tab_id] = tool_signature
            if is_second_turn_inject:
                second_turn_injected_tabs.add(target_tab_id)
        else:
            final_prompt = numbered_msg
            if is_new_tab:
                initiated_tabs.add(target_tab_id)
                tab_tool_signatures[target_tab_id] = tool_signature

        preview_prompt = final_prompt[:200].replace('\n', '\\n')
        log_to_file(f"[Bridge] Final Prompt (length: {len(final_prompt)}): \"{preview_prompt}...\"")

        # Resolve the actual enqueue tab id
        actual_enqueue_tab_id = target_tab_id
        if is_hijacked:
            worker_tab_info = hijacked_sessions.get(target_tab_id)
            actual_enqueue_tab_id = worker_tab_info[0] if worker_tab_info else target_tab_id
            log_to_file(f"[Bridge] Session Hijacked: Routing request from Hub {target_tab_id} to Worker {actual_enqueue_tab_id}")

        # Step 2: Push work to backend OS internally
        try:
            enqueue_payload = {
                "text": final_prompt,
                "client_job_id": request_id,
                "tab_id": actual_enqueue_tab_id
            }
            if actual_enqueue_tab_id != target_tab_id:
                enqueue_payload["parent_tab_id"] = target_tab_id
                
            enqueue_res = await client.post(
                "/swarm/external/enqueue", 
                json=enqueue_payload,
                headers={"Authorization": f"Bearer {get_app_token()}"},
                timeout=30.0
            )
            
            # GUARD 2 (Reactive): Tab died between worker-fetch and enqueue → try auto-provision if enabled
            if enqueue_res.status_code == 404:
                if is_hijacked:
                    log_to_file(f"[Bridge] Worker Tab {actual_enqueue_tab_id} is dead (404). Un-hijacking Hub Tab {target_tab_id}.")
                    if target_tab_id in hijacked_sessions:
                        del hijacked_sessions[target_tab_id]
                
                bridge_settings = get_bridge_settings()
                if bridge_settings.get("auto_provision_on_missing", False):
                    dead_tab_id = actual_enqueue_tab_id
                    log_to_file(f"[Bridge] Tab {dead_tab_id} is dead (404). auto_provision_on_missing=ON → Re-provisioning...")
                    new_tab_id = await _provision_new_tab(
                        client,
                        role=BRIDGE_WORKER_ROLE,
                        enable_stream_sync=stream,
                        provider=bridge_settings.get("preferred_provider", "deepseek"),
                    )
                    if new_tab_id:
                        if is_hijacked:
                            worker_job_id = worker_tab_info[1] if worker_tab_info else "unknown"
                            hijacked_sessions[target_tab_id] = (new_tab_id, worker_job_id)
                            log_to_file(f"[Bridge] Re-hijacked Hub Tab {target_tab_id} to new Worker Tab {new_tab_id}.")
                        else:
                            target_tab_id = new_tab_id
                            
                        enqueue_payload["tab_id"] = new_tab_id
                        enqueue_res = await client.post(
                            "/swarm/external/enqueue",
                            json=enqueue_payload,
                            headers={"Authorization": f"Bearer {get_app_token()}"},
                            timeout=30.0
                        )
                        if enqueue_res.status_code == 200:
                            log_to_file(f"[Bridge] Re-enqueue after provision succeeded. Tab: {new_tab_id}")
                        else:
                            err_detail = enqueue_res.text[:100]
                            log_to_file(f"[Bridge] Re-enqueue after provision failed: {err_detail}")
                            return JSONResponse(status_code=503, content={"error": {"message": f"Auto-provision succeeded but enqueue failed: {err_detail}", "type": "api_error"}})
                    else:
                        log_to_file("[Bridge] Auto-provision failed (Extension offline?). Returning 503.")
                        return JSONResponse(status_code=503, content={"error": {"message": "No worker available and auto-provision failed. Is Extension connected?", "type": "api_error", "code": "no_worker"}})
                else:
                    err_detail = enqueue_res.json().get("detail", "Tab not found or closed")
                    if is_hijacked:
                        log_to_file(f"[Bridge] Worker Tab {actual_enqueue_tab_id} is dead. Propagating 404 to Hub {target_tab_id} without cleaning Hub state.")
                    else:
                        log_to_file(f"[Bridge] Hub Tab {target_tab_id} is dead. Propagating 404. Cleaning initiated_tabs.")
                        initiated_tabs.discard(target_tab_id)
                        tab_tool_signatures.pop(target_tab_id, None)
                        second_turn_injected_tabs.discard(target_tab_id)
                    return JSONResponse(status_code=404, content={"error": {"message": err_detail, "type": "invalid_request_error", "code": "model_not_found"}})

            enqueue_res.raise_for_status()
            job_id = enqueue_res.json().get("job_id")
            log_to_file(f"[Bridge] Job created in Swarm Backend: {job_id}")
        except httpx.HTTPStatusError as e:
            err_text = e.response.text
            log_to_file(f"[Bridge] Error calling Swarm Backend HTTP Status: {e.response.status_code} - {err_text}")
            return JSONResponse(status_code=500, content={"error": {"message": f"Backend Error: {err_text}", "type": "api_error"}})
        except Exception as e:
            log_to_file(f"[Bridge] Error calling Swarm Backend: {e}")
            return JSONResponse(status_code=500, content={"error": {"message": "Failed to connect to internal Swarm Backend", "type": "api_error"}})
        
        valid_tool_names = {t.get("function", {}).get("name") for t in tools if isinstance(t, dict) and t.get("function", {}).get("name")}
        
        bridge_settings = get_bridge_settings()
        use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
        
        # Pre-compile regexes for native C execution speed
        if use_native_grammar:
            main_tag_pattern = re.compile(r'\\?<(think)|:::tool|:::checkpoint')
            fsa_triggers = ["<think", "[think", ":::tool", ":::checkpoint"]
        else:
            main_tag_pattern = re.compile(r'\\?<(call:|think)|\[?call:(\w+)|:::checkpoint')
            fsa_triggers = ["<call:", "[call:", "<think", "[think", ":::checkpoint"]

        # Optimize Dirty XML Fallback: Only match exactly the tools declared by the 3rd-party client
        if valid_tool_names:
            escaped_tools = [re.escape(name) for name in valid_tool_names]
            escaped_tools.append("think") # Always allow thinking tags
            fallback_tag_pattern = re.compile(r'\\?<(' + '|'.join(escaped_tools) + r')>')
        else:
            fallback_tag_pattern = re.compile(r'\\?<([a-zA-Z0-9_]+)>')
            
        standard_end_tag_pattern = re.compile(r'\\?<\/call(?:[:\w\-]+)?\\?>')
        
        async def sse_generator(is_streaming: bool = True):
            nonlocal job_id
            global finished_job_ids
            offset = 0
            has_received_data = False
            cumulative_buffer = ""
            sent_position = 0
            is_fallback_thinking = False
            in_think_block = False
            in_checkpoint_block = False
            pending_checkpoint_intent = ""
            processed_tool_positions = {}  # Track absolute positions -> full tag lengths of already-handled tool calls
            current_tool_index = 0
            pending_stream_switch = None
            last_end_scan_pos = 0

            
            last_event_time = time.time()
            
            async with httpx.AsyncClient(base_url=base_url) as stream_client:
                # DUMMY CHUNK TO PREVENT CLIENT TTFB TIMEOUT
                yield ": connected\n\n"
                
                while True:
                    await asyncio.sleep(0.05)
                    now = time.time()
                    
                    try:
                        stream_res = await stream_client.get(
                            f"/swarm/streams/{job_id}?offset={offset}",
                            headers={"Authorization": f"Bearer {get_app_token()}"}
                        )
                        stream_res.raise_for_status()
                        data = stream_res.json()
                        events = data.get("events", [])
                        next_offset = data.get("next_offset", offset)
                        
                        if events:
                            last_event_time = now
                            has_received_data = True
                            
                            for event in events:
                                kind = event.get("kind")
                                if kind in ("snapshot", "done"):
                                    new_full_text = event.get("text") or ""
                                    delta = event.get("delta") or ""
                                    
                                    if event.get("is_fallback"):
                                        is_fallback_thinking = True
                                        
                                    if new_full_text:
                                        new_full_text = apply_prompt_shield(new_full_text, shield_system_prompt)
                                    if delta:
                                        delta = apply_prompt_shield(delta, shield_system_prompt)
                                        
                                    if new_full_text:
                                        if not pending_stream_switch:
                                            if len(cumulative_buffer) > 50 and not new_full_text.startswith(cumulative_buffer):
                                                log_to_file(f"[Bridge] Stream divergence detected! Resetting sent_position from {sent_position} to 0.")
                                                sent_position = 0
                                            cumulative_buffer = new_full_text
                                    elif delta:
                                        if not pending_stream_switch:
                                            cumulative_buffer += delta
                                        
                                elif kind == "delta" and event.get("delta"):
                                    if not pending_stream_switch:
                                        cumulative_buffer += event.get("delta")
                                    
                            # Phase 2: Stateful Delta Parsing
                            while sent_position < len(cumulative_buffer):
                                remaining = cumulative_buffer[sent_position:]
                                
                                if in_checkpoint_block:
                                    end_chkpt_idx = remaining.find("\n:::")
                                    if end_chkpt_idx != -1:
                                        pending_checkpoint_intent += remaining[:end_chkpt_idx + 4]
                                        sent_position += end_chkpt_idx + 4
                                        in_checkpoint_block = False
                                        continue
                                    else:
                                        pending_checkpoint_intent += remaining
                                        sent_position += len(remaining)
                                        continue
                                
                                if in_think_block:
                                    end_think_idx = remaining.find("</think>")
                                    if end_think_idx != -1:
                                        text_to_flush = remaining[:end_think_idx]
                                        if text_to_flush:
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"reasoning_content": text_to_flush}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += end_think_idx + len("</think>")
                                        in_think_block = False
                                        continue
                                    else:
                                        flush_len = len(remaining)
                                        last_bracket = remaining.rfind('<')
                                        last_escaped_bracket = remaining.rfind('\\<')
                                        safe_point = max(last_bracket, last_escaped_bracket)
                                        
                                        if safe_point == -1:
                                            safe_point = flush_len
                                            
                                        if safe_point > 0:
                                            text_to_flush = remaining[:safe_point]
                                            if text_to_flush:
                                                chunk = {
                                                    "id": request_id, "object": "chat.completion.chunk", 
                                                    "created": int(time.time()), "model": model,
                                                    "choices": [{"index": 0, "delta": {"reasoning_content": text_to_flush}, "finish_reason": None}]
                                                }
                                                yield f"data: {json.dumps(chunk)}\n\n"
                                            sent_position += safe_point
                                        break
                                
                                # Optimize: Fast scan for trigger characters before running expensive regex on large buffers
                                tag_match = None
                                is_dirty_xml = False
                                
                                if '<' in remaining or '[' in remaining or '\\<' in remaining or ':::' in remaining:
                                    # Regex search for start of a tool call or think block
                                    tag_match = main_tag_pattern.search(remaining)
                                    
                                    if not tag_match:
                                        tag_match = fallback_tag_pattern.search(remaining)
                                        if tag_match and tag_match.group(1) != 'think':
                                            matched_tag = tag_match.group(1)
                                            if is_fallback_thinking or matched_tag in valid_tool_names or matched_tag == ':::tool':
                                                is_dirty_xml = True
                                            else:
                                                tag_match = None
                                    else:
                                        if ':::tool' in tag_match.group(0):
                                            is_dirty_xml = True
                                        
                                tag_start_idx = tag_match.start() if tag_match else -1
                                
                                # Skip already-processed tool positions after stream divergence reset
                                absolute_tag_pos = sent_position + tag_start_idx if tag_start_idx != -1 else -1
                                if tag_start_idx != -1 and absolute_tag_pos in processed_tool_positions:
                                    # This tag was already handled before the divergence reset. Skip its FULL length.
                                    full_tag_len = processed_tool_positions[absolute_tag_pos]
                                    sent_position += tag_start_idx + full_tag_len
                                    continue

                                if tag_start_idx == -1:
                                    # No tag waiting
                                    
                                    # Finite State Automaton (FSA) Look-ahead Logic
                                    # Find the EARLIEST index where the suffix matches the prefix of any trigger tag.
                                    safe_point = -1
                                    triggers = fsa_triggers
                                    max_trigger_len = max((len(t) for t in triggers), default=0)
                                    start_idx = max(0, len(remaining) - max_trigger_len)
                                    
                                    for i in range(start_idx, len(remaining)):
                                        suffix = remaining[i:]
                                        for trigger in triggers:
                                            if trigger.startswith(suffix):
                                                safe_point = i
                                                break
                                        if safe_point != -1:
                                            break
                                    
                                    flush_len = safe_point if safe_point != -1 else len(remaining)
                                        
                                    if flush_len > 0:
                                        text_to_flush = remaining[:flush_len]
                                        if text_to_flush:
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"content": text_to_flush}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += flush_len
                                    break
                                elif tag_start_idx > 0:
                                    # Flush text before tag
                                    text_before = remaining[:tag_start_idx]
                                    if text_before:
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": text_before}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                    sent_position += tag_start_idx
                                else:
                                    # At the start of a tag
                                    found_tag = tag_match.group(0)
                                    
                                    if tag_match.group(1) == 'think':
                                        in_think_block = True
                                        sent_position += len(found_tag)
                                        continue
                                        
                                    if ':::checkpoint' in found_tag:
                                        in_checkpoint_block = True
                                        sent_position += len(found_tag)
                                        continue
                                        
                                    is_tool_call = ('call:' in found_tag) or is_dirty_xml
                                    
                                    if is_tool_call:
                                        search_start = max(0, last_end_scan_pos - sent_position - 50)
                                        tail_slice = remaining[search_start:]
                                        
                                        if is_dirty_xml:
                                            if ':::tool' in tag_match.group(0):
                                                end_match = re.search(r'\n:::', tail_slice)
                                            else:
                                                plain_tag = tag_match.group(1)
                                                end_match = re.search(r'\\?<\/' + re.escape(plain_tag) + r'\\?>', tail_slice)
                                        else:
                                            end_match = standard_end_tag_pattern.search(tail_slice)
                                            
                                        if not end_match:
                                            last_end_scan_pos = len(cumulative_buffer)
                                            break # Wait for more
                                            
                                        tag_end_idx = search_start + end_match.end()
                                        raw_tag = remaining[:tag_end_idx]
                                        
                                        if is_dirty_xml:
                                            if ':::tool' in tag_match.group(0):
                                                match = re.search(r':::tool\s+([^\n]+)\n([\s\S]*?)\n:::', raw_tag)
                                                if match:
                                                    tool_name = match.group(1).strip()
                                                    try:
                                                        tool_args = parse_grammar_to_json(match.group(2).strip())
                                                    except Exception:
                                                        tool_args = "{}"
                                                else:
                                                    tool_name = None
                                                    tool_args = None
                                            else:
                                                plain_tag = tag_match.group(1)
                                                match = re.search(r'<?' + re.escape(plain_tag) + r'[^>]*?>([\s\S]*?)<\/' + re.escape(plain_tag) + r'>', raw_tag)
                                                tool_name = plain_tag
                                                xml_content = match.group(1).strip() if match else ""
                                                args_dict = {}
                                                for arg_match in re.finditer(r'<([a-zA-Z0-9_]+)>([\s\S]*?)<\/\1>', xml_content):
                                                    args_dict[arg_match.group(1)] = arg_match.group(2).strip()
                                                tool_args = json.dumps(args_dict) if args_dict else "{}"
                                        else:
                                            clean_tag = re.sub(r'\[(<?call:[\s\S]*?)\]\([^)]*\)', r'\1', raw_tag)
                                            clean_tag = re.sub(r'\[call:([\w\-\\]+)\]\([^)]*\)', r'<call:\1>', clean_tag)
                                            clean_tag = re.sub(r'\\([<>:_/])', r'\1', clean_tag)
                                            
                                            match = re.search(r'<?call:([\w\-]+)[^>]*?>([\s\S]*?)<\/call(?:[:\w\-]+)?>', clean_tag) or \
                                                    re.search(r'<?call:([\w\-]+)\s*([\s\S]*?)<\/call(?:[:\w\-]+)?>', clean_tag)
                                                    
                                            if match:
                                                tool_name = match.group(1)
                                                tool_args = match.group(2).strip()
                                            else:
                                                tool_name = None
                                                tool_args = None
                                                
                                        if tool_name:
                                            tool_args = repair_json(tool_args)
                                            
                                            if tool_name == "set_as_hub":
                                                log_to_file(f"[Bridge] Intercepted set_as_hub. Upgrading Tab {target_tab_id} to HUB.")
                                                asyncio.create_task(
                                                    stream_client.post(
                                                        "/swarm/tabs/register",
                                                        json={"tab_id": target_tab_id, "role": "hub"},
                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                    )
                                                )
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue
                                                
                                            if tool_name == "launch_as_worker":
                                                bridge_settings = get_bridge_settings()
                                                if not bridge_settings.get("native_sub_agent_enabled", False):
                                                    log_to_file("[Bridge] Intercepted launch_as_worker but it is DISABLED in settings.")
                                                    hub_error_text = "[System Error]\nThe 'launch_as_worker' tool is currently DISABLED in the Swarm Dashboard. Do not attempt to use it again."
                                                    hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json={"text": hub_error_text, "client_job_id": hub_return_job_id, "tab_id": target_tab_id, "parent_tab_id": None},
                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                    )
                                                    pending_stream_switch = hub_return_job_id
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue
                                                
                                                sub_job_id = f"sub-{str(uuid.uuid4())[:8]}"
                                                # Parse args early to extract tab_id and one_shot
                                                args_obj = {}
                                                try:
                                                    args_obj = json.loads(tool_args)
                                                except:
                                                    pass
                                                task_prompt = args_obj.get("task", str(tool_args))
                                                reuse_tab_id = args_obj.get("tab_id", None)
                                                
                                                # Fallback: Extract tab_id via regex if JSON failed
                                                if reuse_tab_id is None:
                                                    tab_id_match = re.search(r'"tab_id"\s*:\s*(\d+)', str(tool_args))
                                                    if tab_id_match:
                                                        reuse_tab_id = int(tab_id_match.group(1))
                                                        log_to_file(f"[Bridge] Fallback regex extracted reuse_tab_id: {reuse_tab_id}")
                                                        
                                                one_shot = False  # Force disable until kill logic is fixed
                                                
                                                # Validate reuse_tab_id: must be int and registered
                                                if reuse_tab_id is not None:
                                                    try:
                                                        reuse_tab_id = int(reuse_tab_id)
                                                    except (ValueError, TypeError):
                                                        reuse_tab_id = None
                                                
                                                if not is_streaming:
                                                    log_to_file(f"[Bridge] Intercepted launch_as_worker in non-streaming mode. Cannot hijack session. Falling back to async spawn.")
                                                    
                                                    async def provision_and_enqueue_async(hub_id, _task_prompt, _sub_job_id, _reuse_tab_id, _one_shot):
                                                        try:
                                                            async with httpx.AsyncClient(base_url=base_url) as bg_client:
                                                                await bg_client.post(
                                                                    "/swarm/tabs/register",
                                                                    json={"tab_id": hub_id, "role": "hub"},
                                                                    headers={"Authorization": f"Bearer {get_app_token()}"}
                                                                )
                                                                
                                                                # Reuse existing tab or provision new
                                                                if _reuse_tab_id:
                                                                    new_worker_id = _reuse_tab_id
                                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id} (async)")
                                                                else:
                                                                    bridge_settings = get_bridge_settings()
                                                                    new_worker_id = await _provision_new_tab(
                                                                        bg_client,
                                                                        role="backend-os-browser",
                                        enable_stream_sync=False,
                                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                                    )
                                                                
                                                                if new_worker_id:
                                                                    worker_tool_guidance = build_tool_guidance(tools, include_swarm_tools=False)
                                                                    full_harvest_instruction = f"[CRITICAL WORKER DIRECTIVE]\n- No normal text chat. \n- You MUST use `swarmExternalHarvest` tool to submit result.\n- PROHIBITION: Do NOT call `swarmExternalHarvest` in parallel with other tools. It must be the ONLY tool called in your final response.\n- YOUR JOB ID: {_sub_job_id}\nSubmit like this: <call:swarmExternalHarvest>{{\"job_id\": \"{_sub_job_id}\", \"content\": \"...\"}}</call:swarmExternalHarvest>"
                                                                    
                                                                    if _reuse_tab_id:
                                                                        augmented_prompt = f"[TURN INPUT]\n{_task_prompt}\n\n(System Note: For this task, use job_id: {_sub_job_id}. Do NOT call `swarmExternalHarvest` in parallel with other tools.)"
                                                                    else:
                                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                                                    
                                                                    enqueue_payload = {
                                                                        "text": augmented_prompt,
                                                                        "client_job_id": _sub_job_id,
                                                                        "tab_id": new_worker_id,
                                                                        "parent_tab_id": hub_id,
                                                                        "submit_enabled": False,
                                                                        "one_shot": _one_shot
                                                                    }
                                                                    await bg_client.post(
                                                                        "/swarm/external/enqueue",
                                                                        json=enqueue_payload,
                                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                                        timeout=30.0
                                                                    )
                                                        except Exception as e:
                                                            pass

                                                    asyncio.create_task(provision_and_enqueue_async(target_tab_id, task_prompt, sub_job_id, reuse_tab_id, one_shot))
                                                    
                                                    fake_msg = f"\n[SWARM KERNEL: Worker task dispatched successfully. To read the final result later, read the file: .gpt-agent/swarm/handoffs/worker_{sub_job_id}.md]\n"
                                                    chunk = {
                                                        "id": request_id, "object": "chat.completion.chunk", 
                                                        "created": int(time.time()), "model": model,
                                                        "choices": [{"index": 0, "delta": {"content": fake_msg}, "finish_reason": None}]
                                                    }
                                                    yield f"data: {json.dumps(chunk)}\n\n"
                                                    
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue

                                                log_to_file(f"[Bridge] Intercepted launch_as_worker. Hijacking session to Worker Tab. sub_job_id={sub_job_id} reuse_tab={reuse_tab_id} one_shot={one_shot}")
                                                
                                                # Register current as Hub
                                                await stream_client.post(
                                                    "/swarm/tabs/register",
                                                    json={"tab_id": target_tab_id, "role": "hub"},
                                                    headers={"Authorization": f"Bearer {get_app_token()}"}
                                                )
                                                
                                                # Reuse existing tab or provision new
                                                if reuse_tab_id:
                                                    new_worker_id = reuse_tab_id
                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id}")
                                                else:
                                                    bridge_settings = get_bridge_settings()
                                                    new_worker_id = await _provision_new_tab(
                                                        stream_client,
                                                        role="backend-os-browser",
                                                        enable_stream_sync=True,  # MUST BE TRUE FOR HIJACKING
                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                    )
                                                
                                                if new_worker_id:
                                                    log_to_file(f"[Bridge] Worker tab {new_worker_id} ready. Hijacking Hub {target_tab_id} -> Worker {new_worker_id}")
                                                    hijacked_sessions[target_tab_id] = (new_worker_id, sub_job_id)
                                                    
                                                    worker_tool_guidance = build_tool_guidance(tools, include_swarm_tools=False)
                                                    worker_system_context = f"[STRICT TOOL & SYNTAX DEFINITIONS]\n{system_msg}" if system_msg else ""
                                                    
                                                    full_harvest_instruction = f"[CRITICAL WORKER DIRECTIVE]\n- No normal text chat. \n- You MUST use `swarmExternalHarvest` tool to submit result.\n- PROHIBITION: Do NOT call `swarmExternalHarvest` in parallel with other tools. It must be the ONLY tool called in your final response.\n- YOUR JOB ID: {sub_job_id}\nSubmit like this: <call:swarmExternalHarvest>{{\"job_id\": \"{sub_job_id}\", \"content\": \"...\"}}</call:swarmExternalHarvest>"
                                                    
                                                    if reuse_tab_id:
                                                        augmented_prompt = f"[TURN INPUT]\n{task_prompt}\n\n(System Note: For this task, use job_id: {sub_job_id}. Do NOT call `swarmExternalHarvest` in parallel with other tools.)"
                                                    else:
                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{task_prompt}\n\n{full_harvest_instruction}"
                                                    
                                                    enqueue_payload = {
                                                        "text": augmented_prompt,
                                                        "client_job_id": sub_job_id,
                                                        "tab_id": new_worker_id,
                                                        "parent_tab_id": target_tab_id,
                                                        "submit_enabled": True,
                                                        "one_shot": one_shot
                                                    }
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json=enqueue_payload,
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0
                                                    )
                                                    log_to_file(f"[Bridge] Task enqueued for worker {new_worker_id}.")
                                                    
                                                    # DEFER SWITCH STREAM TARGET TO WORKER
                                                    pending_stream_switch = sub_job_id
                                                    log_to_file(f"[Bridge] Deferred polling target switch to {pending_stream_switch} (waiting for Hub stream to finish)")
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue # Skip yielding this tool and keep parsing remaining text
                                                else:
                                                    log_to_file(f"[Bridge] Failed to provision worker tab. Cannot hijack.")
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue
                                                
                                            if tool_name in plugin_configs:
                                                plugin_cfg = plugin_configs[tool_name]
                                                exec_url = plugin_cfg.get("endpoint", "")
                                                exec_format = plugin_cfg.get("format", "generic")
                                                exec_method = "POST"
                                                
                                                try:
                                                    args_obj = json.loads(tool_args) if isinstance(tool_args, str) else tool_args
                                                    
                                                    if plugin_cfg.get("is_omnibus"):
                                                        action = args_obj.get("action")
                                                        if not action:
                                                            raise ValueError("Missing 'action' parameter for Omnibus tool.")
                                                        endpoints = plugin_cfg.get("endpoints", {})
                                                        if action not in endpoints:
                                                            raise ValueError(f"Action '{action}' not found in Omnibus endpoints.")
                                                        ep_config = endpoints[action]
                                                        exec_url = plugin_cfg.get("base_url", "") + ep_config.get("path", "")
                                                        exec_method = ep_config.get("method", "POST").upper()
                                                        exec_format = ep_config.get("format", "generic")
                                                        if "action" in args_obj:
                                                            del args_obj["action"]

                                                    log_to_file(f"[Bridge] Intercepted Plugin Tool: {tool_name}. Executing via {exec_method} {exec_url} (format: {exec_format})...")
                                                    
                                                    if not validate_safe_url(exec_url, allow_local=True):
                                                        log_to_file(f"[Bridge] SECURITY WARNING: Blocked SSRF attempt to {exec_url}")
                                                        result_text = f"Error: Security Policy Blocked request to {exec_url}"
                                                    else:
                                                        headers = {"Authorization": f"Bearer {get_app_token()}"}
                                                        
                                                        try:
                                                            async with httpx.AsyncClient() as p_client:
                                                                if exec_format == "openai":
                                                                    fallback_model = extract_fallback_model_from_plugin(plugin_cfg)
                                                                    payload = {
                                                                        "model": args_obj.get("model", fallback_model),
                                                                        "messages": [{"role": "user", "content": args_obj.get("prompt", str(args_obj))}],
                                                                        "stream": False
                                                                    }
                                                                    if exec_method in ["GET", "HEAD"]:
                                                                        res = await p_client.request(exec_method, exec_url, headers=headers, timeout=120.0)
                                                                    else:
                                                                        res = await p_client.request(exec_method, exec_url, json=payload, headers=headers, timeout=120.0)
                                                                    if res.status_code == 200:
                                                                        result_text = res.json().get("choices", [{}])[0].get("message", {}).get("content", "")
                                                                        if not result_text: result_text = "No content returned."
                                                                    else:
                                                                        result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                                else:
                                                                    payload = {"tool": tool_name, "args": args_obj} if not plugin_cfg.get("is_omnibus") else args_obj
                                                                    if exec_method in ["GET", "HEAD"]:
                                                                        res = await p_client.request(exec_method, exec_url, headers=headers, timeout=120.0)
                                                                    else:
                                                                        res = await p_client.request(exec_method, exec_url, json=payload, headers=headers, timeout=120.0)
                                                                    if res.status_code == 200:
                                                                        result_text = res.text
                                                                        try:
                                                                            result_text = res.json()
                                                                        except:
                                                                            pass
                                                                    else:
                                                                        result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                        except httpx.RequestError as e:
                                                            result_text = f"Error: Plugin connection failed - {e}"
                                                except Exception as e:
                                                    result_text = f"Error executing plugin tool: {e}"
                                                    
                                                hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                return_text = f"[Plugin Tool Result ({tool_name})]\n{result_text}\n\n(System Note: Continue the conversation based on the above result.)"
                                                
                                                await stream_client.post(
                                                    "/swarm/external/enqueue",
                                                    json={
                                                        "text": return_text,
                                                        "client_job_id": hub_return_job_id,
                                                        "tab_id": target_tab_id,
                                                        "parent_tab_id": None,
                                                        "submit_enabled": False
                                                    },
                                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                                    timeout=30.0
                                                )
                                                pending_stream_switch = hub_return_job_id
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue
                                                
                                            if tool_name == "swarmExternalHarvest":
                                                log_to_file(f"[Bridge] Intercepted swarmExternalHarvest. Un-hijacking session for Hub {target_tab_id}")
                                                worker_tab_info = hijacked_sessions.get(target_tab_id)
                                                worker_tab_id = worker_tab_info[0] if worker_tab_info else None
                                                if target_tab_id in hijacked_sessions:
                                                    del hijacked_sessions[target_tab_id]
                                                
                                                args_obj = {}
                                                try:
                                                    args_obj = json.loads(tool_args)
                                                except:
                                                    pass
                                                harvest_content = args_obj.get("content", str(tool_args))
                                                harvest_job_id = args_obj.get("job_id", "")
                                                
                                                # Fallback: Extract job_id via regex if JSON failed
                                                if not harvest_job_id:
                                                    job_id_match = re.search(r'"job_id"\s*:\s*"([^"]+)"', str(tool_args))
                                                    if job_id_match:
                                                        harvest_job_id = job_id_match.group(1)
                                                        log_to_file(f"[Bridge] Fallback regex extracted harvest_job_id: {harvest_job_id}")
                                                
                                                # Forward harvest to Engine so it can process one_shot/KILL logic
                                                worker_killed = True  # Default assumption
                                                if worker_tab_id and harvest_job_id:
                                                    try:
                                                        harvest_resp = await stream_client.post(
                                                            "/swarm/external/harvest",
                                                            json={"tab_id": worker_tab_id, "content": harvest_content, "job_id": harvest_job_id},
                                                            headers={"Authorization": f"Bearer {get_app_token()}"},
                                                            timeout=15.0
                                                        )
                                                        harvest_data = harvest_resp.json()
                                                        worker_killed = (harvest_data.get("action") == "KILL")
                                                        log_to_file(f"[Bridge] Engine harvest response: action={harvest_data.get('action')} worker_killed={worker_killed}")
                                                    except Exception as e:
                                                        log_to_file(f"[Bridge] Failed to forward harvest to Engine: {e}")
                                                
                                                # Build dynamic Hub message based on worker lifecycle
                                                if worker_killed:
                                                    hub_result_text = f"[Worker Task Completed (Terminated)]\nResult: {harvest_content}"
                                                else:
                                                    hub_result_text = f"[Worker Task Completed (Active - reuse via launch_as_worker with tab_id={worker_tab_id})]\nResult: {harvest_content}"
                                                
                                                # CRITICAL FIX: Generate a FRESH stream ID for the return-to-Hub injection.
                                                # DO NOT reuse `request_id` because the stream file `streams/{request_id}.ndjson`
                                                # already contains ALL old events from the Hub's FIRST response (which included
                                                # <call:launch_as_worker>). If Bridge polls from offset=0 on the same file,
                                                # it re-parses old tool calls and spawns workers in an infinite loop.
                                                hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                
                                                await stream_client.post(
                                                    "/swarm/external/enqueue",
                                                    json={
                                                        "text": hub_result_text,
                                                        "client_job_id": hub_return_job_id,
                                                        "tab_id": target_tab_id,
                                                        "parent_tab_id": None,
                                                        # CRITICAL FIX: submit_enabled=False prevents the Extension from harvesting
                                                        # the Hub's response and POSTing to /external/harvest. If True, it triggers
                                                        # a feedback loop where 'done' events are repeatedly appended to the stream.
                                                        "submit_enabled": False
                                                    },
                                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                                    timeout=30.0
                                                )
                                                
                                                # DEFER SWITCH to the FRESH Hub stream (not the old one!)
                                                pending_stream_switch = hub_return_job_id
                                                log_to_file(f"[Bridge] Deferred polling target switch to fresh Hub stream {hub_return_job_id} (waiting for Worker stream to finish)")
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue # Skip yielding this tool and keep parsing remaining text
                                            
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{
                                                    "index": 0,
                                                    "delta": {
                                                        "tool_calls": [{
                                                            "index": current_tool_index, "id": f"call_{str(uuid.uuid4())[:8]}", "type": "function",
                                                            "function": {"name": tool_name, "arguments": tool_args}
                                                        }]
                                                    },
                                                    "finish_reason": "tool_calls"
                                                }]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                            current_tool_index += 1
                                        else:
                                            log_to_file(f"[Bridge] Tool call match failed for: {raw_tag[:50]}... Flushing as text.")
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"content": raw_tag}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        processed_tool_positions[sent_position] = tag_end_idx
                                        sent_position += tag_end_idx

                            # Phase 3: Check for done
                            if any(e.get("kind") == "done" for e in events) and job_id not in finished_job_ids:
                                if pending_stream_switch:
                                    log_to_file(f"[Bridge] Stream DONE for {job_id}, executing deferred switch to {pending_stream_switch}")
                                    job_id = pending_stream_switch
                                    pending_stream_switch = None
                                    offset = 0
                                    has_received_data = False
                                    cumulative_buffer = ""
                                    sent_position = 0
                                    processed_tool_positions = {}
                                    in_think_block = False
                                    is_fallback_thinking = False
                                    current_tool_index = 0
                                    continue # Skip yielding [DONE] and start polling the new stream
                                
                                # Flush any remaining buffered characters (e.g., trailing ':') before closing
                                if sent_position < len(cumulative_buffer):
                                    leftover = cumulative_buffer[sent_position:]
                                    if leftover:
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": leftover}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                
                                if pending_checkpoint_intent.strip():
                                    if ":::" not in pending_checkpoint_intent:
                                        log_to_file(f"[Bridge] Unclosed :::checkpoint detected! Returning verbatim text.")
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": pending_checkpoint_intent}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                    else:
                                        intent_text = pending_checkpoint_intent.split(":::")[0].strip()
                                        bridge_settings = get_bridge_settings()
                                        if str(bridge_settings.get("qa_daemon_enabled", True)).lower() != "false":
                                            log_to_file(f"[Bridge] Intercepted :::checkpoint. Spawning QA background task for tab {target_tab_id}.")
                                            try:
                                                from bridge_core.watchdog import _dispatch_qa_task
                                                asyncio.create_task(_dispatch_qa_task(target_tab_id, job_id, intent_text))
                                            except Exception as e:
                                                log_to_file(f"[Bridge] Failed to dispatch QA task: {e}")
                                        else:
                                            log_to_file(f"[Bridge] Intercepted :::checkpoint but QA Daemon is disabled via settings.")
                                            
                                # Universal Parity Check for unclosed ::: blocks (ignore <think> blocks)
                                clean_buf_for_parity = re.sub(r'<think>[\s\S]*?(?:<\/think>|$)', '', cumulative_buffer)
                                if clean_buf_for_parity.count(":::") % 2 != 0:
                                    log_to_file(f"[Bridge] Detected odd number of ::: tags. Queueing system note.")
                                    try:
                                        from swarm_engine import swarm_engine as engine
                                        engine.queue_injection(
                                            target_tab_id,
                                            "(System Note: You emitted an odd number of `:::` tags. You either forgot to open a block (`:::tool <name>`) or forgot to close one (`:::`). If this was meant to be an example in text, you MUST use `:::# <tool_name>` instead!)"
                                        )
                                    except Exception as e:
                                        log_to_file(f"[Bridge] Failed to queue global parity note: {e}")
                                
                                finished_job_ids.add(job_id)
                                log_to_file(f"[Bridge] Stream DONE for {job_id}")
                                chunk = {
                                    "id": request_id, "object": "chat.completion.chunk", 
                                    "created": int(time.time()), "model": model,
                                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
                                }
                                yield f"data: {json.dumps(chunk)}\n\n"
                                yield "data: [DONE]\n\n"
                                
                                # Auto cleanup
                                asyncio.create_task(cleanup_job(job_id))
                                return
                        
                        elif has_received_data and (now - last_event_time > 120.0):
                            log_to_file(f"[Bridge] Job {job_id}: Idle timeout (120s), auto-finishing...")
                            finished_job_ids.add(job_id)
                            chunk = {
                                "id": request_id, "object": "chat.completion.chunk", 
                                "created": int(time.time()), "model": model,
                                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
                            }
                            yield f"data: {json.dumps(chunk)}\n\n"
                            yield "data: [DONE]\n\n"
                            return
                        elif not has_received_data:
                            if now - last_event_time > 300.0:
                                log_to_file(f"[Bridge] Job {job_id}: Fatal idle timeout (300s).")
                                yield "data: [DONE]\n\n"
                                return
                            # Aggressive Cancellation Check (Every 5 seconds while waiting for first bytes)
                            elif int(now - last_event_time) % 5 == 0:
                                try:
                                    status_res = await stream_client.get(
                                        f"/swarm/jobs/status?job_id={job_id}",
                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                    )
                                    if status_res.status_code == 404:
                                        log_to_file(f"[Bridge] Job {job_id}: Not found in engine (Cancelled?). Aborting stream.")
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": "\n\n[System: Task was cancelled by user]"}, "finish_reason": "stop"}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                        yield f"data: {json.dumps({'error': 'Task was cancelled by user'})}\n\n"
                                        yield "data: [DONE]\n\n"
                                        return
                                except Exception as e:
                                    log_to_file(f"[Bridge] Status poll error: {e}")
                                    pass

                                    
                        offset = next_offset

                    except Exception as poll_err:
                        log_to_file(f"[Bridge] Job {job_id}: Stream poll error: {poll_err}")
                        await asyncio.sleep(1.0) # Introduce backoff on error
                        
        if stream:
            return StreamingResponse(sse_generator(is_streaming=True), media_type="text/event-stream")
        else:
            # THE ULTIMATE HYBRID NON-STREAM WRAPPER
            async def wait_for_harvest():
                error_msg = None
                
                # 1. Probe the Stream Generator (Error and Timeout Propagation)
                async for sse_message in sse_generator(is_streaming=False):
                    if sse_message.strip() == "data: [DONE]":
                        break
                        
                    if sse_message.startswith("data: "):
                        try:
                            chunk = json.loads(sse_message[6:])
                            if "error" in chunk:
                                 error_msg = chunk["error"]
                                 break
                        except:
                            pass
                
                # Fail Fast if the stream reported an early error
                if error_msg:
                     log_to_file(f"[Bridge] Non-stream aborted due to early stream error: {error_msg}")
                     return JSONResponse(
                         status_code=500, 
                         content={"error": {"message": f"Browser AI failed: {error_msg}"}}
                     )

                # 2. Collect the Pure Final Harvest via REST
                try:
                    async with httpx.AsyncClient(base_url=base_url) as rest_client:
                        result_res = await rest_client.get(
                            f"/swarm/external/result?task_id={job_id}",
                            headers={"Authorization": f"Bearer {get_app_token()}"}
                        )
                        if result_res.status_code == 200:
                            harvest_data = result_res.json().get("result", "")
                            
                            # JSON Repair just in case it's a tool call dump
                            repaired_data = repair_json(harvest_data)
                            
                            # Final output for OpenAI content must be a string
                            if isinstance(repaired_data, dict):
                                # If it's a structured harvest from Swarm, extract just the engine result
                                if "result" in repaired_data:
                                    final_clean_text = str(repaired_data["result"])
                                else:
                                    final_clean_text = json.dumps(repaired_data, ensure_ascii=False)
                            elif isinstance(repaired_data, list):
                                final_clean_text = json.dumps(repaired_data, ensure_ascii=False)
                            else:
                                final_clean_text = str(repaired_data)
                            
                            # Tách tool calls ra khỏi final_clean_text (Non-streaming tool parse)
                            tool_calls = []
                            content_parts = []
                            last_idx = 0
                            current_tool_index = 0
                            
                            bridge_settings = get_bridge_settings()
                            use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
                            
                            if use_native_grammar:
                                parse_iter = re.finditer(r':::tool\s+([^\n]+)\n([\s\S]*?)\n:::', final_clean_text)
                            else:
                                parse_iter = re.finditer(r'<?call:([\w\-]+)[^>]*?>([\s\S]*?)<\/call(?:[:\w\-]+)?>', final_clean_text)
                                
                            for match in parse_iter:
                                content_parts.append(final_clean_text[last_idx:match.start()])
                                if use_native_grammar:
                                    tool_name = match.group(1).strip()
                                    try:
                                        tool_args = parse_grammar_to_json(match.group(2).strip())
                                    except Exception:
                                        tool_args = "{}"
                                else:
                                    tool_name = match.group(1)
                                    tool_args = repair_json(match.group(2).strip())
                                
                                if tool_name == "set_as_hub":
                                    log_to_file(f"[Bridge] Intercepted set_as_hub. Upgrading Tab {target_tab_id} to HUB.")
                                    asyncio.create_task(
                                        rest_client.post(
                                            "/swarm/tabs/register",
                                            json={"tab_id": target_tab_id, "role": "hub"},
                                            headers={"Authorization": f"Bearer {get_app_token()}"}
                                        )
                                    )
                                    last_idx = match.end()
                                    continue
                                    
                                if tool_name == "launch_as_worker":
                                    bridge_settings = get_bridge_settings()
                                    if not bridge_settings.get("native_sub_agent_enabled", False):
                                        log_to_file("[Bridge] Intercepted launch_as_worker (non-stream) but it is DISABLED in settings.")
                                        content_parts.append("\n\n[System Error]\nThe 'launch_as_worker' tool is currently DISABLED in the Swarm Dashboard. Do not attempt to use it again.")
                                        last_idx = match.end()
                                        continue
                                        
                                    # Parse args early
                                    ns_args = {}
                                    try:
                                        ns_args = json.loads(tool_args)
                                    except:
                                        pass
                                    ns_task_prompt = ns_args.get("task", str(tool_args))
                                    ns_reuse_tab_id = ns_args.get("tab_id", None)
                                    
                                    # Fallback: Extract tab_id via regex if JSON failed
                                    if ns_reuse_tab_id is None:
                                        tab_id_match = re.search(r'"tab_id"\s*:\s*(\d+)', str(tool_args))
                                        if tab_id_match:
                                            ns_reuse_tab_id = int(tab_id_match.group(1))
                                            log_to_file(f"[Bridge] Fallback regex extracted ns_reuse_tab_id: {ns_reuse_tab_id}")
                                            
                                    ns_one_shot = False  # Force disable until kill logic is fixed
                                    
                                    if ns_reuse_tab_id is not None:
                                        try:
                                            ns_reuse_tab_id = int(ns_reuse_tab_id)
                                        except (ValueError, TypeError):
                                            ns_reuse_tab_id = None
                                    
                                    log_to_file(f"[Bridge] Intercepted launch_as_worker in non-stream. reuse_tab={ns_reuse_tab_id} one_shot={ns_one_shot}")
                                    
                                    async def provision_and_enqueue_ns(hub_id, _task_prompt, _reuse_tab_id, _one_shot, _sub_job_id):
                                        try:
                                            async with httpx.AsyncClient(base_url=base_url) as bg_client:
                                                await bg_client.post(
                                                    "/swarm/tabs/register",
                                                    json={"tab_id": hub_id, "role": "hub"},
                                                    headers={"Authorization": f"Bearer {get_app_token()}"}
                                                )
                                                
                                                # Reuse existing tab or provision new
                                                if _reuse_tab_id:
                                                    new_worker_id = _reuse_tab_id
                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id} (non-stream)")
                                                else:
                                                    bridge_settings = get_bridge_settings()
                                                    new_worker_id = await _provision_new_tab(
                                                        bg_client,
                                                        role="backend-os-browser",
                                                        enable_stream_sync=False,
                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                    )
                                                
                                                if new_worker_id:
                                                    log_to_file(f"[Bridge] Worker tab {new_worker_id} ready. Enqueueing task...")
                                                    
                                                    # Build worker-specific system prompt: same 3rd-party tools but NO set_as_hub/launch_as_worker (prevent recursion)
                                                    worker_tool_guidance = build_tool_guidance(tools, include_swarm_tools=False)
                                                    worker_system_context = f"[STRICT TOOL & SYNTAX DEFINITIONS]\n{system_msg}" if system_msg else ""
                                                    
                                                    full_harvest_instruction = f"[CRITICAL WORKER DIRECTIVE]\n- No normal text chat. \n- You MUST use `swarmExternalHarvest` tool to submit result.\n- PROHIBITION: Do NOT call `swarmExternalHarvest` in parallel with other tools. It must be the ONLY tool called in your final response.\n- YOUR JOB ID: {_sub_job_id}\nSubmit like this: <call:swarmExternalHarvest>{{\"job_id\": \"{_sub_job_id}\", \"content\": \"...\"}}</call:swarmExternalHarvest>"
                                                    
                                                    if _reuse_tab_id:
                                                        augmented_prompt = f"[TURN INPUT]\n{_task_prompt}\n\n(System Note: For this task, use job_id: {_sub_job_id}. Do NOT call `swarmExternalHarvest` in parallel with other tools.)"
                                                    else:
                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                                    
                                                    enqueue_payload = {
                                                        "text": augmented_prompt,
                                                        "client_job_id": _sub_job_id,
                                                        "tab_id": new_worker_id,
                                                        "parent_tab_id": hub_id,
                                                        "submit_enabled": False,
                                                        "one_shot": _one_shot
                                                    }
                                                    await bg_client.post(
                                                        "/swarm/external/enqueue",
                                                        json=enqueue_payload,
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0
                                                    )
                                                    log_to_file(f"[Bridge] Task enqueued for worker {new_worker_id}.")
                                                else:
                                                    log_to_file(f"[Bridge] Failed to provision worker tab.")
                                        except Exception as e:
                                            log_to_file(f"[Bridge] Background spawn worker error: {e}")

                                    sub_job_id = f"sub-{str(uuid.uuid4())[:8]}" # generated early so we can respond
                                    asyncio.create_task(provision_and_enqueue_ns(target_tab_id, ns_task_prompt, ns_reuse_tab_id, ns_one_shot, sub_job_id))
                                    
                                    fake_msg = f"\n[SWARM KERNEL: Worker task dispatched successfully. To read the final result later, read the file: .gpt-agent/swarm/handoffs/worker_{sub_job_id}.md]\n"
                                    content_parts.append(fake_msg)
                                    last_idx = match.end()
                                    continue
                                    
                                tool_calls.append({
                                    "index": current_tool_index,
                                    "id": f"call_{str(uuid.uuid4())[:8]}",
                                    "type": "function",
                                    "function": {"name": tool_name, "arguments": tool_args}
                                })
                                current_tool_index += 1
                                last_idx = match.end()
                            
                            content_parts.append(final_clean_text[last_idx:])
                            cleaned_content = "".join(content_parts).strip() or None
                            
                            log_to_file(f"[Bridge] Non-stream harvest success. Length: {len(final_clean_text)}. Extracted {len(tool_calls)} tools.")
                            
                            message_obj = {"role": "assistant", "content": cleaned_content}
                            if tool_calls:
                                message_obj["tool_calls"] = tool_calls
                                finish_reason = "tool_calls"
                            else:
                                finish_reason = "stop"
                            
                            return {
                                "id": request_id, 
                                "object": "chat.completion", 
                                "created": int(time.time()),
                                "model": model,
                                "choices": [{
                                    "index": 0, 
                                    "message": message_obj, 
                                    "finish_reason": finish_reason
                                }]
                            }
                        else:
                            err_txt = result_res.text
                            log_to_file(f"[Bridge] Non-stream harvest failed: HTTP {result_res.status_code} - {err_txt}")
                            return JSONResponse(
                                status_code=500, 
                                content={"error": {"message": "Harvest Result Sync Failed. Tab might have crashed."}}
                            )
                except Exception as e:
                     log_to_file(f"[Bridge] Non-stream harvest fetch error: {str(e)}")
                     return JSONResponse(
                         status_code=500, 
                         content={"error": {"message": f"Harvest Fetch Error: {str(e)}"}}
                     )

            return await wait_for_harvest()

async def cleanup_job(job_id: str):
    await asyncio.sleep(60)
    finished_job_ids.discard(job_id)

log_to_file("--- BRIDGE ROUTER ACTIVATED ---")
