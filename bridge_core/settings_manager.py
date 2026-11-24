import copy
import json
import os
import re
import sys
import threading
import uuid
from typing import Dict, Any, Optional

from .logger import log_to_file
from .native_grammar_profiles import (
    DEFAULT_NATIVE_GRAMMAR_PROFILE_ID,
    NATIVE_GRAMMAR_SYNTAX_BETA,
    NATIVE_GRAMMAR_SYNTAX_STANDARD,
    NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME,
    NativeGrammarProfileError,
    get_native_grammar_profile_metadata,
    normalize_native_grammar_syntax_version,
    validate_native_grammar_syntax_version,
)
from .response_wait_policy import (
    DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS,
    normalize_provider_response_wait_timeout_ms,
)

BRIDGE_SETTINGS_FILE = "bridge_settings.json"
BRIDGE_SETTINGS_DEFAULT_FILE = "bridge_settings.default.json"
BRIDGE_SETTINGS_SCHEMA_KEY = "bridge_settings_schema_version"
BRIDGE_SETTINGS_SCHEMA_VERSION = 4
_settings_cache_lock = threading.RLock()
_settings_cache = None
MAX_BACKEND_SYSTEM_PROMPT_CHARS = 50000
MAX_CLIENT_OVERRIDE_PROMPT_CHARS = 50000
ELECTRON_HOST_SECRET_KEY = "electron_browser_host_token"
PROMPT_OVERRIDE_PROVIDERS = ("chatgpt", "gemini", "deepseek", "qwen")
DEFAULT_PROVIDER_PROMPT_OVERRIDES = {
    provider: {
        "enabled": False,
        "backend_system_prompt": "",
        "client_override_prompt": "",
    }
    for provider in PROMPT_OVERRIDE_PROVIDERS
}
MAX_TOOL_RESULT_GRAMMAR_REMINDER_CHARS = 1000
DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER = (
    "[Tool grammar reminder] Use exactly the active tool-call grammar established at the beginning."
)
DEFAULT_CONTEXT_COMPACTION_TURN_THRESHOLD = 100
MIN_CONTEXT_COMPACTION_TURN_THRESHOLD = 1
MAX_CONTEXT_COMPACTION_TURN_THRESHOLD = 10000

_LEGACY_FRESH_CLIENT_DEFAULTS = {
    "chatgpt_client_tool_result_mode": "browser_continuation",
    "backendos_connector_display_name": "Codex Native2",
    "deepseek_deepthink": False,
}
_CURRENT_FRESH_CLIENT_DEFAULTS = {
    "chatgpt_client_tool_result_mode": "mcp_deferred_result",
    "backendos_connector_display_name": "backend os",
    "deepseek_deepthink": True,
}
_LEGACY_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS = 120_000
_LEGACY_NATIVE_GRAMMAR_BATCH_DEFAULTS = {
    "native_hub_agent_enabled": False,
    "block_client_delegation_when_hub_disabled": True,
    "native_sub_agent_enabled": False,
    "native_context_compaction_enabled": True,
    "context_compaction_turn_threshold": 50,
    "qa_daemon_enabled": False,
    "qa_worker_reuse_enabled": True,
    "use_native_grammar_protocol": True,
    "use_native_grammar_batch_mode": True,
    "tool_result_grammar_reminder_enabled": True,
    "use_output_compression": True,
    "aecon_compress_result": True,
    "aecon_compress_error": True,
    "vision_fallback_enabled": False,
}

