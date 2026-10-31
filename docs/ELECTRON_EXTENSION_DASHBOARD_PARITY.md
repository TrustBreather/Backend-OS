# Electron Control Center vs Extension Dashboard Parity

**Status:** shared-settings milestone verified, 2026-10-29. This document
does not claim full Chrome-only Dashboard parity; it distinguishes the
BackendOS policy surface now mirrored in Electron from Extension-only actions.

> **Routing note:** the UI may edit shared route settings, but it does not own
> provider-host routing. Current Extension/Electron route and lifecycle
> ownership is defined by
> [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md). Existing tabs
> remain bound to persisted `registration_kind`; a settings toggle must not
> migrate already-owned work.

## 1. Important distinction

There are two independent parity goals:

```text
BackendOS behavior parity
  OpenAI client → BackendOS PromptBuilder/StreamOrchestrator → provider worker

Control-surface parity
  User can see/change the same Backend-owned policies in Electron and Dashboard
```

The first is now present for Electron workers.  Electron registration uses
`stream_external_enabled=true` and `include_system_prompt=true`; after an
Electron incarnation changes, BackendOS resets the prompt-session cache for
that worker ID.  A live DeepSeek request after an Electron-only restart proved
`is_new_tab=true`, `contract_plus_turn`, system/developer projection, and
tool guidance.  This is not evidence that every Dashboard control is rendered
in Electron.

## 2. Current Electron UI scope

`external_electron/src/ui` currently exposes six grouped settings panels backed
by the same `GET/POST /v1/bridge_settings` contract:

| Group | Current Electron scope |
|---|---|
| Route | Electron enable/mode, preferred provider, auto-provision, read-only host/worker identity |
| Prompt | BackendOS prompt, second-turn/merge policy, client override, line-number policy |
| Behavior | Hub/Sub-Agent, QA, worker reuse, delegation block, compaction threshold |
| Grammar & Output | native grammar/profile/batch, reminders, compression, non-stream fallback |
| Vision & Gemini | image-analysis policy, API vs Swarm Worker routing, vision providers, Gemini profile and new-tab draft policy |
| Advanced | capability-backed provider wait presets, read-only DeepSeek retry bounds, plugin/key status |

The main-process IPC allowlist now contains the non-secret BackendOS policy
fields in these groups. `vision_fallback_api_key` is never sent to the
renderer; Electron receives only a configured/not-configured boolean. Plugin
editing remains read-only because Electron does not yet own the Extension
plugin file/lifecycle contract.

## 3. Dashboard controls classified by owner

### 3.1 Backend-owned settings — Electron must mirror

These settings influence the OpenAI-compatible request pipeline and are now
exposed through a sanitized main-process IPC patch API:

- backend system prompt and second-turn policy;
- client instruction override;
- native grammar enablement/profile/batch and tool-result grammar reminder;
- provider response wait policy presets;
- preferred provider, auto provision, Gemini initial-draft policy;
- native Hub/Sub-Agent/QA/context-compaction policy;
- output compression and image-analysis policy.

The renderer must never receive backend/Electron bearer tokens or secret API
keys.  Secret-bearing vision credentials remain host/backend-owned and need a
separate secure-entry design.

DeepSeek retry policy is deliberately different: its active request policy is
stored by the Extension client (`chrome.storage`) and only its BackendOS
capability bounds are shared read-only in Electron. Electron does not create a
second retry-policy store that could diverge from the Extension.

### 3.2 Extension/Chrome-owned controls — do not copy as fake Electron UI

The following Dashboard features depend on Chrome Extension state or Chrome
tab APIs.  Electron must either implement a real equivalent against its own
provider views or leave the control in the Extension Dashboard:

- Hub/Registry tab scan, focus, connect, disconnect, and bulk Chrome actions;
- Extension audio/smart keepalive and popup registry;
- Chrome provider quick-launch URLs and DeepSeek browser-mode toggles;
- Extension plugin file/editor storage and Extension-specific diagnostics.

Rendering inert copies of these controls in Electron would be misleading.

## 4. Verified shared-settings contract

1. Main process reads sanitized BackendOS settings from `/v1/bridge_settings`.
2. Main process exposes an explicit allowlist of non-secret Backend-owned
   fields over preload IPC.
3. Renderer groups settings by route, prompt/tool contract, behavior, grammar,
   vision and advanced policy; saves patches through the main process.
4. Electron CDP verified six panels, 40 controls, shared snapshot hydration,
   capability-backed response-wait presets, correct API/Swarm Worker vision
   mapping, and a no-op POST round-trip reflected by BackendOS GET.
5. ChatGPT is guarded as Electron-only while the Extension Dashboard keeps
   `ChatGPT (Coming Soon)`; switching the shared mode to `extension` prevents
   the Extension route from silently selecting ChatGPT.

Remaining UI parity gates are Chrome-only Hub/Registry operations, plugin file
editing/upload, provider-specific Chrome tab controls, and an Electron editor
for the Extension-local retry policy. The last item remains intentionally
read-only in Electron because it is not a `bridge_settings` field; no fake
second store is rendered.

This milestone is separate from provider DOM/stream parity.  It must preserve
the Extension Dashboard as the authority for Chrome-only operations.

## 5. Evidence (behavior, not full UI parity)

After `start_backend.bat` with `BACKENDOS_ELECTRON_AUTO_START=1`:

```text
BackendOS reused source process
Electron host started/reused through supervisor
chatgpt/gemini/deepseek registered as electron workers
include_system_prompt=true for all three
```

After an Electron-only restart while BackendOS stayed running, DeepSeek request
`req-b4e45e1b` recorded:

```text
include_system_prompt=true
prompt_contract_enabled=true
is_new_tab=true
final_prompt_mode=contract_plus_turn
available_tools=true
initial_system_prompt.bytes=145
tool_guidance.bytes=6011
```

This proves the provider transport receives the BackendOS contract.  It does
not prove UI dashboard parity; that remains open under section 4.
