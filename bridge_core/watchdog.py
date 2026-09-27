import os
import re
import uuid
import asyncio
import httpx
from typing import Any, Optional
from bridge_core.auth import get_app_token, get_base_url
from bridge_core.logger import log_to_file
from bridge_core.pipeline.worker_handoff import build_worker_handoff_instruction
from bridge_core.prompt_formatter import build_tool_guidance
from bridge_core.utils import extract_fallback_model_from_plugin, validate_safe_url

HANDOFFS_DIR = os.path.join(".gpt-agent", "swarm", "handoffs")
os.makedirs(HANDOFFS_DIR, exist_ok=True)

QA_SYSTEM_PROMPT = """You are the QA Daemon (Shadow LLM).
The Main LLM just reached a milestone: 
[INTENT: {intent}]

Your task:
1. EXPLORE: You have full autonomy. Do not just blindly run a single command. Use `run_command` (e.g. `git diff HEAD`), `view_file`, `grep_search`, and especially the `codegraph` skill to fully understand what the Main LLM has changed.
2. INVESTIGATE: Trace dependencies. If a function changed, did they update the callers? If a new feature was added, does it break existing architecture, state management, or UI?
3. REVIEW: Look for logical bugs, security issues, edge cases, or architectural flaws based on your deep investigation.
4. REPORT: Once you finish your investigation, submit the final report using the worker handoff directive appended below.
   - IMPORTANT: If the code is perfectly fine and has NO issues, your report MUST simply be `[PASS]`. Do not output anything else.
   - If there are issues, write a clear Markdown report pointing out the bugs, why they happen, and the affected files.
"""

def build_qa_worker_prompt(
    intent_text: str,
    job_id: str,
    tools: Optional[list[dict[str, Any]]] = None,
    use_native_grammar: Optional[bool] = None,
    include_handoff: bool = True,
) -> str:
    """Build a self-contained QA prompt for a newly provisioned worker tab."""
    if use_native_grammar is None:
        from bridge_core.settings_manager import get_bridge_settings
        use_native_grammar = bool(get_bridge_settings().get("use_native_grammar_protocol", False))

    tool_guidance = build_tool_guidance(
        tools or [],
        include_swarm_tools=False,
        include_worker_handoff=include_handoff,
    )
    handoff = build_worker_handoff_instruction(job_id, use_native_grammar) if include_handoff else ""
    return (
        QA_SYSTEM_PROMPT.format(intent=intent_text)
        + tool_guidance
        + ("\n\n" + handoff if handoff else "")
    )


async def _dispatch_qa_task(
    target_tab_id: int,
    hub_job_id: str,
    intent_text: str,
    tools: Optional[list[dict[str, Any]]] = None,
):
    """
    Called by openai_bridge when :::checkpoint is intercepted.
    Spawns an autonomous QA worker via Swarm API.
    """
    base_url = get_base_url()
    app_token = get_app_token()
    
    # Stateless IPC Routing: Embed the tab_id into the job_id!
    # Engine will output: worker_qa_tab_{target_tab_id}_{uuid}.md
    qa_job_id = f"qa_tab_{target_tab_id}_{str(uuid.uuid4())[:8]}"
    
    try:
        from openai_bridge import _provision_new_tab, get_bridge_settings
        bridge_settings = get_bridge_settings()
        qa_provider = bridge_settings.get("qa_daemon_provider", "deepseek")
        qa_action = bridge_settings.get("qa_daemon_provider_action", "")
        
        # Check if this is an API Plugin (Direct execution)
        api_plugin = next((p for p in bridge_settings.get("plugins", []) if p.get("id") == qa_provider), None)
        direct_api = bool(api_plugin and (api_plugin.get("endpoints") or api_plugin.get("execute_endpoint")))
        
        augmented_prompt = build_qa_worker_prompt(
            intent_text,
            qa_job_id,
            tools=tools,
            use_native_grammar=bool(bridge_settings.get("use_native_grammar_protocol", False)),
            # Direct API providers receive the report through this function;
            # they must not be instructed to emit a browser-worker harvest call.
            include_handoff=not direct_api,
        )
        
        if direct_api:
            log_to_file(f"[Watchdog] Provider '{qa_provider}' is an API Plugin. Using Direct API Call for QA Task {qa_job_id}...")
            
            target_url = api_plugin.get("execute_endpoint")
            exec_format = api_plugin.get("execute_format", "generic")
            exec_method = "POST"
            
            if not target_url and "endpoints" in api_plugin:
                if not qa_action or qa_action not in api_plugin["endpoints"]:
                    qa_action = next(iter(api_plugin["endpoints"].keys()), "")
                
                if qa_action in api_plugin["endpoints"]:
                    ep_config = api_plugin["endpoints"][qa_action]
                    target_url = f"{api_plugin.get('base_url', '')}{ep_config.get('path', '')}"
                    exec_format = ep_config.get("format", "generic")
                    exec_method = ep_config.get("method", "POST").upper()
                
            if not target_url:
                log_to_file(f"[Watchdog] Could not resolve endpoint for plugin {qa_provider} action {qa_action}")
                return
            
            fallback_model = extract_fallback_model_from_plugin(api_plugin)
                
            if exec_format == "openai":
                payload = {
                    "model": api_plugin.get("model", fallback_model),
                    "messages": [{"role": "user", "content": augmented_prompt}],
                    "stream": False
                }
            else:
                payload = {"prompt": augmented_prompt}
            
            headers = {"Authorization": f"Bearer {app_token}"}
            
            if not validate_safe_url(target_url, allow_local=True):
                log_to_file(f"[Watchdog] SECURITY WARNING: Blocked SSRF attempt to {target_url}")
                return
            
            async with httpx.AsyncClient() as direct_client:
                try:
                    if exec_method in ["GET", "HEAD"]:
                        res = await direct_client.request(exec_method, target_url, headers=headers, timeout=120.0)
                    else:
                        res = await direct_client.request(exec_method, target_url, json=payload, headers=headers, timeout=120.0)
                    if res.status_code == 200:
                        if exec_format == "openai":
                            data = res.json()
                            content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                        else:
                            content = res.text
                            
                        from swarm_engine import swarm_engine as engine
                        with engine.lock:
                            engine.qa_handoffs.append({"job_id": qa_job_id, "content": content})
                        log_to_file(f"[Watchdog] Direct API Call finished. QA report passed to memory.")
                    else:
                        log_to_file(f"[Watchdog] Direct API Call failed with status {res.status_code}: {res.text}")
                except Exception as ex:
                    log_to_file(f"[Watchdog] Direct API Request error: {ex}")
            return

        async with httpx.AsyncClient(base_url=base_url) as client:
            # 1. Provision a Swarm Worker tab for QA
            new_worker_id = await _provision_new_tab(
                client,
                role="qa_worker",
                enable_stream_sync=False, # Background task, no streaming to UI
                provider=qa_provider
            )
            
            if not new_worker_id:
                log_to_file(f"[Watchdog] Failed to provision QA Worker for tab {target_tab_id}")
                return
                
            log_to_file(f"[Watchdog] Dispatched QA Task {qa_job_id} to worker tab {new_worker_id}")
            
            # 2. Enqueue the autonomous prompt
            enqueue_payload = {
                "text": augmented_prompt,
                "client_job_id": qa_job_id,
                "tab_id": new_worker_id,
                "parent_tab_id": target_tab_id,
                # QA completion is delivered through /external/harvest. It
                # must not be muted, otherwise the watchdog never receives
                # the report and the one-shot worker remains unobserved.
                "submit_enabled": True,
                "one_shot": True
            }
            
            await client.post(
                "/v1/swarm/external/enqueue",
                json=enqueue_payload,
                headers={"Authorization": f"Bearer {app_token}"},
                timeout=30.0
            )
            
    except Exception as e:
        log_to_file(f"[Watchdog] Error dispatching QA: {e}")


