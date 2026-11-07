# MCP-Scanner Multi-Provider Integration Plan

Status: **IMPLEMENTED IN SOURCE; LIVE PROVIDER E2E STILL PENDING**

Date: 2026-11-05

Primary repository: `backend-os-kernel-integrated`

Related repositories:

- `C:\Users\NCO\OneDrive\Desktop\New folder (22)\MCP-Scanner`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`

## 1. Objective

Integrate MCP-Scanner into BackendOS as a **generic, dynamic MCP capability layer** that can be consumed consistently by ChatGPT, Gemini, and DeepSeek across both Electron and Extension routes, while preserving the existing client-harness tool contract exactly.

The integration must solve two separate problems without conflating them:

1. Preserve the existing request-scoped OpenAI client tools supplied by harnesses such as Cline, Roo, Cursor, Aider, or other compatible clients.
2. Add dynamic discovery and execution of machine-local MCP servers through MCP-Scanner without injecting hundreds of raw MCP schemas into each provider prompt or into ChatGPT's connector definition.

The central invariant is:

```text
effective tool catalog
    = existing client-harness tools
    + MCP-Scanner meta-capabilities when MCP-Scanner integration is enabled
```

MCP-Scanner is an augmentation layer. It is **not** a replacement for client-harness tools, the DelegationBroker, provider routing, OpenAI continuation, or the current ChatGPT MCP connector facade.

## 2. Non-goals

This work must not:

- replace client-owned tools with Scanner-discovered tools;
- delete, rewrite, or deduplicate a client tool merely because an MCP server exposes a similarly named tool;
- route client-owned tool calls through MCP-Scanner;
- expose all Scanner-discovered MCP schemas directly to ChatGPT, Gemini, or DeepSeek;
- add per-provider Scanner implementations when a BackendOS adapter can own the integration once;
- modify MCP-Scanner into an LLM router or provider-specific component;
- change ChatGPT's connector-level action count from its stable two-action client-harness facade;
- use display names as the authoritative ownership boundary;
- silently fall back from a failed Scanner-owned action to a client-owned action, or vice versa;
- make Scanner availability a prerequisite for ordinary client-tool execution.

## 3. Verified current state

### 3.1 ChatGPT client-harness MCP surface

BackendOS currently exposes a stable two-action MCP surface for the `client_harness` profile:

```text
get_tools()
action(context, tool_id, input)
```

This is intentional because ChatGPT custom MCP connector actions are discovered independently from any individual `/v1/chat/completions` request. Request-specific client function names therefore cannot safely become connector-level native MCP actions.

Current authoritative implementation points:

- `mcp_core/mcp_schema.py::get_client_harness_mcp_tools_list()`
- `mcp_core/mcp_protocol.py::resolve_mcp_tools()`
- `mcp_core/mcp_protocol.py::_client_harness_broker_call_result()`
- `mcp_core/mcp_protocol.py::_relay_client_tool_request()`
- `bridge_core/pipeline/kernel_dispatcher.py::_bind_chatgpt_client_tool_registry()`
- `bridge_core/behavior/delegation_broker.py`

Current tests explicitly require the connector-level list to be exactly:

```text
["get_tools", "action"]
```

The current `action()` path validates client arguments against the request-scoped client schema, registers a direct call, emits the normal client tool-call event, and preserves the existing `browser_continuation` / `mcp_deferred_result` behavior.

### 3.2 ChatGPT Hub orchestration surface is separate

BackendOS also has a different two-tool Hub surface:

```text
launch_as_worker
close_worker
```

This plan does not merge that Hub orchestration surface with the client-harness Scanner catalog. The two concepts must remain separately gated and separately tested.

### 3.3 MCP-Scanner source contracts

The MCP-Scanner source currently exposes the necessary local REST operations:

```text
GET  /api/v1/health
GET  /api/v1/catalog
GET  /api/v1/tools/search
POST /api/v1/tools/search
POST /api/v1/tools/schemas
GET  /api/v1/tools/fingerprint
GET  /api/v1/tools
GET  /api/v1/tools/:id
POST /api/v1/servers/:serverId/tools/:toolName/call
```

The source therefore supports three distinct logical LLM-facing operations:

```text
mcp_search
mcp_get_schema
mcp_call
```

Some older Scanner documentation describes only two injected meta-tools (`mcp_search` + `mcp_call`) while other sections expose `mcp_get_schema` as a separate operation. The implementation plan adopts **three logical catalog meta-tools** because the source API already separates search, schema retrieval, and execution, and because this preserves the intended tiered token-saving flow.

This does **not** mean three new ChatGPT connector actions. For ChatGPT Electron these three logical capabilities live inside the dynamic result of `get_tools()` and are invoked through the existing `action()` facade.

## 4. Target architecture

```text
                       Client Harness
                    /v1/chat/completions
                              |
                              v
                  +-----------------------+
                  |      BackendOS        |
                  |                       |
                  | Client Tool Registry  |
                  | Scanner Adapter       |
                  | Ownership Registry    |
                  +-----------+-----------+
                              |
                unified logical catalog
                              |
          +-------------------+-------------------+
          |                   |                   |
          v                   v                   v
 ChatGPT Electron       Gemini Electron      DeepSeek Electron
 native MCP facade      prompt/tool grammar   prompt/tool grammar
 get_tools + action           |                   |
          |                   |                   |
          +-------------------+-------------------+
                              |
                      dispatch by owner
                       /             \
                      /               \
                     v                 v
          existing client path    MCP-Scanner adapter
          DelegationBroker /      localhost REST API
          role=tool continuation       |
                                      v
                               local MCP servers
