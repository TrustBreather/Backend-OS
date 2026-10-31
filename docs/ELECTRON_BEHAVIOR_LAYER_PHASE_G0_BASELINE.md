# Phase G0: Inventory and Baseline Record

> **HISTORICAL BASELINE:** This file freezes the G0 workspace/evidence state on
> 2026-10-30. It is not a current file inventory or architecture specification.
> Current host ownership is defined by
> [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md); current Git state
> must always be re-read from the worktrees before making changes.

> **PROVENANCE CORRECTION:** section 1.4 records the 2026-10-30 historical
> baseline only. Current ChatGPT source/runtime authority is the self-contained
> `external_electron/third_party/codex-chatgpt-web/6.1.17/full` vendor pinned to
> committed `v6.1.17`. Fresh sync evidence is recorded in
> [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md).

**Timestamp:** 2026-10-30T09:12:00+07:00
**Status:** COMPLETE (Gate G0 passed)

---

## 1. Per-Repository Baseline State

### 1.1 BackendOS
* **Path:** `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`
* **Branch:** `codex/electron-cdp-browser-host-g0-g2`
* **HEAD Commit:** `7e53120f6e52be8fa840febca17c8c01d59f084d`
* **Untracked files classification:**
  * Plan doc: `docs/ELECTRON_BEHAVIOR_LAYER_CHATGPT_BRAIN_CLIENT_TOOL_BROKER_PLAN.md`
  * Audit/specs: `docs/ELECTRON_BACKENDOS_DIFF_BEHAVIOR_AUDIT.md`, `ELECTRON_CDP_GEMINI_DEEPSEEK_IMPLEMENTATION.md`, `ELECTRON_CDP_MULTI_PROVIDER_BROWSER_HOST_PLAN.md`, `ELECTRON_EXTENSION_DASHBOARD_PARITY.md`, `ELECTRON_LIVE_RUNTIME_TRACE_2026-10-29.md`
  * Process supervisor: `backend_os_supervisor.py`
  * Test fixtures: `tests/electron_backend_asgi_fixture.py`, `tests/electron_public_chat_fixture.py`, `tests/test_backend_os_supervisor.py`, `tests/test_electron_provider_host_routing.py`, `tests/test_packaged_electron_contract.py`
  * Probe tools: `tools/electron_cdp_inspect.js`, `tools/gemini-console-selector-audit.js`, `tools/gemini_cdp_network_metadata.js`
  * Launcher scripts: `start_backend_direct_hidden.vbs`, `start_external_electron.bat`, `start_external_electron_full_optin.vbs`, `start_external_electron_hidden.vbs`
  * Handover: `.agents.md`, `JOB_CONTEXT.md`
* **Tracked dirty files:**
  * Security/license/token verification: `SECURITY_LICENSE_HARDENING_2026-10-15.md`, `core/security.py`, `auth_verifier.py`, `launcher.py`, `api/models.py`, `app.py`, `start_all.bat`, `start_backend.bat`, `stop_all.bat`, `tests/regression/test_license_trust_anchor.py`, `tests/test_launcher_runtime_guard.py`
  * Core pipeline & protocol: `bridge_core/native_protocol.py`, `bridge_core/pipeline/kernel_dispatcher.py`, `bridge_core/pipeline/prompt_builder.py`, `bridge_core/pipeline/stream_orchestrator.py`, `bridge_core/settings_manager.py`, `bridge_settings.json`, `openai_bridge.py`, `swarm/endpoints.py`, `swarm_engine.py`, `tests/test_native_stream_orchestrator.py`
  * Configuration: `.env.example`, `.gitignore`, `.time_watermark`, `docs/BACKENDOS_UPDATE_WORKFLOW.md`
* **Formatting / Diff check:** `git diff --check` passed with 0 errors.

### 1.2 Electron Provider Host (`external_electron`)
* **Path:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`
* **Branch:** `main` (tracking `origin/main`)
* **HEAD Commit:** `480f925dd3e49dda757452d8c0c6fe9916814cd6`
* **Untracked files classification:**
  * Live test probes: `tests/live-chatgpt-cdp-reset.js`, `tests/live-chatgpt-connector-probe.js`, `tests/live-chatgpt-native2-cdp-case.js`, `tests/live-chatgpt-tool-contract-case.js`, `tests/live-chatgpt-ui-state-probe.js`, `tests/live-upstream-full-native-case.js`
  * DOM inspection: `tools/inspect_chatgpt_dom.js`, `tools/trace_approval_dom.js`
* **Tracked dirty files:**
  * Provider host & UI: `README.md`, `src/codex-browser-host.js`, `src/codex-chatgpt-surface.js`, `src/codex-runtime.js`, `src/config.js`, `src/main.js`, `src/preload.js`, `src/provider-worker.js`, `src/ui/index.html`, `src/ui/renderer.js`, `tests/contract.test.js`

### 1.3 Chrome Extension (`Chrome_Extension`)
* **Path:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension`
* **Branch:** `main`
* **HEAD Commit:** `f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf`
* **Untracked files:** `.codegraph/`, `docs/CHATGPT_ROOT_REOPENING_POSTMORTEM.md`
* **Tracked dirty files:** `sniffer-injected.js`, `src-rust/target/.../core.d`, `tests/gemini-stream-framing.test.js`