# DEFAULT_BRIDGE_SETTINGS acts as a fallback/safety net.
# Values here are used ONLY if `bridge_settings.json` is missing or missing keys.
# For example, `preferred_provider` is dynamically set via the Chrome Extension Dashboard UI.
DEFAULT_BRIDGE_SETTINGS: Dict[str, Any] = {
    BRIDGE_SETTINGS_SCHEMA_KEY: BRIDGE_SETTINGS_SCHEMA_VERSION,
    "inject_line_numbers": False,
    "image_analysis_policy_enabled": True,
    "auto_provision_on_missing": True,
    "backend_system_prompt_enabled": False,
    "backend_system_prompt_second_turn_enabled": False,
    "backend_system_prompt_explain_merge_enabled": True,
    "backend_system_prompt": "",
    # Provider-specific execution profiles are internal policy layers. The
    # user-facing BackendOS prompt remains an independent custom prompt.
    "gemini_prompt_profile_enabled": True,
    # Internal-only Gemini runtime handoff. No Dashboard control is exposed;
    # it remains an optional code/settings boundary for maintenance and rollback.
    "gemini_runtime_opening_enabled": True,
    # When enabled, only newly provisioned Gemini tabs receive the provider
    # bootstrap action that opens Temporary Chat. Existing/manual tabs are not
    # mutated, and every other provider remains unchanged.
    "gemini_initial_chat_draft_enabled": True,
    "deepseek_mode": "default",
    "deepseek_deepthink": True,
    "override_client_instructions": False,
    "client_override_prompt": "",
    # Per-provider prompt settings are opt-in. Existing installations keep the
    # shared prompt behavior until a provider override is explicitly enabled.
    "provider_prompt_overrides": DEFAULT_PROVIDER_PROMPT_OVERRIDES,
    "preferred_provider": "deepseek",
    # Electron/CDP provider transport is explicit and OFF by default. The
    # Extension remains the compatibility transport until a provider canary is
    # proven with live evidence.
    "electron_browser_host_enabled": False,
    "electron_provider_mode": "extension",
    "electron_browser_host_url": "http://127.0.0.1:3220",
    "electron_provider_worker_ids": {"gemini": 910001, "deepseek": 910002, "chatgpt": 910003, "qwen": 910004},
    "chatgpt_hub_enabled": False,
    # Direct ChatGPT client-tool result lifecycle. Deferred MCP completion
    # is the default for fresh clients; browser continuation remains available
    # and is pinned per emitted call so changing the Dashboard cannot reroute
    # in-flight work.
    "chatgpt_client_tool_result_mode": "mcp_deferred_result",
    # ChatGPT browser model control is opt-in. Existing settings files that
    # predate this field normalize to auto, so stale historical defaults do not
    # force a model that may no longer exist in the live ChatGPT picker.
    "chatgpt_model_control_mode": "auto",
    "chatgpt_model": "",
    "chatgpt_reasoning_effort": "high",
    "gemini_model": "gemini-2.0-flash",
    "backendos_connector_display_name": "backend os",
    "gemini_mcp_enabled": False,
    "gemini_file_upload_enabled": True,
    "gemini_multi_block_tool_enabled": True,
    "deepseek_file_upload_enabled": True,
    "deepseek_multi_block_tool_enabled": True,
    "qwen_model": "default",
    "qwen_thinking_enabled": True,
    "qwen_search_enabled": False,
    "qwen_temporary_chat_enabled": False,
    "qwen_file_upload_enabled": True,
    "qwen_multi_block_tool_enabled": True,
    # MCP-Scanner remains a separate local service. BackendOS only consumes
    # its versioned REST contract; bearer credentials stay environment-only.
    "mcp_scanner_integration_enabled": True,
    "mcp_scanner_base_url": "http://127.0.0.1:38450/api/v1",
    "mcp_scanner_timeout_ms": 10000,
    "mcp_scanner_include_disabled": False,
    "mcp_scanner_auto_enable": False,
    # Fresh-client optional defaults mirror the current non-secret dashboard
    # policy. Existing bridge_settings.json values still take precedence.
    "native_hub_agent_enabled": False,
    "block_client_delegation_when_hub_disabled": True,
    "native_sub_agent_enabled": False,
    "native_context_compaction_enabled": True,
    "context_compaction_turn_threshold": 50,
    "qa_daemon_enabled": False,
    "qa_worker_reuse_enabled": True,
    # Automatic context handoff counts completed client round trips, not tokens.
    "use_native_grammar_protocol": True,
    "use_native_grammar_batch_mode": False,
    # Optional short reminder appended after a tool-result turn so models
    # re-enter the active tool grammar without changing the result payload.
    "tool_result_grammar_reminder_enabled": True,
    "tool_result_grammar_reminder_prompt": DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER,
    # Optional compatibility fallback for result envelopes that already carry
    # OpenAI-shaped tool_calls instead of the configured native/XML grammar.
    # Keep disabled by default until a caller explicitly opts into that wire format.
    "nonstream_tool_call_fallback_enabled": False,
    # New clients default to the registry's Unicode Frame (v4) profile.
    # Legacy/corrupt read-path values still fall back to Standard (v1).
    "native_grammar_syntax_version": DEFAULT_NATIVE_GRAMMAR_PROFILE_ID,
    "use_output_compression": True,
    "aecon_compress_result": True,
    "aecon_compress_error": True,
    "vision_fallback_enabled": False,
    # Backend-owned idle window for a browser provider that has not produced
    # any real stream output yet. This is deliberately not a retry policy.
    "provider_response_wait_timeout_ms": DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS,
    # Optional exact Electron worker target. When set, Electron routing uses
    # this worker tab instead of selecting the first idle worker for the
    # preferred provider.
    "preferred_provider_worker_tab_id": None,
}