```

Extension Gemini/DeepSeek use the same BackendOS Scanner adapter and logical catalog, but their presentation remains the normal BackendOS prompt/native-grammar path used by the Extension route.

## 5. Provider and host matrix

| Host | Provider | Scanner presentation | Existing client-tool behavior |
|---|---|---|---|
| Electron | ChatGPT | Native MCP connector remains exactly `get_tools` + `action`; Scanner meta-tools appear inside `get_tools()` | Must remain request-scoped and routed through the existing client continuation path |
| Electron | Gemini | Add Scanner meta-tools to the normal BackendOS tool/prompt grammar | Preserve all client tools and existing provider stream lifecycle |
| Electron | DeepSeek | Add Scanner meta-tools to the normal BackendOS tool/prompt grammar | Preserve all client tools and existing provider stream lifecycle |
| Extension | Gemini | Add Scanner meta-tools to the normal BackendOS tool/prompt grammar | Preserve existing Extension tool route |
| Extension | DeepSeek | Add Scanner meta-tools to the normal BackendOS tool/prompt grammar | Preserve existing Extension tool route |
| Extension | ChatGPT, if used | Do not invent a parallel connector model; use the route's existing supported contract only | No client-tool ownership change |

## 6. Unified catalog contract

BackendOS should introduce one internal catalog representation independent of provider presentation.

Conceptually:

```json
{
  "context": "opaque-request-context",
  "tools": [
    {
      "tool_id": "opaque-id",
      "owner": "client_harness",
      "name": "read_file",
      "description": "...",
      "input_schema": {}
    },
    {
      "tool_id": "opaque-id",
      "owner": "mcp_scanner",
      "name": "mcp_search",
      "description": "...",
      "input_schema": {}
    }
  ]
}
```

The exact wire shape may preserve today's field names, but ownership must be authoritative and internal. Display names alone are insufficient.

### 6.1 Ownership invariant

Every catalog entry must resolve to one authoritative owner before dispatch:

```text
client_harness
mcp_scanner
```

Future owners may be added later without changing provider-specific code.

The dispatch decision should be based on an opaque `tool_id` / registry record, not on a string prefix such as `mcp_` and not on a name comparison alone.

This prevents a client tool called `mcp_search`, `mcp_call`, or any similar name from colliding with Scanner-owned capabilities.

### 6.2 Catalog composition

When Scanner integration is OFF:

```text
catalog = client-harness tools only
```

When Scanner integration is ON and Scanner is healthy:

```text
catalog = client-harness tools
        + mcp_search
        + mcp_get_schema
        + mcp_call
```

When Scanner integration is ON but Scanner is unavailable:

```text
catalog = client-harness tools
        + mcp_search
        + mcp_get_schema
        + mcp_call
scanner status = degraded/unavailable
```

The ordinary client-tool lane must still function. Keeping the three logical Scanner capabilities visible preserves a stable provider/catalog contract; invoking one while Scanner is unavailable returns a Scanner-owned scoped failure instead of altering or disabling client-owned tools.

## 7. Scanner meta-tool contracts

### 7.1 `mcp_search`

Purpose: search the Scanner registry without returning full schemas for every candidate.

Backend mapping:

```text
mcp_search
  -> GET/POST /api/v1/tools/search