### 1.4 Upstream Reference (`codex-chatgpt-web`)
* **Historical status:** the 2026-10-30 baseline used a separate read-only comparison checkout and reported parity against the then-current `6.1.13` vendor. That external checkout is retired from current operational guidance.
* **Current authority:** `external_electron/third_party/codex-chatgpt-web/6.1.17/full` with provenance pinned to committed `v6.1.17`; see the sync audit for the superseding parity evidence.

---

## 2. Authoritative Ownership Map

| Domain / Boundary | Owner | Implementation Anchor |
|---|---|---|
| Public `/v1/chat/completions` API | BackendOS | `app.py`, `openai_bridge.py` |
| Request/Conversation Identity & Persistence | BackendOS | `.gpt-agent\swarm\streams`, `swarm_engine.py` |
| Prompt Construction & Tool Schema Enforcement | BackendOS | `bridge_core/prompt_formatter.py`, `bridge_core/tool_schema.py`, `bridge_core/pipeline/prompt_builder.py` |
| Stream Persistence & Terminal Fence | BackendOS | `bridge_core/pipeline/stream_orchestrator.py` |
| Provider Transport & CDP/DOM Streaming | Electron Provider Host | `external_electron/src/provider-worker.js`, `src/providers/` |
| ChatGPT Reasoning Runtime | Upstream ChatGPT / Electron | `codex-chatgpt-web`, `external_electron/src/codex-runtime.js` |
| MCP Host & Public MCP Contract | BackendOS | `app.py`, `bridge_core/native_protocol.py` |
| Legacy Console Baseline & Rollback | Chrome Extension | `Chrome_Extension` |

---

## 3. Exact Source Trace for Existing Seams

1. **`hijacked_sessions` (`openai_bridge.py:42`):**
   * Stores `Dict[int, Tuple[int, str]]`: maps one `hub_tab_id` to `(worker_tab_id, job_id)`.
   * Accessed via `get_active_hijacked_session(hub_tab_id)`.
   * *Limitation:* Exactly 1 active worker per hub tab. No multi-worker fan-out or client-tool continuation correlation.

2. **`external_parent_tabs` (`swarm_engine.py:152`):**
   * Maps `job_id -> parent_tab_id`.
   * Preserved in disk state snapshots (`state.get("external_parent_tabs", {})`).
   * Used by `stream_orchestrator.py` and `watchdog.py` to identify which Hub tab owns a returning worker job.

3. **`external_results` (`swarm_engine.py:149`):**
   * Maps `job_id -> result_data`.
   * Stores accepted harvest payloads from `/swarm/external/harvest`.

4. **`launch_as_worker` (`stream_orchestrator.py:2428-2600`):**
   * Intercepted in stream chunks when LLM emits `<call:launch_as_worker>` or `:::tool launch_as_worker`.
   * Parses `task`, `tab_id`, `close_after_harvest`.
   * Hijacks session by setting `hijacked_sessions[target_tab_id] = (new_worker_id, sub_job_id)`.
   * Enqueues task via `/swarm/external/enqueue` with `parent_tab_id = target_tab_id`.

5. **`swarmExternalHarvest` (`stream_orchestrator.py:2758-2860`):**
   * Intercepted from worker's output stream.
   * Decodes `job_id`, `content`, `close_after_harvest`.
   * Submits to `/swarm/external/harvest`.
   * Clears hijacking: `hijacked_sessions.pop(target_tab_id, None)`.
   * Injects fresh `hub-ret-<uuid>` job into Hub tab to resume Hub conversation with the harvest result.

6. **`build_tool_guidance` (`bridge_core/prompt_formatter.py:611-765`):**
   * Parameter `include_swarm_tools=False` excludes `set_as_hub` and `launch_as_worker` from worker context to prevent infinite recursion.
   * Worker currently inherits plugin tools, but does not receive outer client-owned tools under a structured client continuation contract.

7. **Provider Stream Output:**
   * Electron `ProviderWorker` (`src/provider-worker.js`) normalizes stream chunks (`text`, `stream_id`, `type`) and appends to BackendOS `/swarm/streams/<task_id>`.
   * ChatGPT surface (`src/codex-chatgpt-surface.js:280-325`) transforms Responses API events (`response.output_text.delta`, `response.output_item.done`).

---

## 4. Baseline Verification

* `external_electron`:
  * `npm run check`: **16/16 JS source files pass syntax check**.
  * `node tests/contract.test.js`: **36/36 tests pass**.
* `backend-os-kernel-integrated`:
  * `pytest -q tests/test_native_stream_orchestrator.py tests/test_electron_provider_host_routing.py`: **57/57 tests pass**.
  * `git diff --check`: **0 errors**.

**Phase G0 is complete and all gates are satisfied.**