async def start_qa_watchdog():
    """
    Background loop that polls the handoffs directory for QA reports.
    Injects feedback into the Main LLM if errors are found.
    """
    log_to_file("[Watchdog] QA Watchdog Daemon started.")
    
    # Local import to prevent circular dependency
    from swarm_engine import swarm_engine as engine
    
    qa_file_pattern = re.compile(r'worker_qa_tab_(\d+)_(.*)\.md')
    
    while True:
        await asyncio.sleep(2.0)
        
        try:
            # Safely get all pending reports
            with engine.lock:
                reports = list(engine.qa_handoffs)
                engine.qa_handoffs.clear()
                
            for report in reports:
                qa_job_id = report.get("job_id", "")
                report_content = report.get("content", "").strip()
                
                # Extract tab_id from job_id: qa_tab_<target_tab_id>_...
                match = re.search(r'qa_tab_(\d+)_', qa_job_id)
                if not match:
                    continue
                    
                target_tab_id = int(match.group(1))
                
                # Check if the tab is idle
                tab = engine.tabs.get(target_tab_id)
                if not tab:
                    # Tab doesn't exist anymore, just drop the orphan report
                    continue
                    
                # We consider the tab idle if it's not busy generating a response
                if tab.status == "busy":
                    # Put it back to be processed later, but with a retry count to prevent memory leaks
                    retry_count = report.get("retry_count", 0) + 1
                    if retry_count > 150:
                        log_to_file(f"[Watchdog] QA report for tab {target_tab_id} dropped after 150 retries (Tab permanently busy).")
                        continue
                    report["retry_count"] = retry_count
                    with engine.lock:
                        engine.qa_handoffs.append(report)
                    continue # Wait for it to finish its current turn
                    
                # Process the verdict
                if "[PASS]" in report_content:
                    log_to_file(f"[Watchdog] QA Passed for tab {target_tab_id}. Waking up Main LLM.")
                    # Inject Green-light
                    engine.queue_injection(
                        target_tab_id, 
                        "[SYSTEM: Checkpoint QA Passed. Auto-continue with your next tasks.]"
                    )
                else:
                    log_to_file(f"[Watchdog] QA Failed for tab {target_tab_id}. Injecting report.")
                    # Inject Bug Report and instruct it to re-checkpoint
                    injection_msg = (
                        f"[QA SYSTEM NOTIFICATION]\nBugs were found in your recent checkpoint:\n\n{report_content}\n\n"
                        f"Vui lòng sửa các lỗi trên và gọi lại thẻ :::checkpoint để tôi kiểm tra lại. Nếu tôi không phản hồi hoặc báo PASS, nghĩa là code đã an toàn để bạn tiếp tục công việc."
                    )
                    engine.queue_injection(
                        target_tab_id, 
                        injection_msg
                    )
                
        except Exception as loop_err:
            log_to_file(f"[Watchdog] Loop error: {loop_err}")