def _migrate_legacy_bridge_settings(
    raw_settings: Optional[Dict[str, Any]],
) -> tuple[Dict[str, Any], bool]:
    """Upgrade known generated defaults without clobbering custom choices.

    Releases before the fresh-defaults change persisted all three historical
    defaults into ``bridge_settings.json``. Packaged upgrades intentionally
    preserve that user-owned file, so changing only ``DEFAULT_BRIDGE_SETTINGS``
    cannot affect those installations. Treat the exact historical triplet as a
    legacy generated baseline. Schema-1 clients that still carry that current
    triplet plus the historical 120s provider wait are likewise treated as the
    generated baseline for the wait-policy migration. Schema versions before 3
    used Native Grammar batch mode ON as part of a known generated optional-
    settings bundle; schema 3 migrates only that intact bundle OFF once so
    upgraded clients receive the new policy without rewriting customized bundles.
    """

    settings = dict(raw_settings or {})
    try:
        schema_version = int(settings.get(BRIDGE_SETTINGS_SCHEMA_KEY, 0) or 0)
    except (TypeError, ValueError):
        schema_version = 0

    if schema_version >= BRIDGE_SETTINGS_SCHEMA_VERSION:
        return settings, False

    migrated = False
    migrated_legacy_baseline = False
    if schema_version < 1:
        migrated_legacy_baseline = all(
            settings.get(key) == expected
            for key, expected in _LEGACY_FRESH_CLIENT_DEFAULTS.items()
        )
        if migrated_legacy_baseline:
            settings.update(_CURRENT_FRESH_CLIENT_DEFAULTS)
            migrated = True

    current_fresh_baseline = all(
        settings.get(key) == expected
        for key, expected in _CURRENT_FRESH_CLIENT_DEFAULTS.items()
    )
    if (
        schema_version < 2
        and (schema_version >= 1 or migrated_legacy_baseline)
        and current_fresh_baseline
        and settings.get("provider_response_wait_timeout_ms")
        == _LEGACY_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    ):
        settings["provider_response_wait_timeout_ms"] = (
            DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
        )
        migrated = True

    legacy_native_batch_baseline = all(
        settings.get(key) == expected
        for key, expected in _LEGACY_NATIVE_GRAMMAR_BATCH_DEFAULTS.items()
    )
    if schema_version < 3 and legacy_native_batch_baseline:
        settings["use_native_grammar_batch_mode"] = False
        migrated = True

    # The multi-block setting was introduced with OFF as its default. Version
    # 4 changes that default to ON for upgraded installations as well as fresh
    # ones. A legacy false value is therefore treated as the old generated
    # default once; an explicit opt-out saved after this migration is versioned
    # and remains false on subsequent loads.
    if schema_version == 3 and "gemini_multi_block_tool_enabled" in settings:
        if settings.get("gemini_multi_block_tool_enabled") is False:
            settings["gemini_multi_block_tool_enabled"] = True
            migrated = True

    # Mark the normalized in-memory representation as current. The loader only
    # persists this marker automatically when a generated default was actually
    # migrated; customized files remain untouched on disk until the user saves.
    settings[BRIDGE_SETTINGS_SCHEMA_KEY] = BRIDGE_SETTINGS_SCHEMA_VERSION
    return settings, migrated


