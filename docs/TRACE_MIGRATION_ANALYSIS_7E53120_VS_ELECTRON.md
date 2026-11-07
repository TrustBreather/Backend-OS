# TRACE & ARCHITECTURAL AUDIT: BASELINE (7e53120f + f87911ef) VS CURRENT ELECTRON MIGRATION

**Document Status:** AUTHORITATIVE AUDIT & ARCHITECTURAL TRACE  
**Date:** 2026-11-06  
**Audited Baseline Commits:**
- **Backend OS Kernel:** `7e53120f6e52be8fa840febca17c8c01d59f084d` (*fix(result): use profile-specific tool result frames*, 2026-10-28 19:01:01 +0700)
- **Chrome Extension:** `f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf` (*fix(chatgpt): support modern UI composer and bilingual controls*, 2026-10-28 03:15:51 +0700)
**Current Reference States:**
- **Backend OS Kernel:** branch `codex/electron-cdp-browser-host-g0-g2` (HEAD: `e16de13`, with working copy changes)
- **Chrome Extension:** branch `main` (HEAD: `c06b73c`, with working copy dashboard/test changes)
- **External Electron:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron` (HEAD: `bcf7392`, with working copy changes)

---

## 1. Executive Summary & Verdict

This audit performs an end-to-end trace comparing the historical, battle-tested baseline (`7e53120f` in BackendOS + `f87911ef` in Chrome Extension) against the current architecture after the Electron migration (`external_electron`, `bridge_core/hosts/`, `bridge_core/behavior/`, `backend_os_supervisor.py`, and MCP Hub surface).

### Direct Answers to Core Inquiries:

| Question | Assessment | Summary Verdict |
|---|---|---|
| **1. Tại sao bản cũ ổn định?** (Why was baseline stable?) | **VERIFIED** | Simple single-runtime topology (real Chrome/Edge), single tab routing path (`openai_bridge.py`), no CDP port contention, zero cross-host state collision, native Google/Cloudflare session handling. |
| **2. Xem lại có gãy không?** (Did anything break / regressions?) | **FOUND & AUDITED** | **4 Major historical regressions identified & patched**: (a) Zombie in-flight task persistence across restart causing 503 provider unavailable; (b) Gemini Vietnamese diacritic collision (`dung` in "ứng dụng") causing perpetual false busy lock; (c) Stop button click race in late retry aborting generations; (d) Stale settings cross-lane leakage. **2 Latent risks remain**: triple-forked DOM logic drift and 4,322-line `stream_orchestrator.py` fragility. |
| **3. Migration có đúng không?** (Was migration architecturally sound?) | **PARTIALLY CORRECT (85%)** | Macro architecture is strictly sound: Single Shared Data Plane (`SwarmEngine`), HostDriver Adapter pattern (`BaseProviderHostDriver`), and launcher firewall (`BACKENDOS_ELECTRON_AUTO_START`). However, micro-level leaks exist: `PromptBuilder` contains vendor-specific `chatgpt_electron_connector_prompt`, and `stream_orchestrator.py` embeds Electron error codes. |
| **4. Hiện tại có sạch sẽ, dễ phát triển không?** (Clean, modular, easy to develop?) | **HIGH TECHNICAL DEBT (MODERATE FRICTION)** | The system is functionally robust (123 Electron tests pass, 57 BackendOS behavior tests pass, 27 Extension tests pass), but modularity is compromised: `stream_orchestrator.py` is an unmaintainable 4,322-line god module, and adding a 4th provider requires coordinated edits across 8 distinct files across 2 repositories. |

---

## 2. Baseline Architecture Analysis (`7e53120f` + `f87911ef`)

At baseline, BackendOS operated exclusively as a backend bridge communicating with browser tabs running the Chrome Extension.

```
+-------------------------------------------------------------------------+
| BASELINE ARCHITECTURE (2026-10-28)                                      |
+-------------------------------------------------------------------------+

  [ OpenAI / MCP Client (Cursor / Cline) ]
                    |
                    v POST /v1/chat/completions (port 3210)
  +---------------------------------------------------------------+
  | BackendOS Kernel (FastAPI)                                    |
  |                                                               |
  |   1. Gateway & Auth (gateway.py)                              |
  |   2. Message Normalization (message_normalizer.py)            |
  |   3. Target Resolution (openai_bridge.py: get_target_tab_id)  |
  |        [cached_tab_id] -> [manual Client] -> [idle Worker]   |
  |        -> [auto_provision via system browser launch]          |
  |   4. Prompt Construction (prompt_builder.py)                  |
  |   5. Enqueue Job (KernelDispatcher.py -> SwarmEngine)         |
  |        pending_injections[target_tab_id].append(payload)      |
  |   6. Stream Orchestration (stream_orchestrator.py)            |
  |        Reads .gpt-agent/swarm/streams/{job_id}.ndjson         |
  |        Emits SSE chunks (data: {"choices": [{"delta": ...}]})  |
  +---------------------------------------------------------------+
                    ^                             |
                    | GET /swarm/pending_tasks    | POST /v1/swarm/register
                    | POST /v1/swarm/streams/*    | (SSE Provisioning)
                    v                             v
  +---------------------------------------------------------------+
  | Google Chrome / Edge Browser (Real User Profile)              |
  |                                                               |
  |   +---------------------------------------------------------+ |
  |   | Chrome Extension Background (background.js)             | |
  |   +---------------------------------------------------------+ |
  |             |                         |                       |
  |             v content script          v content script        |
  |   +-----------------------+ +-----------------------+         |
  |   | Gemini Tab            | | DeepSeek / ChatGPT    |         |
  |   | - gemini-dom-module.js| | - injector & sniffer  |         |
  |   | - sniffer-injected.js | | - DOM stream monitor  |         |
  |   +-----------------------+ +-----------------------+         |
  +---------------------------------------------------------------+
```

### Why Baseline was Rock-Solid:
1. **Single Runtime Context**: The automation operated inside genuine user browser processes. All sessions, cookies, Google Workspace SSO, Cloudflare Turnstile, and anti-bot challenges were handled naturally by the real browser.
2. **Deterministic Route Cache**: `openai_bridge.py` had a single integer variable `cached_tab_id`. Routing precedence was simple:
   `cached primary -> manual Client -> quarantined check -> idle bridge worker -> auto-provision`.
3. **No Cross-Host Identity Confusion**: Every registered worker was a real Chrome tab ID (e.g. `1048902170`). There was no need to query external loopback APIs or manage secondary Electron PIDs.
4. **Synchronous Tab Provisioning**: If a tab was missing, `_provision_new_tab()` emitted an SSE provision command to `background.js` or invoked the system default browser with the provider URL (`https://gemini.google.com/app`).
5. **No CDP Connection Lifetime Fragility**: Communication relied on standard WebExtension APIs (`chrome.tabs`, `chrome.scripting`, `window.postMessage`, `fetch`). There was no Chrome DevTools Protocol debugger session that could detach on navigation or crash on unhandled CDP events.

---

## 3. The Electron Migration Journey (What Changed)

The migration was driven by the need for a dedicated, standalone Desktop runtime ("Provider Studio") that could run headless or background provider instances without cluttering the user's personal browser tabs, integrate the upstream `codex-chatgpt-web` runtime, and provide low-level CDP control.

### Chronological Migration Milestones:

```
2026-10-28 19:01 (7e53120f)  <-- BASELINE SNAPSHOT (BackendOS)
2026-10-28 20:23 (805235b)   refactor(hosts): establish extension/electron driver boundary
                             Introduced BaseProviderHostDriver, ExtensionHostDriver, ElectronHostDriver
                             Introduced bridge_core/hosts/ and bridge_core/behavior/
2026-10-29 18:35 (8990694)   electron: establish standalone external module (external_electron)
2026-10-30 04:30 (2664227)   feat(runtime): add exact-process backend electron supervisor
                             Introduced backend_os_supervisor.py
2026-10-30 18:00 (3cd52e1)   feat(mcp): bridge ChatGPT client tools through deferred MCP
2026-10-31 01:00 (ab1fbe4)   docs(electron): archive migration evidence and current precedence
2026-10-31 23:43 (8ce6ccd)   refactor(providers): defer Electron provider catalog ownership
2026-11-01 02:00 (BASE AUDIT) docs: BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT
2026-11-05 01:10 (ec12a59)   fix(electron): clear orphaned worker tasks across restarts
2026-11-05 06:34 (e16de13)   Improve Windows startup UX and TrustBreather branding
```

### Architectural Delta: Baseline vs Current

| Subsystem | Baseline (`7e53120f` / `f87911ef`) | Current (`HEAD`) |
|---|---|---|
| **Host Driver** | Direct routing in `openai_bridge.py` | `bridge_core/hosts/`: `ExtensionHostDriver` + `ElectronHostDriver` |
| **Physical Provider Control** | Chrome Extension content scripts & sniffer | Dual: Chrome Extension OR `external_electron` (CDP / webContents.debugger) |
| **Process Orchestration** | `start_backend.bat` runs `python launcher.py` | `backend_os_supervisor.py` manages BackendOS (3210), Electron (3220), Scanner (3230) |
| **Session & Tool Broker** | Simple dictionary `hijacked_sessions[hub] = (worker, job)` | `DelegationBroker` with `RootInteractionSession`, `WorkerLease`, `ToolCallEnvelope` |
| **ChatGPT Integration** | Extension `chatgpt-injector.js` (DOM injection) | Dual: Electron DOM surface OR vendored `codex-chatgpt-web` (6.1.13 / 6.1.17) |
| **MCP Surface** | Basic internal tools | Public MCP Hub surface (`launch_as_worker`, `close_worker`) + stdio/SSE/ingress |

---

## 4. "Xem lại có gãy không?" — Breakage & Failure Mode Audit

This section analyzes the concrete failures and regressions that emerged during and after the migration.

### 4.1 Proven Regressions Discovered & Resolved Post-Migration

#### Bug 1: Zombie In-Flight Task Persistence Across Restart (503 Provider Unavailable)
- **Root Cause:** When BackendOS crashed or restarted while an Electron worker was executing a request, the active payload remained serialized in `pending_injections[tab_id]` inside `swarm_state.json`. Upon reboot, Electron registered tab `910001` (Gemini) and polled `/v1/swarm/pending_tasks`, popping the zombie task into `tabs[910001].current_task_payload`. Because the original HTTP client socket was already closed, Electron never completed the task. All subsequent requests saw `current_task_payload != None` and rejected tab `910001` as busy. After 120s of no heartbeat, the tab was reaped, resulting in permanent `503 electron_provider_unavailable: No idle Electron worker is registered for provider gemini`.
- **Fix Applied:** In `swarm_engine.py:__init__`, added a startup sweep clearing all in-flight orphaned `current_task_payload` and dropping non-mission pending injections. In `electron_driver.py:on_registration_transition`, worker incarnation changes clear dangling tasks via `_forget_external_job_no_lock`.
- **Status:** **VERIFIED FIXED** (tested in `tests/test_swarm_persistence.py` and `tests/test_electron_provider_host_routing.py`).

#### Bug 2: Gemini Diacritic Collision & False Busy Lock ("ứng dụng" vs "dừng")
- **Root Cause:** In `GEMINI_HOST_COMPAT_PATCH` (`external_electron/src/provider-surface.js`) and `Chrome_Extension/gemini-dom-module.js`, `isStopElement()` stripped diacritics and matched the substring `dung`. In Vietnamese Google UI, the header contains a permanent button "Ứng dụng của Google" (Google Apps). Normalizing stripped diacritics turned "ứng dụng" into "ung dung", matching `dung`! Furthermore, `proto.isGenerating()` contained a document-wide button scan. Because "Ứng dụng của Google" was permanently visible, `isGenerating()` returned `true` 100% of the time. The script injected text into the composer but refused to click send or hit Enter, timing out after 5s without sending the prompt.
- **Fix Applied:** Replaced substring diacritic matching with strict Vietnamese word boundaries (`/\b(dừng|ngừng)\b/i`, `/(dung|ngung)\s+(tao|lai|phan hoi)/i`). Removed blind document-wide button scan in favor of specific stop selectors.
- **Status:** **VERIFIED FIXED** across both `external_electron` and `Chrome_Extension`.

#### Bug 3: Stop Button Premature Click Race ("Bạn đã dừng câu trả lời này")
- **Root Cause:** In `GEMINI_HOST_COMPAT_PATCH`, an unshielded late retry `clickSend()` fired when submit returned unconfirmed after 5 seconds. Because `isStopControl` failed to recognize the Vietnamese "Dừng", `button.click()` was dispatched directly onto the Stop button while Gemini was actively generating. This instantly aborted the generation, displaying "Bạn đã dừng câu trả lời này" in the Gemini UI and triggering `electron_submit_timeout`.
- **Fix Applied:** Hardened `clickSend()` with strict Stop guard; removed blind late click; treated button morphing into Stop as immediate confirmation of submit success.
- **Status:** **VERIFIED FIXED**.

#### Bug 4: Cross-Lane Policy Leakage (Extension receiving Electron Hub Continuation)
- **Root Cause:** `PromptBuilder` previously checked `chatgpt_hub_enabled=true` without verifying the effective route lane. When Electron was turned off via launcher (`BACKENDOS_ELECTRON_AUTO_START=0`), stale persisted settings caused `PromptBuilder` to execute Hub continuation logic on ordinary Extension requests.
- **Fix Applied:** `PromptBuilder` now resolves `ctx.route_mode` before evaluating `chatgpt_hub_enabled`.
- **Status:** **VERIFIED FIXED**.

---

### 4.2 Latent Seams & Active Open Risks (The "Landmines")

#### Risk 1: The Triple-Forked DOM Logic Problem (CRITICAL MAINTENANCE TRAP)
There are currently **three distinct locations** maintaining provider DOM manipulation logic:
1. `Chrome_Extension/gemini-dom-module.js` & `providers/gemini/*`
2. `external_electron/runtime_assets/providers/chrome-extension-0f36d587/gemini-dom-module.js`
3. `external_electron/src/provider-surface.js` (`GEMINI_HOST_COMPAT_PATCH`, overrides)

**Evidence of Drift:**
- `external_electron/runtime_assets` is pinned to Chrome Extension commit `0f36d587`.
- `Chrome_Extension` has advanced through commits `a84a111`, `c06b73c`, and local working tree modifications.
- Whenever Gemini, DeepSeek, or ChatGPT alters their DOM class names or attributes, an engineer must remember to update `Chrome_Extension`, re-run `tools/build-codex-vendor-manifest.js` or snapshot tools, and update `external_electron/src/provider-surface.js`. If one is forgotten, behavior silently diverges between Extension mode and Electron mode!

#### Risk 2: The 4,322-Line Monolith in `stream_orchestrator.py`
- `stream_orchestrator.py` has grown from 3,567 lines (at `7e53120f`) to 4,322 lines.
- `generate_sse` is **3,488 lines long** in a single function!
- It mixes:
  - SSE wire encoding (`data: ...\n\n`)
  - OpenAI delta format transformations
  - Tool call decoding and signature hashing
  - Textual grammar repair and JSON parsing
  - QA watchdog IPC scheduling
  - Hub delegation worker handoffs
  - Context rotation bootstrap & retirement
  - Electron timeout, stall, and crash recovery
  - File-based ndjson polling (`wait_for_harvest`)
- **Violates Rule:** `Orchestrator ∉ {BusinessLogic, Parsing, DOMHandling, StringTransformation, VendorImplementation}`.
- Any bug fix in this file risks introducing side effects into completely unrelated provider lanes.

#### Risk 3: Stale Process & CDP Port Conflicts on Windows
- Electron runs on loopback port `3220` with CDP debugging.
- When `backend_os_supervisor.py` terminates processes, Windows child processes (especially Chrome renderer processes spawned by Electron) can occasionally remain orphaned in `TASKLIST`.
- If an orphaned Electron process holds port `3220` or worker tab IDs (`910001`), the new supervisor instance cannot bind or registers duplicate incarnations.

---

## 5. "Migration có đúng không?" — Architectural Correctness Audit

### 5.1 Architecture Policy Compliance Scorecard

| Architectural Standard | Rule | Compliance | Evidence / Notes |
|---|---|---|---|
| **Single Data Plane** | `SwarmEngine` is single source of truth for queue & persistence | **PASS (100%)** | Electron shares `pending_injections`, `tabs`, and `.ndjson` stream files. No parallel queue was created. |
| **Host Driver Abstraction** | Host-specific routing & lifecycle isolated in drivers | **PASS (95%)** | `BaseProviderHostDriver`, `ExtensionHostDriver`, `ElectronHostDriver` cleanly separate route resolution and provisioning. |
| **No Core Vendor Leakage** | Shared core must not contain vendor-specific branches | **FAIL (MODERATE LEAK)** | `bridge_core/pipeline/prompt_builder.py` contains `_uses_chatgpt_electron_connector_prompt()`, altering prompt construction specifically for ChatGPT Electron. |
| **Launcher Gate Precedence** | Launcher environment overrides stale settings | **PASS (100%)** | `BACKENDOS_ELECTRON_AUTO_START=0` strictly forces `route_mode="extension"` before any Electron code can load. |
| **Fail-Closed on Unverified** | Missing or ambiguous states must fail closed | **PASS (100%)** | Missing workers or unconfirmed submit states reject gracefully with structured error envelopes. |

### 5.2 Deep Dive: Did the Migration Follow the Adapter Pattern Correctly?
**Yes, at the macro layer.**
The introduction of `bridge_core/hosts/` is a textbook implementation of the Adapter / Strategy pattern:
- `openai_bridge.py` no longer decides whether to start Chrome or communicate with Electron directly; it queries `get_host_driver_for_settings()`.
- `ExtensionHostDriver` accurately replicates the baseline `7e53120f` discovery order:
  `cached tab -> manual Client -> quarantined check -> idle worker -> auto-provision`.
- `ElectronHostDriver` strictly queries workers registered with `registration_kind="electron"` and addresses them by stable worker IDs (`910001` for Gemini, `910002` for DeepSeek, `910003` for ChatGPT).

**Where it leaked into Core:**
1. In `bridge_core/pipeline/prompt_builder.py`:
   ```python
   def _uses_chatgpt_electron_connector_prompt(ctx, registered_provider):
       return (
           str(getattr(ctx, "route_mode", "")).strip().lower() == "electron"
           and str(registered_provider or "").strip().lower() == "chatgpt"
       )
   ```
   This vendor check was inserted into core prompt building to suppress textual tool guidance (`[AVAILABLE TOOLS]`) because ChatGPT on Electron uses an MCP app pill UI. **Correct architecture would have modeled this as a capability flag on the driver (`driver.capabilities.textual_tool_guidance_enabled`) rather than hardcoding `provider == "chatgpt"` inside `prompt_builder.py`**.
2. In `bridge_core/pipeline/stream_orchestrator.py`:
   Error codes `electron_submit_timeout`, `electron_renderer_lost`, `electron_target_destroyed` are hardcoded in the shared orchestrator rather than normalized through a generic `ProviderHostTerminalError` abstraction.

---

## 6. "Hiện tại có sạch sẽ, dễ phát triển (module) không?" — Code Hygiene & Modularity Assessment

### 6.1 Modularity Rating: **MODERATE FRICTION (6.5 / 10)**

The project has achieved impressive functional reliability, but modularity has suffered due to rapid feature expansion.

#### What is Clean and Modular:
1. **Host Driver Layer (`bridge_core/hosts/`)**: Clean interfaces, minimal inter-driver coupling, well-isolated route caching.
2. **Behavior Layer (`bridge_core/behavior/`)**: `DelegationBroker` and session models (`RootInteractionSession`, `WorkerLease`, `ToolCallEnvelope`) are cleanly separated from HTTP routes and transport logic.
3. **Supervisor Orchestration (`backend_os_supervisor.py`)**: Self-contained, robust process lifecycle management with clean CLI commands (`start`, `stop`, `repair`, `status`).
4. **Test Fixtures**: Contract test suites in both repositories (`contract.test.js`, `test_electron_provider_host_routing.py`) provide outstanding regression guards.

#### What is Bloated and Hard to Develop:
1. **The God Module (`stream_orchestrator.py`)**: At 4,322 lines, any modification requires extreme care. Adding new streaming capabilities or error codes requires editing deeply nested async generator loops.
2. **Duplicated / Forked Provider DOM Logic**:
   - Keeping `Chrome_Extension/gemini-dom-module.js` and `external_electron/src/provider-surface.js` synchronized is entirely manual.
   - When a bug like the Vietnamese diacritic collision occurs, developers must remember to patch two completely different codebases.
3. **Cost of Adding a New Provider (e.g. Claude Web)**:
   Adding a 4th provider currently requires touching **8 files across 2 repositories**:
   - `Chrome_Extension/providers/claude.provider.js`
   - `Chrome_Extension/manifest.json`
   - `external_electron/src/providers/claude.js`
   - `external_electron/src/ui/provider-catalog.js`
   - `external_electron/src/provider-surface.js`
   - `bridge_core/settings_manager.py` (add worker ID `910004`)
   - `bridge_core/hosts/electron_driver.py`
   - `bridge_core/pipeline/stream_orchestrator.py`

---

## 7. Comparative Feature & State Matrix

| Feature / Behavior | Baseline (`7e53120f` + `f87911ef`) | Current Extension Mode (`HEAD`) | Current Electron Mode (`HEAD`) |
|---|---|---|---|
| **Execution Host** | Chrome / Edge user browser | Chrome / Edge user browser | Standalone Electron App |
| **Authentication** | Native browser cookies/sessions | Native browser cookies/sessions | Electron session partition / cookies |
| **Headless / Background** | No (requires open tab) | No (requires open tab) | Yes (can run minimized/background) |
| **ChatGPT Brain + Worker Delegation** | Limited (session hijacking dict) | Gated OFF (preserves baseline) | Full (DelegationBroker + MCP Hub) |
| **Tool Calling Surface** | In-band textual grammar | In-band textual grammar | In-band grammar (Gemini/DeepSeek) + MCP App Pill (ChatGPT) |
| **Gemini Stream Sniffing** | `StreamGenerate` network hook | `StreamGenerate` network hook | Batchexecute / CDP network hook + DOM fallback |
| **Process Supervision** | Simple batch file (`start_backend.bat`) | Simple batch file | `backend_os_supervisor.py` (multi-process) |
| **Stability Under Restarts** | Good (in-memory state reset) | Good | Excellent (after zombie sweep patch) |
| **DOM Selector Maintenance** | Single location (`Chrome_Extension`) | Single location (`Chrome_Extension`) | Dual locations (Extension + Electron surface) |

---

## 8. Actionable Recommendations for Next Session

To elevate the architecture from "working but high debt" to "clean, modular, and enterprise-grade", the next engineering sessions should execute the following roadmap:

### Phase 1: Decouple Vendor Checks from Core (Low Risk, High Value)
1. In `bridge_core/hosts/base_driver.py` and its subclasses, expose capability properties:
   - `has_native_connector_ui(provider: str) -> bool`
   - `requires_textual_tool_guidance(provider: str) -> bool`
2. Refactor `bridge_core/pipeline/prompt_builder.py` to query driver capabilities rather than checking `_uses_chatgpt_electron_connector_prompt()`.

### Phase 2: Unify Provider DOM Assets (Eliminate Triple-Fork)
1. Establish a single source of truth for provider DOM injectors (either inside `tools/BackendOS_Contract_Parts/shared_provider_assets` or symlinked/vendored into both Extension and Electron).
2. Automate snapshot generation so `external_electron/runtime_assets` is always built directly from the verified Extension source without manual copy-paste.

### Phase 3: Modularize `stream_orchestrator.py` (De-bloat)
Split `stream_orchestrator.py` into cohesive submodules under `bridge_core/pipeline/streaming/`:
- `sse_emitter.py`: Wire formatting and chunk delivery.
- `tool_parser.py`: In-band tool decoding and signature validation.
- `stream_recovery.py`: Timeout fences, retry leases, stall detection, and host error normalization.
- `orchestrator.py`: Pure coordination and routing (under 500 lines).

---

## 9. Verification & Evidence Summary

- **BackendOS Behavior Suite:** `pytest tests/test_behavior_canonical_contracts.py tests/test_behavior_failure_semantics.py tests/test_electron_provider_host_routing.py tests/test_swarm_persistence.py` -> **57/57 PASSED**.
- **External Electron Contract Suite:** `npm --prefix external_electron run test:contract` -> **123/123 PASSED**.
- **External Electron Behavior Contracts:** `node --test external_electron/tests/behavior-contracts.test.js` -> **7/7 PASSED**.
- **External Electron Syntax & Check:** `npm --prefix external_electron run check` -> **PASS (0 syntax errors)**.
- **Chrome Extension Unit & Terminal Tests:** `node --test Chrome_Extension/tests/gemini-generation-correlation.test.js Chrome_Extension/tests/swarm-worker-*.js` -> **27/27 PASSED**.
- **Git Working Tree Invariant Check:** All pre-existing dirty files preserved across all repositories. Zero unwanted modifications.