```

Recommended arguments:

```json
{
  "query": "string",
  "limit": 5,
  "category": "optional",
  "server_id": "optional"
}
```

Return stable Scanner identifiers needed for follow-up schema retrieval or execution, including `toolId`, `serverId`, qualified/original name, summary, and score where available.

### 7.2 `mcp_get_schema`

Purpose: retrieve full input schemas only for selected search results.

Backend mapping:

```text
mcp_get_schema
  -> POST /api/v1/tools/schemas
```

Use stable Scanner `toolIds` over display names. The Scanner server accepts legacy `toolNames` as a compatibility fallback, but BackendOS sends canonical `toolIds`.

Recommended arguments:

```json
{
  "tool_ids": ["..."]
}
```

### 7.3 `mcp_call`

Purpose: execute an MCP tool owned by MCP-Scanner.

Backend mapping:

```text
mcp_call
  -> resolve authoritative Scanner record
  -> POST /api/v1/servers/:serverId/tools/:toolName/call
```

BackendOS ownership routing into this logical capability is still by opaque request-scoped `action(tool_id)`. Inside `mcp_call`, however, the current public Scanner execution endpoint is explicitly keyed by `serverId + toolName`, so the v1 logical arguments mirror that public contract rather than inventing unsupported Scanner-side `tool_id` execution.

Current v1 arguments:

```json
{
  "server_id": "scanner-server-id",
  "tool_name": "exact-tool-name",
  "arguments": {}
}
```

The `server_id` and `tool_name` values should come from Scanner discovery results. A future Scanner endpoint that executes directly by `toolId` can tighten this inner contract without changing ChatGPT's outer `get_tools + action` connector surface.

BackendOS resolves that ID to `serverId` and original tool name before calling Scanner.

## 8. ChatGPT Electron contract

### 8.1 Connector-level schema must remain frozen

ChatGPT must continue to discover exactly two connector actions for the client-harness lane:

```text
get_tools
action
```

Do not expose the following directly as native connector actions:

```text
mcp_search
mcp_get_schema
mcp_call
```

Doing so would reintroduce connector snapshot/versioning problems and create a second tool ownership path.

### 8.2 `get_tools()` after integration

Today `get_tools()` projects the active request-scoped client registry. After integration it should call a catalog composer that returns:

```text
existing client registry entries
+ Scanner meta entries when enabled and available
```

The returned opaque context should remain valid for both owner types during the request lifecycle.

The context must carry enough internal correlation for `action()` to resolve the same catalog snapshot without guessing which active request is intended.

### 8.3 `action()` after integration

`action(context, tool_id, input)` becomes a single facade with an ownership-aware branch:

```text
resolve context
  -> resolve opaque tool_id
      -> owner == client_harness
           -> existing validation
           -> existing _relay_client_tool_request()
           -> existing continuation semantics

      -> owner == mcp_scanner
           -> Scanner schema validation
           -> Scanner adapter call
           -> return real Scanner result to ChatGPT MCP call
```

The client-owned branch must remain behaviorally identical to the current implementation.

Scanner execution must never emit a fake OpenAI client tool call and must never enter the `role=tool` client continuation path, because Scanner itself is the executor for Scanner-owned tools.

## 9. Gemini and DeepSeek contract

Gemini and DeepSeek do not need the ChatGPT connector facade.

For these providers, BackendOS should compose the normal provider-visible tool list as:

```text
existing ctx.tools
+ Scanner meta-tools when enabled
```

Then use the existing authoritative prompt/native-grammar generation pipeline.

Requirements:

- preserve the exact client tool schemas already supplied in `ctx.tools`;
- do not strip a client tool because Scanner has a similarly named discovered tool;
- do not append hundreds of raw Scanner-discovered schemas;
- route parsed `mcp_search`, `mcp_get_schema`, and `mcp_call` calls through the Scanner adapter before the ordinary client-owned tool continuation branch;
- preserve all current stream, harvest, terminal, retry, and provider-tab lifecycle semantics.

## 10. Scanner adapter boundary

Add a BackendOS-owned, transport-neutral Scanner adapter rather than placing REST calls directly in provider code.

Suggested module boundary:

```text
bridge_core/mcp_scanner/
  __init__.py
  client.py          # localhost REST transport, auth, timeout, error normalization
  catalog.py         # fixed meta schemas + unified catalog composition helpers
  dispatch.py        # search/schema/call mapping and validation
  models.py          # typed internal records if useful