def _normalize_bridge_settings(raw_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    settings, _ = _migrate_legacy_bridge_settings(raw_settings)
    # The host bearer token belongs only in the Electron launch environment;
    # never expose or persist it through bridge_settings.json.
    settings.pop(ELECTRON_HOST_SECRET_KEY, None)
    for key, default_value in DEFAULT_BRIDGE_SETTINGS.items():
        settings.setdefault(key, default_value)

    settings["inject_line_numbers"] = settings.get("inject_line_numbers") is not False
    settings["image_analysis_policy_enabled"] = settings.get("image_analysis_policy_enabled") is not False
    settings["auto_provision_on_missing"] = settings.get("auto_provision_on_missing") is True
    settings["backend_system_prompt_enabled"] = settings.get("backend_system_prompt_enabled") is True
    settings["backend_system_prompt_second_turn_enabled"] = settings.get("backend_system_prompt_second_turn_enabled") is True
    settings["backend_system_prompt_explain_merge_enabled"] = settings.get("backend_system_prompt_explain_merge_enabled") is not False
    settings["override_client_instructions"] = settings.get("override_client_instructions") is True
    raw_provider_prompt_overrides = settings.get("provider_prompt_overrides")
    normalized_provider_prompt_overrides = {}
    for provider in PROMPT_OVERRIDE_PROVIDERS:
        raw_override = (
            raw_provider_prompt_overrides.get(provider)
            if isinstance(raw_provider_prompt_overrides, dict)
            else None
        )
        raw_override = raw_override if isinstance(raw_override, dict) else {}
        backend_prompt = raw_override.get("backend_system_prompt") or ""
        if not isinstance(backend_prompt, str):
            backend_prompt = str(backend_prompt)
        client_override_prompt = raw_override.get("client_override_prompt") or ""
        if not isinstance(client_override_prompt, str):
            client_override_prompt = str(client_override_prompt)
        normalized_provider_prompt_overrides[provider] = {
            "enabled": raw_override.get("enabled") is True,
            "backend_system_prompt": backend_prompt[:MAX_BACKEND_SYSTEM_PROMPT_CHARS],
            "client_override_prompt": client_override_prompt[:MAX_CLIENT_OVERRIDE_PROMPT_CHARS],
        }
    settings["provider_prompt_overrides"] = normalized_provider_prompt_overrides
    settings["native_hub_agent_enabled"] = settings.get("native_hub_agent_enabled") is not False
    settings["block_client_delegation_when_hub_disabled"] = settings.get("block_client_delegation_when_hub_disabled") is True
    settings["native_sub_agent_enabled"] = settings.get("native_sub_agent_enabled") is True
    settings["qa_daemon_enabled"] = settings.get("qa_daemon_enabled") is True
    settings["qa_worker_reuse_enabled"] = settings.get("qa_worker_reuse_enabled") is True
    settings["vision_fallback_enabled"] = settings.get("vision_fallback_enabled") is True
    settings["electron_browser_host_enabled"] = settings.get("electron_browser_host_enabled") is True
    raw_electron_mode = str(settings.get("electron_provider_mode") or "extension").strip().lower()
    settings["electron_provider_mode"] = raw_electron_mode if raw_electron_mode in {"extension", "electron", "dual_shadow"} else "extension"
    host_url = settings.get("electron_browser_host_url") or DEFAULT_BRIDGE_SETTINGS["electron_browser_host_url"]
    settings["electron_browser_host_url"] = str(host_url).strip()[:512]
    raw_worker_ids = settings.get("electron_provider_worker_ids")
    default_worker_ids = DEFAULT_BRIDGE_SETTINGS["electron_provider_worker_ids"]
    worker_ids = {}
    if isinstance(raw_worker_ids, dict):
        provider_names = list(default_worker_ids)
        provider_names.extend(
            provider
            for provider in raw_worker_ids
            if isinstance(provider, str)
            and provider not in default_worker_ids
            and re.fullmatch(r"[a-z0-9_-]{1,32}", provider.strip().lower())
        )
        for raw_provider in provider_names:
            provider = str(raw_provider).strip().lower()
            fallback = default_worker_ids.get(provider)
            try:
                value = int(raw_worker_ids.get(raw_provider, fallback))
            except (TypeError, ValueError):
                value = fallback
            if value is None:
                continue
            worker_ids[provider] = max(1, min(2_147_483_647, value))
    else:
        worker_ids = dict(default_worker_ids)
    settings["electron_provider_worker_ids"] = worker_ids
    settings["native_context_compaction_enabled"] = settings.get("native_context_compaction_enabled") is not False
    settings["provider_response_wait_timeout_ms"] = (
        normalize_provider_response_wait_timeout_ms(
            settings.get("provider_response_wait_timeout_ms")
        )
    )
    raw_turn_threshold = settings.get(
        "context_compaction_turn_threshold",
        DEFAULT_CONTEXT_COMPACTION_TURN_THRESHOLD,
    )
    try:
        turn_threshold = int(raw_turn_threshold)
    except (TypeError, ValueError):
        turn_threshold = DEFAULT_CONTEXT_COMPACTION_TURN_THRESHOLD
    settings["context_compaction_turn_threshold"] = max(
        MIN_CONTEXT_COMPACTION_TURN_THRESHOLD,
        min(MAX_CONTEXT_COMPACTION_TURN_THRESHOLD, turn_threshold),
    )
    def _strict_bool(value: Any, default: bool) -> bool:
        return value if isinstance(value, bool) else default

    settings["gemini_prompt_profile_enabled"] = _strict_bool(
        settings.get("gemini_prompt_profile_enabled"), True
    )
    settings["gemini_runtime_opening_enabled"] = _strict_bool(
        settings.get("gemini_runtime_opening_enabled"), True
    )
    settings["gemini_initial_chat_draft_enabled"] = _strict_bool(
        settings.get("gemini_initial_chat_draft_enabled"), True
    )
    settings["gemini_mcp_enabled"] = _strict_bool(
        settings.get("gemini_mcp_enabled"), False
    )
    settings["gemini_file_upload_enabled"] = _strict_bool(
        settings.get("gemini_file_upload_enabled"), False
    )
    settings["gemini_multi_block_tool_enabled"] = _strict_bool(
        settings.get("gemini_multi_block_tool_enabled"), True
    )
    settings["deepseek_file_upload_enabled"] = _strict_bool(
        settings.get("deepseek_file_upload_enabled"), False
    )
    settings["deepseek_multi_block_tool_enabled"] = _strict_bool(
        settings.get("deepseek_multi_block_tool_enabled"), True
    )
    settings["deepseek_mode"] = str(settings.get("deepseek_mode") or "default").strip().lower() or "default"
    settings["deepseek_deepthink"] = _strict_bool(settings.get("deepseek_deepthink"), True
    )
    settings["qwen_model"] = str(settings.get("qwen_model") or "default").strip().lower() or "default"
    settings["qwen_thinking_enabled"] = _strict_bool(
        settings.get("qwen_thinking_enabled"), True
    )
    settings["qwen_search_enabled"] = _strict_bool(
        settings.get("qwen_search_enabled"), False
    )
    settings["qwen_temporary_chat_enabled"] = _strict_bool(
        settings.get("qwen_temporary_chat_enabled"), False
    )
    settings["qwen_file_upload_enabled"] = _strict_bool(
        settings.get("qwen_file_upload_enabled"), True
    )
    settings["qwen_multi_block_tool_enabled"] = _strict_bool(
        settings.get("qwen_multi_block_tool_enabled"), True
    )
    settings["use_native_grammar_protocol"] = _strict_bool(
        settings.get("use_native_grammar_protocol"), False
    )
    settings["use_native_grammar_batch_mode"] = _strict_bool(
        settings.get("use_native_grammar_batch_mode"), False
    )
    settings["tool_result_grammar_reminder_enabled"] = _strict_bool(
        settings.get("tool_result_grammar_reminder_enabled"), False
    )
    reminder_prompt = settings.get("tool_result_grammar_reminder_prompt")
    if not isinstance(reminder_prompt, str):
        reminder_prompt = str(reminder_prompt or "")
    reminder_prompt = reminder_prompt.strip() or DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER
    settings["tool_result_grammar_reminder_prompt"] = reminder_prompt[
        :MAX_TOOL_RESULT_GRAMMAR_REMINDER_CHARS
    ]
    settings["use_output_compression"] = _strict_bool(settings.get("use_output_compression"), False)
    settings["aecon_compress_result"] = _strict_bool(settings.get("aecon_compress_result"), True)
    settings["aecon_compress_error"] = _strict_bool(settings.get("aecon_compress_error"), True)
    settings["nonstream_tool_call_fallback_enabled"] = _strict_bool(
        settings.get("nonstream_tool_call_fallback_enabled"), False
    )
    settings["chatgpt_hub_enabled"] = _strict_bool(
        settings.get("chatgpt_hub_enabled"), False
    )
    settings["mcp_scanner_integration_enabled"] = _strict_bool(
        settings.get("mcp_scanner_integration_enabled"), True
    )
    settings["mcp_scanner_include_disabled"] = _strict_bool(
        settings.get("mcp_scanner_include_disabled"), False
    )
    settings["mcp_scanner_auto_enable"] = _strict_bool(
        settings.get("mcp_scanner_auto_enable"), False
    )
    raw_scanner_base_url = str(
        settings.get("mcp_scanner_base_url")
        or DEFAULT_BRIDGE_SETTINGS["mcp_scanner_base_url"]
    ).strip()
    if not (
        raw_scanner_base_url.startswith("http://")
        or raw_scanner_base_url.startswith("https://")
    ):
        raw_scanner_base_url = DEFAULT_BRIDGE_SETTINGS["mcp_scanner_base_url"]
    settings["mcp_scanner_base_url"] = raw_scanner_base_url.rstrip("/")[:512]
    try:
        scanner_timeout_ms = int(settings.get("mcp_scanner_timeout_ms", 10000))
    except (TypeError, ValueError):
        scanner_timeout_ms = 10000
    settings["mcp_scanner_timeout_ms"] = max(250, min(scanner_timeout_ms, 120000))
    chatgpt_client_tool_result_mode = str(
        settings.get("chatgpt_client_tool_result_mode") or "mcp_deferred_result"
    ).strip().lower()
    settings["chatgpt_client_tool_result_mode"] = (
        chatgpt_client_tool_result_mode
        if chatgpt_client_tool_result_mode in {"browser_continuation", "mcp_deferred_result"}
        else "mcp_deferred_result"
    )
    chatgpt_model_control_mode = str(
        settings.get("chatgpt_model_control_mode") or "auto"
    ).strip().lower()
    settings["chatgpt_model_control_mode"] = (
        chatgpt_model_control_mode
        if chatgpt_model_control_mode in {"auto", "pinned"}
        else "auto"
    )
    settings["chatgpt_model"] = str(settings.get("chatgpt_model") or "").strip()[:128]
    chatgpt_reasoning_effort = str(
        settings.get("chatgpt_reasoning_effort") or "high"
    ).strip().lower()
    settings["chatgpt_reasoning_effort"] = (
        chatgpt_reasoning_effort
        if chatgpt_reasoning_effort in {"low", "medium", "high", "xhigh", "max"}
        else "high"
    )
    settings["gemini_model"] = str(settings.get("gemini_model") or "gemini-2.0-flash").strip()[:128]
    raw_connector_name = settings.get("backendos_connector_display_name")
    if not isinstance(raw_connector_name, str):
        raw_connector_name = str(raw_connector_name or "")
    settings["backendos_connector_display_name"] = raw_connector_name.strip() or "backend os"
    settings["native_grammar_syntax_version"] = normalize_native_grammar_syntax_version(
        settings.get("native_grammar_syntax_version")
    )

    prompt = settings.get("backend_system_prompt") or ""
    if not isinstance(prompt, str):
        prompt = str(prompt)
    settings["backend_system_prompt"] = prompt[:MAX_BACKEND_SYSTEM_PROMPT_CHARS]

    client_override_prompt = settings.get("client_override_prompt") or ""
    if not isinstance(client_override_prompt, str):
        client_override_prompt = str(client_override_prompt)
    settings["client_override_prompt"] = client_override_prompt[
        :MAX_CLIENT_OVERRIDE_PROMPT_CHARS
    ]

    provider = str(settings.get("preferred_provider") or DEFAULT_BRIDGE_SETTINGS["preferred_provider"]).strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", provider):
        provider = DEFAULT_BRIDGE_SETTINGS["preferred_provider"]
    settings["preferred_provider"] = provider
    raw_preferred_worker_tab_id = settings.get("preferred_provider_worker_tab_id")
    try:
        preferred_worker_tab_id = int(raw_preferred_worker_tab_id)
    except (TypeError, ValueError):
        preferred_worker_tab_id = None
    settings["preferred_provider_worker_tab_id"] = (
        preferred_worker_tab_id if preferred_worker_tab_id and preferred_worker_tab_id > 0 else None
    )

    return settings


def get_effective_provider_prompt_settings(
    raw_settings: Optional[Dict[str, Any]],
    provider: Optional[str],
) -> Dict[str, Any]:
    """Resolve the opt-in prompt override for one browser provider.

    Provider-specific settings are a complete replacement for the two shared
    prompt channels. A deliberately blank enabled override therefore disables
    the corresponding shared channel instead of accidentally leaking a global
    instruction into that provider.
    """

    settings = _normalize_bridge_settings(raw_settings)
    provider_id = str(provider or "").strip().lower()
    override = settings.get("provider_prompt_overrides", {}).get(provider_id)
    if not isinstance(override, dict) or override.get("enabled") is not True:
        return settings

    effective = dict(settings)
    backend_prompt = str(override.get("backend_system_prompt") or "")
    client_override_prompt = str(override.get("client_override_prompt") or "")
    effective.update({
        "backend_system_prompt_enabled": bool(backend_prompt.strip()),
        "backend_system_prompt": backend_prompt,
        "override_client_instructions": bool(client_override_prompt.strip()),
        "client_override_prompt": client_override_prompt,
    })
    return effective


def _settings_file_fingerprint(path: str):
    """Return a cheap change marker for external settings edits.

    The cache is only an optimization around the existing JSON load.  The
    fingerprint is deliberately checked on every read so an editor or another
    BackendOS process can invalidate the in-memory snapshot without relying on
    a filesystem watcher.
    """

    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (
        getattr(stat, "st_dev", None),
        getattr(stat, "st_ino", None),
        getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000)),
        stat.st_size,
    )


