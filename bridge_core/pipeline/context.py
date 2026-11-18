from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from fastapi import Request

@dataclass
class PipelineContext:
    request: Request
    body: Dict[str, Any] = field(default_factory=dict)
    messages: List[Dict[str, Any]] = field(default_factory=list)
    stream: bool = False
    model: str = "backend-os-browser"
    tools: List[Dict[str, Any]] = field(default_factory=list)
    # ``tools`` is the raw client-owned execution registry.  Provider-facing
    # prompting/discovery must use this separate projection so MCP-backed client
    # schemas can be hidden without breaking client execution/correlation.
    provider_tools: List[Dict[str, Any]] = field(default_factory=list)
    provider_visible_client_tool_indices: Optional[List[int]] = None
    mcp_server_catalog: List[Dict[str, Any]] = field(default_factory=list)
    mcp_projection_status: str = "not_requested"
    bridge_settings: Dict[str, Any] = field(default_factory=dict)
    plugin_configs: Dict[str, Any] = field(default_factory=dict)
    
    # Processed Data
    system_msg: str = ""
    last_user_message: str = ""
    last_raw: Any = None
    last_raw_is_tool_result: bool = False
    last_raw_is_native_tool_result_frame: bool = False
    # Ordered, per-call raw tool-result records retained before the normalized
    # aggregate payload is built. Oversized ChatGPT artifacts use this mapping
    # so the model can choose one tool result without losing call identity.
    tool_result_artifact_entries: List[Dict[str, Any]] = field(default_factory=list)
    tool_result_grammar_reminder_enabled: bool = False
    tool_result_standalone_boundary_reminder_enabled: bool = False
    image_payloads: List[str] = field(default_factory=list)
    request_id: str = ""
    # Prevent a 404/re-provision prompt rebuild from counting or injecting the
    # same client turn twice.
    client_turn_counted: bool = False
    auto_compaction_prompt: str = ""
    # Pointer metadata for an oversized ChatGPT tool result.  The result stays
    # complete on disk; the model chooses whether to use its declared read
    # capability to fetch the manifest/parts.
    tool_result_artifact_manifest_path: str = ""
    tool_result_artifact_id: str = ""
    tool_result_artifact_part_count: int = 0
    tool_result_artifact_total_chars: int = 0
    tool_result_artifact_total_bytes: int = 0
    tool_result_artifact_error: str = ""
    chatgpt_account_tier: str = ""
    tool_result_inline_limit: int = 0
    tool_result_part_bytes: int = 0
    
    # Proxy / Routing
    target_provider_plugin: Optional[Dict[str, Any]] = None
    route_mode: str = "extension"
    # Optional request-scoped Electron routing selectors.  Empty values retain
    # the legacy global preferred-provider route.
    requested_profile_id: Optional[str] = None
    requested_provider: Optional[str] = None
    target_tab_id: Optional[int] = None
    actual_enqueue_tab_id: Optional[int] = None
    # Dispatch semantics for the provider-host pacing gate. ``paced`` is a
    # fresh client turn, ``continuation`` is a correlated role=tool follow-up
    # inside the same logical turn, and ``feedback`` is an internal parser/
    # grammar correction.  Keep this explicit instead of inferring again in
    # the dispatcher where tool-call correlation context has already been lost.
    client_pacing_mode: str = "paced"
    is_hijacked: bool = False
    is_new_tab: bool = False
    tools_changed: bool = False
    prompt_contract_changed: bool = False
    is_second_turn_inject: bool = False
    
    # Built Prompt
    final_prompt: str = ""
    
    # Kernel Job
    job_id: str = ""
    # Deferred client-tool continuation reuses the provider job/MCP call that
    # emitted the OpenAI tool_call.  It must never create a second browser
    # composer submission.
    attach_existing_provider_job: bool = False
    stream_resume_offset: int = 0
    conversation_key: str = ""
    qa_gate_claim_id: Optional[str] = None
    qa_gate_prompt: str = ""
    # Snapshotted when the browser task is prepared so the Dashboard changing a
    # setting cannot alter an already-active client stream.
    provider_response_wait_timeout_ms: Optional[int] = None

    def should_proxy_to_provider(self) -> bool:
        return self.target_provider_plugin is not None and self.target_provider_plugin.get("provider", {}).get("api_base") is not None