```

Exact filenames may be adjusted to repository conventions during implementation, but responsibilities should remain separate.

The adapter owns:

- Scanner base URL;
- optional auth token handling;
- bounded connect/read timeouts;
- health state;
- fingerprint/ETag caching;
- normalization of Scanner success/error responses;
- fixed LLM-facing meta-tool schemas;
- Scanner tool ID resolution;
- secret-safe diagnostics.

It must not own:

- provider tab lifecycle;
- client tool correlation;
- DelegationBroker state;
- OpenAI `role=tool` continuation;
- prompt rendering;
- Electron/Extension UI.

## 11. Scanner identity and collision policy

Do not reuse MCP-Scanner's human-readable tool name as the sole BackendOS identity.

Recommended identity chain:

```text
BackendOS catalog tool_id
    -> owner=mcp_scanner
    -> scanner toolId
    -> scanner serverId + originalName
```

For client tools:

```text
BackendOS catalog tool_id
    -> owner=client_harness
    -> existing request-scoped client name / MCP-safe alias
```

The same display name may legally exist under both owners because dispatch is by opaque ID, not by name.

## 12. Settings and lifecycle policy

Introduce a normalized BackendOS setting, proposed name:

```text
mcp_scanner_integration_enabled = true
```

Optional transport settings if not environment-only:

```text
mcp_scanner_base_url = "http://127.0.0.1:38450/api/v1"
mcp_scanner_request_timeout_ms
```

Secrets such as an auth token should not be stored in dashboard-visible settings unless the existing secret handling contract explicitly supports it. Prefer environment/secure host configuration.

### 12.1 Dashboard behavior

Both Extension and Electron dashboards should expose the same policy:

- integration defaults to **ON**;
- the control is visually **locked by default**;
- normal clicking while locked does not silently change the setting;
- an explicit user confirmation is required to unlock or disable it;
- confirmation explains that disabling removes only Scanner augmentation and does not disable ordinary client-harness tools;
- once the change is saved, both UI and BackendOS authoritative settings must agree after refresh/remount/restart;
- the control must expose Scanner health separately from the enable/disable setting.

Recommended states:

```text
Enabled + Ready
Enabled + Degraded/Unavailable
Disabled by user
Locked
```

Do not use `Enabled=false` as a health signal.

### 12.2 UI parity

Electron and Extension should use the same labels and state semantics even if their implementation files differ.

The Extension's existing confirmation/modal infrastructure should be reused rather than adding native browser `confirm()` if the dashboard already has a custom dialog helper.

Electron should mirror the Extension interaction and persistence contract, not create an Electron-only settings interpretation.

## 13. Failure and degradation semantics

### Scanner unavailable during catalog build

Expected behavior:

```text
client tools remain available
Scanner meta-tools remain present while the integration toggle is ON
invoking a Scanner meta-tool returns a Scanner-owned scoped failure
request does not fail merely because Scanner is down
```

Health is diagnostic state, not catalog ownership. Do not silently flip the integration toggle or remove Scanner capabilities because a health probe failed; doing so would make provider-visible schemas depend on transient process availability. The dashboard reports Enabled and Health separately.

Do not silently serve stale execution identities if the Scanner registry fingerprint has changed and identity validity is unknown.

### Scanner fails after a meta-tool was selected

Return a structured Scanner-owned failure to the model. Do not reroute to a client tool with the same name.

Example normalized error classes:

```text
SCANNER_UNAVAILABLE
SCANNER_TIMEOUT
SCANNER_AUTH_FAILED
SCANNER_TOOL_NOT_FOUND
SCANNER_SCHEMA_CHANGED
SCANNER_EXECUTION_FAILED
```

### Client tool path fails

Preserve current error and continuation semantics. Scanner integration must not intercept, wrap, or reinterpret existing client-tool errors unless a generic catalog owner wrapper is required, in which case compatibility tests must prove unchanged consumer-visible behavior.

## 14. Fingerprint and caching policy

MCP-Scanner already exposes `/api/v1/tools/fingerprint` with ETag support.

BackendOS should use it to avoid repeated catalog scans while keeping Scanner metadata fresh.

Suggested rules:

1. Cache Scanner health and fingerprint for a short bounded interval.
2. Rebuild Scanner meta context when fingerprint changes.
3. Never cache request-scoped client tools globally.
4. Never merge Scanner-discovered raw tools directly into the client registry.
5. Cache only Scanner metadata that is safe to share across requests.

Client tool registries remain request-scoped and continue to be owned by DelegationBroker.

## 15. Prompt policy

Scanner integration should require only a compact instruction contract.

For Gemini/DeepSeek, the generated prompt should explain the three-step behavior:

```text
1. Use ordinary client tools directly when one already matches the task.
2. Use mcp_search only when a local MCP capability is needed or likely useful.
3. Use mcp_get_schema for selected Scanner tools before execution when the search result does not already provide a sufficient schema.
4. Use mcp_call with the exact Scanner tool identity and schema-valid input.
```

Do not instruct the model to prefer Scanner over a matching client-owned native tool.

For ChatGPT Electron, equivalent guidance belongs in the descriptions/result metadata of `get_tools` and the Scanner catalog entries. Do not expand the native connector schema.

## 16. Proposed implementation touchpoints

The exact diff must be re-confirmed immediately before coding because the worktree is currently dirty. Expected touchpoints are:

### BackendOS

- `bridge_core/settings_manager.py`
  - normalized Scanner enable setting and bounded non-secret transport settings;
- new `bridge_core/mcp_scanner/*`
  - Scanner adapter, schemas, ownership-aware catalog helpers;
- `mcp_core/mcp_protocol.py`
  - compose Scanner entries into client-harness `get_tools` result;
  - owner-aware `action()` dispatch;
- `mcp_core/mcp_schema.py`
  - keep connector-level `get_tools` + `action` fixed; update descriptions only if needed;
- `bridge_core/pipeline/prompt_builder.py` and/or the authoritative tool composition stage
  - inject Scanner meta-tools for Gemini/DeepSeek without deleting client tools;
- `bridge_core/pipeline/stream_orchestrator.py`
  - only if Scanner meta-calls currently pass through the same parsed-tool dispatch point and need an owner-specific execution branch;
- `bridge_core/pipeline/kernel_dispatcher.py`
  - should normally remain client-registry ownership code; change only if unified catalog correlation requires a minimal extra field;
- public settings/API schemas used by both dashboards;
- new focused tests plus existing Hub/client continuation regression suites.

### Electron Provider Host

- authoritative settings snapshot/IPC mapping in `external_electron/src/*`;
- dashboard HTML/renderer settings control;
- Electron dashboard parity tests.

Electron must not independently call MCP-Scanner for provider execution. BackendOS remains the integration owner.

### Chrome Extension

- dashboard control markup and `dashboard.js` persistence/hydration;
- dashboard UI contract tests;
- no provider content script should call Scanner directly.

### MCP-Scanner

No change is required merely to integrate the current API. Modify Scanner only if implementation reveals a missing stable identity, error, or auth contract that cannot be represented safely through the existing API.

## 17. Implementation phases

### Phase 0 — Baseline and contract freeze

Before editing:

1. Record `git status` in all affected repositories.
2. Preserve all pre-existing dirty files.
3. Run focused baseline tests for:
   - ChatGPT `get_tools + action`;
   - client deferred/browser continuation;
   - Gemini/DeepSeek tool prompt composition;
   - dashboard settings persistence.
4. Start MCP-Scanner in an isolated/known configuration only if runtime testing requires it.
5. Capture current Scanner `/health`, `/fingerprint`, `/tools/search`, `/tools/schemas`, and one harmless call contract.

Gate: no implementation until baseline ownership and failure semantics are reproducible.

### Phase 1 — Backend Scanner adapter

Implement the Scanner REST adapter and fixed three-meta-tool schemas without connecting them to providers yet.

Tests:

- health success/failure;
- auth failure;
- search normalization;
- schema retrieval;
- execution success/error/timeout;
- fingerprint 200/304;
- secret-safe logging.

### Phase 2 — Ownership-aware unified catalog

Add the internal owner-qualified catalog composition layer.

Tests must prove:

- client-only catalog unchanged when Scanner is OFF;
- client tools remain byte/structure compatible where required;
- Scanner ON adds exactly the fixed meta entries;
- client `mcp_search` name collision does not steal Scanner ownership;
- Scanner down does not remove client tools;
- no global cache contains request-scoped client schemas.

### Phase 3 — ChatGPT Electron integration

Wire the unified catalog behind existing `get_tools()` and owner-aware dispatch behind existing `action()`.

Hard gate:

```text
tools/list for client_harness == [get_tools, action]
```

Tests:

- `get_tools()` returns client + Scanner entries when enabled;
- `action()` on client entry follows current client continuation path exactly;
- `action()` on Scanner entry executes through Scanner and returns the real result directly;
- `browser_continuation` remains unchanged for client tools;
- `mcp_deferred_result` remains unchanged for client tools;
- context/tool IDs reject stale or foreign contexts;
- concurrent roots cannot resolve each other's catalog entries.

### Phase 4 — Gemini/DeepSeek integration

Expose Scanner meta-tools through the normal BackendOS tool grammar/prompt path for both Electron and Extension routes.

Tests:

- provider-visible client tools remain present;
- exactly three Scanner meta-tools are appended when enabled and healthy;
- OFF removes only Scanner meta-tools;
- Scanner-owned calls bypass client continuation;
- client-owned calls still emit normal client tool calls;
- native grammar profiles remain valid;
- stream/terminal behavior is unchanged.

### Phase 5 — Dashboard parity

Add the locked-default-ON toggle to both Electron and Extension dashboards.

Tests:

- default hydrate = ON + locked;
- locked click cannot change authoritative state;
- explicit confirmation unlocks/disables;
- cancel confirmation preserves ON;
- refresh/remount/restart preserves user choice;
- Electron and Extension display the same effective setting;
- Scanner health is shown independently from enable state;
- disabling Scanner leaves client tools enabled.

### Phase 6 — Cross-provider integration matrix

Run the complete matrix with a harmless Scanner fixture tool and a harmless client fixture tool.

| Route | Provider | Client tool | Scanner search/schema/call | Expected |
|---|---|---:|---:|---|
| Electron | ChatGPT | Yes | Yes | Both owners work through fixed `get_tools/action` facade |
| Electron | Gemini | Yes | Yes | Both owners visible through normal tool grammar |
| Electron | DeepSeek | Yes | Yes | Both owners visible through normal tool grammar |
| Extension | Gemini | Yes | Yes | Both owners visible through normal tool grammar |
| Extension | DeepSeek | Yes | Yes | Both owners visible through normal tool grammar |

Also test Scanner OFF and Scanner unavailable for every relevant route.

## 18. Regression and failure-injection matrix

Critical cases:

| Case | Expected result |
|---|---|
| Scanner disabled | Existing client flow identical to baseline |
| Scanner process absent | Client tools still function; Scanner state degraded |
| Scanner search timeout | Structured Scanner failure; no client-path fallback |
| Scanner schema changed after search | Reject stale identity/schema or refresh deterministically |
| Scanner tool process crashes | Structured execution failure; provider stream remains coherent |
| Client tool and Scanner meta-tool share same display name | Dispatch remains owner-correct by opaque ID |
| Two simultaneous ChatGPT roots | Catalog contexts remain isolated |
| Client tool pending while Scanner action occurs in another root | No correlation cross-talk |
| Backend restart | Persisted settings recover; stale request-scoped client catalog is not revived incorrectly |
| UI rapid toggle / stale save response | Newer user intent wins; authoritative setting remains consistent |
| Scanner enabled but auth token invalid | Health/error visible; client tools unaffected |

## 19. Acceptance criteria

### AC1 — Client tool preservation

With Scanner OFF, a request containing client tools produces the same provider-visible client tool contract and the same continuation behavior as the pre-integration baseline.

Required evidence: regression tests plus at least one real client-harness round trip.

### AC2 — ChatGPT connector stability

ChatGPT Electron `client_harness` MCP `tools/list` remains exactly two actions: `get_tools`, `action`.

Required evidence: MCP protocol test and live connector inspection.

### AC3 — Unified ChatGPT catalog

With Scanner ON, `get_tools()` returns both client-owned tools and the three Scanner-owned meta-capabilities, each with collision-safe opaque identity and authoritative owner mapping.

Required evidence: unit/contract tests and one live ChatGPT query asking for available tools.

### AC4 — Owner-correct execution

`action()` on a client-owned entry uses the existing client continuation path; `action()` on a Scanner-owned entry executes through MCP-Scanner and does not emit a fake client tool call.

Required evidence: cross-boundary tests from MCP request to final execution consumer.

### AC5 — Gemini/DeepSeek parity

Gemini and DeepSeek on both supported host routes receive existing client tools plus Scanner meta-tools when enabled, with no provider-specific Scanner business logic.

Required evidence: prompt/tool-list fixtures plus runtime provider smoke tests.

### AC6 — Safe degradation

Scanner unavailability cannot disable or corrupt ordinary client tools.

Required evidence: failure-injection test with Scanner port unavailable.

### AC7 — Dashboard policy

Electron and Extension expose a default-ON locked Scanner integration control. Disabling requires explicit user confirmation and affects Scanner augmentation only.

Required evidence: dashboard behavior tests, persisted settings readback, refresh/remount test.

### AC8 — No ownership/name collision

A client tool whose display name collides with a Scanner meta-tool or Scanner-discovered tool is still routed to its original owner.

Required evidence: explicit collision test.

## 20. Verification commands to define during implementation

At minimum the implementation phase should run focused suites covering:

```text
tests/test_behavior_mcp_hub_surface.py
tests/test_chatgpt_deferred_mcp_result_lifecycle.py
tests/test_behavior_single_worker_client_tool_loop.py
tests/test_electron_provider_host_routing.py
tests/test_mcp_openai_adapter.py
new Scanner adapter/catalog/dispatch tests
Electron dashboard contract tests
Extension dashboard contract tests
```

Then run syntax/compile checks and `git diff --check` in every modified repository.

Live E2E must be classified separately from unit/contract PASS. A simulated Scanner response is not sufficient to claim real MCP process execution works.

## 21. Rollback strategy

The primary rollback switch is:

```text
mcp_scanner_integration_enabled = false
```

Rollback must restore the pre-integration client tool behavior without requiring:

- removal of client registries;
- connector recreation;
- ChatGPT MCP schema changes;
- provider profile reset;
- Extension reinstall;
- Electron profile deletion.

Because ChatGPT's connector-level schema remains `get_tools + action`, disabling Scanner should require only a BackendOS setting change and catalog recomposition, not connector re-verification.

## 22. Resolved implementation decisions and remaining E2E work

Resolved in source:

1. Scanner auth is environment-only (`MCP_SCANNER_AUTH_TOKEN`, with the existing compatibility fallback) and is not exposed in either dashboard.
2. Scanner presentation is composed at BackendOS provider/catalog boundaries; Electron and Extension do not call Scanner directly.
3. Search exposes `toolId`; schema retrieval uses canonical `toolIds`. Scanner's legacy `toolNames` compatibility path is not used by BackendOS.
4. ChatGPT keeps exactly two connector-native tools (`get_tools`, `action`). The three Scanner logical capabilities are request-scoped descriptors returned by `get_tools()` and dispatched by owner-aware opaque `tool_id` routing.
5. `mcp_call` v1 mirrors Scanner's actual public execution endpoint (`serverId + toolName + arguments`). The outer BackendOS action remains opaque-ID routed, so this does not reintroduce owner/name collision at the connector boundary.
6. Electron and Extension expose the same default-ON integration state with a per-dashboard-session unlock confirmation; Enabled and Health are separate states.

Still pending before claiming full live integration:

- start a real MCP-Scanner process and verify status/search/schema/call through BackendOS;
- inspect a live ChatGPT connector turn and confirm the native surface remains exactly `get_tools + action` while `get_tools()` contains client tools plus Scanner descriptors;
- run live Gemini/DeepSeek provider smoke tests for Scanner continuation and verify ordinary client tools remain unchanged.

## 23. Final architectural invariant

The implementation is correct only if all of the following remain true simultaneously:

```text
Client harness owns client tools.
MCP-Scanner owns Scanner-discovered MCP execution.
BackendOS owns catalog composition, routing, provider presentation, and correlation.
ChatGPT Electron keeps a stable 2-action MCP connector facade.
Gemini/DeepSeek keep the normal BackendOS prompt/tool grammar path.
Scanner ON augments capabilities.
Scanner OFF or Scanner failure never removes ordinary client capabilities.
Opaque ownership identity, not display name, determines execution path.
```

No implementation should begin by deleting or rewriting existing client-tool schemas. The first implementation milestone must be an additive, owner-qualified catalog with regression evidence that the current client path is unchanged.