def _copy_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Keep callers from mutating the process-local cached object."""

    return copy.deepcopy(settings)


def _write_bridge_settings_file(path: str, settings: Dict[str, Any]) -> None:
    """Atomically persist normalized bridge settings."""

    destination = os.path.abspath(path)
    os.makedirs(os.path.dirname(destination) or ".", exist_ok=True)
    temporary = f"{destination}.tmp-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=4)
        os.replace(temporary, destination)
    finally:
        try:
            os.remove(temporary)
        except FileNotFoundError:
            pass


def _invalidate_bridge_settings_cache() -> None:
    global _settings_cache
    with _settings_cache_lock:
        _settings_cache = None


def _bridge_settings_user_path() -> str:
    """Resolve the user settings path against the owning runtime root.

    Source/dev launches historically resolve the relative settings filename
    from the process CWD, so keep that behavior intact.  A frozen executable,
    however, can spawn helper entry points with a different CWD (notably the
    MCP stdio child launched from the persistent MCP state directory).  Those
    processes must still share the settings file owned by the packaged install.
    """

    configured_path = os.fspath(BRIDGE_SETTINGS_FILE)
    if os.path.isabs(configured_path):
        return os.path.abspath(configured_path)
    if getattr(sys, "frozen", False):
        executable_dir = os.path.dirname(os.path.abspath(sys.executable))
        return os.path.abspath(os.path.join(executable_dir, configured_path))
    return os.path.abspath(configured_path)


def _settings_source_path(path: str) -> str:
    """Prefer user settings, then a packaged build-time default snapshot."""

    if os.path.exists(path):
        return path
    packaged_default = os.path.join(
        os.path.dirname(path),
        BRIDGE_SETTINGS_DEFAULT_FILE,
    )
    return packaged_default if os.path.exists(packaged_default) else path


def _load_bridge_settings_uncached(
    path: str,
    *,
    persist_legacy_migration: bool = False,
) -> Dict[str, Any]:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw_settings = json.load(f)
            migrated_settings, migrated = _migrate_legacy_bridge_settings(raw_settings)
            normalized = _normalize_bridge_settings(migrated_settings)
            if persist_legacy_migration and migrated:
                try:
                    _write_bridge_settings_file(path, normalized)
                    log_to_file(
                        "[Bridge] Migrated legacy fresh-client settings defaults "
                        "to the current BackendOS baseline."
                    )
                except OSError as exc:
                    log_to_file(f"[Bridge] Failed to persist migrated settings: {exc}")
            return normalized
        except Exception as e:
            log_to_file(f"[Bridge] Failed to load settings: {e}")
    return _normalize_bridge_settings(DEFAULT_BRIDGE_SETTINGS)


def get_bridge_settings() -> Dict[str, Any]:
    """Return normalized settings while avoiding repeated JSON I/O.

    The cache is process-local and fingerprinted.  It never becomes the
    persisted source of truth: an external file change, a successful save, or
    a process restart causes a reload.  Returning a deep copy preserves the
    historical caller contract that one request cannot mutate another request's
    settings.
    """

    global _settings_cache
    user_path = _bridge_settings_user_path()
    path = _settings_source_path(user_path)
    fingerprint = _settings_file_fingerprint(path)
    with _settings_cache_lock:
        if (
            _settings_cache is not None
            and _settings_cache["path"] == path
            and _settings_cache["fingerprint"] == fingerprint
        ):
            return _copy_settings(_settings_cache["settings"])

        settings = _load_bridge_settings_uncached(
            path,
            persist_legacy_migration=(path == user_path),
        )
        # A successful legacy migration rewrites the user file. Refresh the
        # fingerprint so the cache represents the bytes now on disk rather than
        # forcing a redundant reload on the next read.
        fingerprint = _settings_file_fingerprint(path)
        _settings_cache = {
            "path": path,
            "fingerprint": fingerprint,
            "settings": _copy_settings(settings),
        }
        return _copy_settings(settings)

def save_bridge_settings(data: Dict[str, Any]) -> Dict[str, Any]:
    try:
        if not isinstance(data, dict):
            return {"error": "settings payload must be a JSON object"}
        if ELECTRON_HOST_SECRET_KEY in data:
            return {
                "error": {
                    "code": "ELECTRON_HOST_TOKEN_ENV_ONLY",
                    "message": "Set BACKENDOS_ELECTRON_HOST_TOKEN in the Electron host environment; it is not persisted by BackendOS.",
                }
            }
        # Backward-compatible write semantics: callers that only know the
        # historical chatgpt_model field still get explicit pin behavior when
        # they choose a model, while an empty model selects the live/auto lane.
        if "chatgpt_model" in data and "chatgpt_model_control_mode" not in data:
            data = dict(data)
            data["chatgpt_model_control_mode"] = (
                "pinned" if str(data.get("chatgpt_model") or "").strip() else "auto"
            )
        if "native_grammar_syntax_version" in data:
            try:
                data = dict(data)
                data["native_grammar_syntax_version"] = (
                    validate_native_grammar_syntax_version(
                        data["native_grammar_syntax_version"]
                    )
                )
            except NativeGrammarProfileError as exc:
                return {
                    "error": {
                        "code": "UNSUPPORTED_NATIVE_GRAMMAR_PROFILE",
                        "message": str(exc),
                    }
                }
        current = get_bridge_settings()
        incoming_provider_overrides = data.get("provider_prompt_overrides")
        if isinstance(incoming_provider_overrides, dict):
            merged_provider_overrides = dict(
                current.get("provider_prompt_overrides") or {}
            )
            for provider, incoming_override in incoming_provider_overrides.items():
                if provider not in PROMPT_OVERRIDE_PROVIDERS:
                    continue
                if isinstance(incoming_override, dict):
                    current_override = merged_provider_overrides.get(provider)
                    current_override = (
                        dict(current_override)
                        if isinstance(current_override, dict)
                        else {}
                    )
                    current_override.update(incoming_override)
                    merged_provider_overrides[provider] = current_override
                else:
                    # Preserve the existing normalization contract for an
                    # explicit non-object reset while still treating omitted
                    # providers/fields as a partial update.
                    merged_provider_overrides[provider] = incoming_override
            data = dict(data)
            data["provider_prompt_overrides"] = merged_provider_overrides
        current.update(data)
        current = _normalize_bridge_settings(current)
        user_path = _bridge_settings_user_path()
        with open(user_path, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=4)
        _invalidate_bridge_settings_cache()
        return current
    except Exception as e:
        log_to_file(f"[Bridge] Failed to save settings: {e}")
        return {"error": str(e)}


def is_gemini_mcp_enabled(settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return whether Gemini's MCP connector transport is active."""
    if settings is not None and "gemini_mcp_enabled" in settings:
        val = settings.get("gemini_mcp_enabled")
        if val is not None:
            return bool(val)
    env_flag = os.getenv("BACKENDOS_GEMINI_MCP_ENABLED", "").strip().lower()
    if env_flag:
        return env_flag in ("1", "true", "yes", "on")
    return False


def is_gemini_file_upload_enabled(settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return whether Gemini's prompt and runtime file upload injection is active."""
    if settings is not None and "gemini_file_upload_enabled" in settings:
        val = settings.get("gemini_file_upload_enabled")
        if val is not None:
            return bool(val)
    env_flag = os.getenv("BACKENDOS_GEMINI_FILE_UPLOAD_ENABLED", "").strip().lower()
    if env_flag:
        return env_flag in ("1", "true", "yes", "on")
    return False


def is_gemini_multi_block_tool_enabled(settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return whether multiple tool blocks in one turn are allowed for Gemini."""
    if settings is not None and "gemini_multi_block_tool_enabled" in settings:
        val = settings.get("gemini_multi_block_tool_enabled")
        if val is not None:
            return bool(val)
    env_flag = os.getenv("BACKENDOS_GEMINI_MULTI_BLOCK_TOOL_ENABLED", "").strip().lower()
    if env_flag:
        return env_flag in ("1", "true", "yes", "on")
    return bool(DEFAULT_BRIDGE_SETTINGS["gemini_multi_block_tool_enabled"])


def is_deepseek_file_upload_enabled(settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return whether DeepSeek's prompt and runtime file upload injection is active."""
    if settings is not None and "deepseek_file_upload_enabled" in settings:
        val = settings.get("deepseek_file_upload_enabled")
        if val is not None:
            return bool(val)
    env_flag = os.getenv("BACKENDOS_DEEPSEEK_FILE_UPLOAD_ENABLED", "").strip().lower()
    if env_flag:
        return env_flag in ("1", "true", "yes", "on")
    return False


def is_deepseek_multi_block_tool_enabled(settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return whether multiple tool blocks in one turn are allowed for DeepSeek."""
    if settings is not None and "deepseek_multi_block_tool_enabled" in settings:
        val = settings.get("deepseek_multi_block_tool_enabled")
        if val is not None:
            return bool(val)
    env_flag = os.getenv("BACKENDOS_DEEPSEEK_MULTI_BLOCK_TOOL_ENABLED", "").strip().lower()
    if env_flag:
        return env_flag in ("1", "true", "yes", "on")
    return bool(DEFAULT_BRIDGE_SETTINGS["deepseek_multi_block_tool_enabled"])


def is_qwen_file_upload_enabled(settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return whether Qwen's prompt and runtime file upload injection is active."""
    if settings is not None and "qwen_file_upload_enabled" in settings:
        val = settings.get("qwen_file_upload_enabled")
        if val is not None:
            return bool(val)
    env_flag = os.getenv("BACKENDOS_QWEN_FILE_UPLOAD_ENABLED", "").strip().lower()
    if env_flag:
        return env_flag in ("1", "true", "yes", "on")
    return bool(DEFAULT_BRIDGE_SETTINGS["qwen_file_upload_enabled"])


def is_qwen_multi_block_tool_enabled(settings: Optional[Dict[str, Any]] = None) -> bool:
    """Return whether multiple tool blocks in one turn are allowed for Qwen."""
    if settings is not None and "qwen_multi_block_tool_enabled" in settings:
        val = settings.get("qwen_multi_block_tool_enabled")
        if val is not None:
            return bool(val)
    env_flag = os.getenv("BACKENDOS_QWEN_MULTI_BLOCK_TOOL_ENABLED", "").strip().lower()
    if env_flag:
        return env_flag in ("1", "true", "yes", "on")
    return bool(DEFAULT_BRIDGE_SETTINGS["qwen_multi_block_tool_enabled"])


__all__ = [
    "DEFAULT_BRIDGE_SETTINGS",
    "DEFAULT_PROVIDER_PROMPT_OVERRIDES",
    "DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER",
    "MAX_TOOL_RESULT_GRAMMAR_REMINDER_CHARS",
    "DEFAULT_CONTEXT_COMPACTION_TURN_THRESHOLD",
    "MIN_CONTEXT_COMPACTION_TURN_THRESHOLD",
    "MAX_CONTEXT_COMPACTION_TURN_THRESHOLD",
    "NATIVE_GRAMMAR_SYNTAX_BETA",
    "NATIVE_GRAMMAR_SYNTAX_STANDARD",
    "NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME",
    "BRIDGE_SETTINGS_FILE",
    "BRIDGE_SETTINGS_DEFAULT_FILE",
    "get_bridge_settings",
    "get_effective_provider_prompt_settings",
    "get_native_grammar_profile_metadata",
    "is_gemini_mcp_enabled",
    "is_gemini_file_upload_enabled",
    "is_gemini_multi_block_tool_enabled",
    "is_deepseek_file_upload_enabled",
    "is_deepseek_multi_block_tool_enabled",
    "is_qwen_file_upload_enabled",
    "is_qwen_multi_block_tool_enabled",
    "normalize_native_grammar_syntax_version",
    "save_bridge_settings",
    "validate_native_grammar_syntax_version",
]
