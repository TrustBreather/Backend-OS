# BackendOS MCP Ingress — OpenAI Secure Tunnel First Plan

**Status:** PLAN ONLY — NO IMPLEMENTATION

**Date:** 2026-11-02

**Scope:** BackendOS ChatGPT MCP ingress, Electron `electron_dom`, OpenAI Secure MCP Tunnel ownership, generic connector identity, launcher lifecycle, and later Tailscale/ngrok expansion.

**Explicit non-goal:** This document does not authorize code/config/runtime changes, tunnel creation, connector mutation, credential migration, process restart, or release activity. It defines the target architecture and verification gates only.

---

## 1. Decision

BackendOS should converge on a **single ChatGPT MCP connector/app** backed primarily by **OpenAI Secure MCP Tunnel**.

The OpenAI tunnel is an **MCP ingress transport**, not the owner of BackendOS tool semantics and not a reason to route ordinary ChatGPT requests through vendored `codex-chatgpt-web`.

The intended default architecture is:

```text
OpenAI-compatible Client
  -> POST /v1/chat/completions
  -> BackendOS canonical pipeline
  -> Electron ChatGPT provider (electron_dom)
  -> ChatGPT Web
  -> @<BackendOS connector>
  -> OpenAI Secure MCP Tunnel
  -> BackendOS-owned MCP stdio entrypoint
  -> canonical mcp_core schema/executor
  -> BackendOS behavior / delegation / tool semantics
```

The response plane remains independent:

```text
ChatGPT Web
  -> Electron DOM observation
  -> ProviderWorker / Swarm stream
  -> BackendOS StreamOrchestrator
  -> OpenAI-compatible SSE/JSON
  -> Client
```

Tailscale Funnel and ngrok should later implement the **same MCP ingress contract** as optional alternatives. They must not create a second tool registry, second connector semantic model, or provider-specific business logic.

---

## 2. Current verified architecture relevant to this plan

### 2.1 Client-facing plane

BackendOS already owns `POST /v1/chat/completions` through `openai_bridge.py` and the shared pipeline:

```text
GatewayPipeline
  -> PluginRegistry
  -> MessageNormalizer
  -> PromptBuilder
  -> KernelDispatcher
  -> StreamOrchestrator
```

This remains the normal entrypoint for Cline/Roo/Cursor/Aider-style clients.

### 2.2 ChatGPT provider plane

Ordinary Electron ChatGPT defaults to `electron_dom` and does not require `codex-chatgpt-web` for load/probe/model selection/prompt submit/response observation.

BackendOS already preserves the connector metadata across the enqueue boundary:

```text
mention_connector = true
connector_name = bridge_settings.backendos_connector_display_name
```

Electron then selects and verifies the corresponding ChatGPT connector pill before submitting the prompt.

For the Electron ChatGPT route, BackendOS intentionally suppresses generated textual tool/native-grammar guidance because capabilities are supplied through the ChatGPT MCP connector boundary.

### 2.3 BackendOS MCP semantic core

BackendOS already owns canonical MCP definitions and execution through:

```text
mcp_core/mcp_schema.py
mcp_core/mcp_executor.py
mcp_sse_router.py
```

The current HTTP/SSE surface is:

```text
/mcp/sse
/mcp/messages
```

`mcp_sse_router.py` can select normal or Hub MCP tool surfaces from BackendOS settings/profile. This means one connector can expose different server-side capabilities without creating multiple ChatGPT connectors.

### 2.4 OpenAI/MCP wire adapter

`bridge_core/mcp_openai_adapter.py` is transport-neutral. It translates MCP/OpenAI schemas and tool-loop representations but does not own provider routing, MCP ingress, browser lifecycle, or `/v1/chat/completions`.

This plan keeps that boundary unchanged.

### 2.5 OpenAI Secure MCP Tunnel behavior in the vendored runtime

The vendored `codex-chatgpt-web` Full runtime currently configures an OpenAI tunnel using:

```text
tunnel_id
runtime key file
tunnel client binary
OpenAI control plane
--mcp-command <local command>
```

The local command currently resolves to the vendored runtime's own MCP process:

```text
<runtime command> mcp --contract <native|safe> --broker-socket <path>
```

Therefore the OpenAI tunnel is **not merely an HTTP reverse proxy to `/mcp/sse`**. It launches/connects to a local MCP command.

That distinction is the main architectural constraint for Phase 1.

---

## 3. Target ownership model

The implementation must separate four owners.

### 3.1 BackendOS canonical MCP owner

Owns:

- tool schemas;
- tool execution semantics;
- Hub-vs-standard tool policy;
- call/result identity and correlation;
- delegation/session lifecycle;
- authorization policy at BackendOS boundaries;
- persistence/recovery semantics where applicable.

It must remain independent of tunnel provider.

### 3.2 MCP ingress provider

Owns only external reachability and connection lifecycle.

Target conceptual contract:

```text
McpIngressProvider
  start()
  status()
  stop()
  connector_descriptor()
```

Initial provider:

```text
openai_tunnel
```

Future providers:

```text
tailscale_funnel
ngrok
```

The exact class/module names are implementation decisions; the ownership boundary is mandatory.

### 3.3 Electron ChatGPT provider

Owns:

- ChatGPT page lifecycle;
- model selection;
- connector row selection;
- connector pill verification;
- prompt submission;
- response observation and terminal detection.

It must not own tunnel credentials, tunnel subprocesses, MCP schema, or MCP execution.

### 3.4 Optional vendored `codex_runtime`

`codex_runtime` remains an explicit advanced/compatibility transport.

It may use OpenAI tunnel infrastructure for its own Full runtime behavior, but it must not be required merely because:

- ChatGPT is selected;
- ChatGPT Hub behavior is enabled;
- the default Electron ChatGPT route needs MCP capabilities.

---

## 4. Required representation boundary: HTTP/SSE MCP vs OpenAI tunnel stdio MCP

This is the most important implementation gate.

BackendOS currently exposes MCP over HTTP/SSE, while OpenAI Secure MCP Tunnel expects a local `--mcp-command`.

The preferred target is a **BackendOS-owned stdio MCP entrypoint** that calls the same canonical MCP schema/executor used by `mcp_sse_router.py`.

Target shape:

```text
                       +-----------------------+
                       | BackendOS MCP Core    |
                       | schema + executor     |
                       +-----------+-----------+
                                   |
                   +---------------+---------------+
                   |                               |
                   v                               v
          HTTP/SSE MCP transport           stdio MCP transport
          /mcp/sse + messages              BackendOS MCP command
                   |                               |
                   v                               v
          Tailscale / ngrok              OpenAI Secure MCP Tunnel
```

### Why this is preferred

- one tool registry;
- one executor;
- one Hub/standard policy implementation;
- no loopback HTTP requirement for OpenAI tunnel;
- no dependency on vendored ChatGPT runtime just to serve MCP;
- future transports become adapters rather than semantic forks.

### Rejected architectural shortcuts

The implementation phase should reject these unless new evidence proves they are required:

1. Making `codex-chatgpt-web ... mcp` the canonical BackendOS MCP server.
2. Duplicating `mcp_core` schema/execution logic in Electron/Node.
3. Teaching the OpenAI tunnel path a separate Hub tool registry.
4. Proxying OpenAI tunnel calls through `/v1/chat/completions`.
5. Making ChatGPT Hub mode implicitly switch `electron_dom` to `codex_runtime`.
6. Silently falling back from OpenAI tunnel to ngrok/Tailscale after an authentication or tunnel failure.

---

## 5. Connector identity strategy

The long-term connector/app name should be provider-neutral, for example:

```text
BackendOS
```

The current `Codex Native2` name must be treated as a compatibility value, not a permanent architectural identity.

### Migration rule

Do not rename the configured connector in code before the ChatGPT-side connector/app is actually renamed or recreated.

Required migration sequence:

```text
1. Keep current configured name working.
2. Add one canonical configurable connector display-name field.
3. Verify exact ChatGPT connector selection by that name.
4. Rename/reconfigure the ChatGPT app once.
5. Switch the BackendOS configured display name.
6. Remove hard-coded legacy fallback only after compatibility coverage passes.
```

The connector name controls UI selection only. It must not select Hub mode, transport mode, or tool semantics.

---

## 6. Configuration model

The implementation should converge on one explicit MCP ingress selector.

Proposed configuration shape (names are provisional):

```text
BACKENDOS_MCP_INGRESS_PROVIDER=openai_tunnel

# OpenAI tunnel provider
BACKENDOS_OPENAI_MCP_TUNNEL_ID=tunnel_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE=<absolute path>
BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN=<absolute path or discovered binary>

# Shared connector identity
BACKENDOS_CONNECTOR_DISPLAY_NAME=BackendOS
```

Future values:

```text
BACKENDOS_MCP_INGRESS_PROVIDER=tailscale_funnel
BACKENDOS_MCP_INGRESS_PROVIDER=ngrok
```

### Credential rules

- Runtime key content must never be stored in `bridge_settings.json`.
- Runtime key content must never be sent to Electron renderer/UI/status payloads.
- Runtime key content must never be logged.
- Configuration should store/reference only an absolute key-file path.
- The key file must remain outside source control.
- Tunnel status must redact command lines and credential-bearing arguments.
- A tunnel ID may be displayed as non-secret metadata, but status output should still avoid unnecessary exposure.

---

## 7. Lifecycle ownership

The root BackendOS launcher/supervisor should own MCP ingress lifecycle.

Target sequence:

```text
BackendOS launcher
  -> validate selected ingress configuration
  -> validate required binaries/key file
  -> start BackendOS application/core
  -> start or attach selected MCP ingress provider
  -> verify MCP transport readiness
  -> expose readiness to Electron/control-plane status
```

Exact startup ordering may change after the stdio MCP entrypoint is implemented, but the following invariant is required:

> Electron must not be considered ChatGPT-MCP-ready until both the ChatGPT provider surface and the selected BackendOS MCP ingress are healthy.

### Process ownership

The launcher must track exact child process identity/PID or provider-native lifecycle handles.

Do not:

- kill tunnel processes by broad executable-name pattern when a specific owned process is available;
- terminate a user-owned OpenAI tunnel session;
- reuse a tunnel ID concurrently from two independent owners without explicit support;
- leave orphaned tunnel/MCP child processes after normal BackendOS shutdown.

---

## 8. Interaction with `codex_runtime`

OpenAI Secure MCP Tunnel must not recreate the previous vendor-first coupling.

Required rule:

```text
chatgptTransport == electron_dom
  -> Electron-owned ChatGPT browser path
  -> BackendOS-owned MCP ingress
  -> codexRuntime may be null

chatgptTransport == codex_runtime
  -> vendored Responses/browser runtime path
  -> runtime-specific tunnel behavior allowed
```

### Tunnel collision gate

Before implementation, determine whether one OpenAI `tunnel_id` can have multiple simultaneous runtime owners.

Until proven safe, assume **one active owner per tunnel ID**.

Therefore the implementation must choose one of these explicit policies:

1. **Preferred:** BackendOS MCP ingress owns one tunnel ID for the normal `electron_dom` connector; optional `codex_runtime` Full mode uses a different tunnel ID.
2. If OpenAI officially supports safe shared ownership, document and test it before reuse.
3. Never have BackendOS and vendored runtime race to connect the same tunnel ID silently.

---

## 9. Hub behavior remains server-side policy

`chatgpt_hub_enabled` must remain a behavior/capability switch, not a transport selector.

Target behavior:

```text
Single ChatGPT connector/app
        |
        v
OpenAI Secure MCP Tunnel
        |
        v
BackendOS MCP core
        |
        +-- Hub OFF -> standard MCP surface
        |
        +-- Hub ON  -> Hub orchestration MCP surface
```

This preserves the account constraint of using one ChatGPT connector while allowing BackendOS to change capability policy server-side.

### Cache/reconnect risk

ChatGPT may cache `tools/list` for a connector/session. The implementation must not assume dynamic Hub ON/OFF tool changes are instantly visible.

The live test matrix must determine whether a Hub-mode transition requires:

- no action;
- a connector reconnect;
- a new conversation;
- an explicit MCP capability refresh.

Do not create a second connector merely to hide an unresolved cache problem.

---

## 10. Phased implementation plan

### Phase 0 — Contract proof, no production behavior change

Goal: prove the OpenAI tunnel contract that BackendOS must implement.

Tasks:

1. Confirm the exact tunnel-client version/binary currently used by the vendored Full runtime.
2. Confirm required `runtimes connect` arguments and lifecycle/status/stop semantics.
3. Confirm MCP protocol version and stdio framing expected by `--mcp-command`.
4. Confirm whether `notifications/initialized` is required and who sends it.
5. Confirm tunnel ID ownership/concurrency behavior.
6. Confirm how ChatGPT connector identity/app name maps to the tunnel ID.
7. Record sanitized fixtures of initialize -> tools/list -> tools/call -> result.

Acceptance:

- `VERIFIED`: documented OpenAI tunnel/MCP command contract with sanitized evidence.
- `VERIFIED`: no code path requires `codex_runtime` merely to establish the default ChatGPT MCP connection.
- `BLOCKED` if the tunnel cannot launch a BackendOS-owned MCP command independently of the vendored runtime.

### Phase 1 — BackendOS stdio MCP transport

Goal: expose the existing canonical MCP core through stdio without changing semantics.

Tasks:

1. Add a small BackendOS-owned MCP stdio entrypoint.
2. Reuse `mcp_core.mcp_schema` and `mcp_core.mcp_executor` directly.
3. Keep normal-vs-Hub surface resolution in one authoritative policy helper shared by HTTP/SSE and stdio transports.
4. Add initialize/ping/tools/list/tools/call protocol coverage.
5. Add malformed JSON-RPC, unknown method, invalid tool, cancellation/EOF and clean shutdown coverage.

Acceptance:

- HTTP/SSE and stdio expose semantically identical tool definitions for the same profile/settings snapshot.
- The same tool call produces equivalent canonical executor input/result through both transports.
- No vendor runtime import is required by the stdio entrypoint.

### Phase 2 — OpenAI tunnel ingress provider

Goal: make OpenAI Secure MCP Tunnel the first-class BackendOS MCP ingress.

Tasks:

1. Add an ingress provider abstraction owned by BackendOS launcher/supervisor.
2. Implement `openai_tunnel` against the validated tunnel-client contract.
3. Pass only the BackendOS stdio MCP command to `--mcp-command`.
4. Store tunnel config as paths/IDs, never secret contents.
5. Add exact readiness, health, stop and restart semantics.
6. Surface bounded/redacted ingress status to Electron/control-plane diagnostics.

Acceptance:

- OpenAI tunnel reaches the BackendOS stdio MCP server without starting `codex-chatgpt-web`.
- Tunnel failure is visible and does not silently switch transport.
- Restart/shutdown leaves no BackendOS-owned orphan process.

### Phase 3 — Decouple ChatGPT Hub from vendored runtime

Goal: make `electron_dom + OpenAI MCP ingress` the normal ChatGPT+MCP architecture.

Tasks:

1. Remove `chatgptHubEnabled` from `codexRuntimeRequired` calculation.
2. Remove Hub-enabled-only activation of vendored BrowserHost/CDP runtime where it exists solely for `codex_runtime`.
3. Keep explicit `chatgptTransport=codex_runtime` as the only selector for that runtime.
4. Preserve connector-name enqueue metadata and exact connector-pill verification.
5. Keep ChatGPT Electron textual tool/native-grammar suppression unchanged.

Acceptance:

- `electron_dom`, Hub OFF: works with `config.codexRuntime == null`.
- `electron_dom`, Hub ON: works with `config.codexRuntime == null`.
- `codex_runtime`: still works when explicitly selected.
- Hub toggle never changes physical provider transport for an already-owned Electron ChatGPT tab.

### Phase 4 — Generic connector identity migration

Goal: remove Codex-specific branding from the shared BackendOS connector.

Tasks:

1. Define one authoritative connector display-name setting.
2. Keep `Codex Native2` as a temporary compatibility default/alias only during migration.
3. Rename the ChatGPT-side connector/app to the generic BackendOS name once.
4. Verify Electron exact row selection and pill persistence with the new name.
5. Remove duplicated hard-coded connector-name fallbacks after migration coverage passes.

Acceptance:

- one configured connector name crosses settings -> enqueue -> queue -> Electron -> verified ChatGPT connector pill unchanged;
- no Hub/Codex behavior is inferred from the display name;
- one ChatGPT connector serves both Hub OFF and Hub ON.

### Phase 5 — Launcher and UX integration

Goal: make MCP ingress state observable without coupling UI to provider internals.

Tasks:

1. Add ingress provider/status to lifecycle snapshot.
2. Distinguish:

```text
chatgpt_response_plane = electron_dom | codex_runtime
mcp_ingress_provider   = openai_tunnel | tailscale_funnel | ngrok
mcp_ingress_status     = ready | starting | unavailable | error
chatgpt_connector      = verified | select_on_send | selection_failed
```

3. Avoid exposing runtime key contents, command-line secrets, cookies, prompts or responses.
4. UI toggle for Hub behavior changes behavior only; it does not rewrite ingress/transport automatically.

### Phase 6 — Add Tailscale Funnel provider

Goal: add a public HTTPS alternative using the same MCP semantic core.

Tasks:

1. Implement `tailscale_funnel` as another `McpIngressProvider`.
2. Reuse the existing `/mcp/sse` HTTP/SSE transport.
3. Keep OAuth/public metadata handling transport-specific but schema/execution transport-neutral.
4. Add explicit config migration from current `TUNNEL_PROVIDER` behavior.

Acceptance:

- switching from `openai_tunnel` to `tailscale_funnel` changes reachability only;
- MCP tool schemas/results and ChatGPT Hub semantics remain unchanged.

### Phase 7 — Add ngrok provider

Goal: preserve ngrok as development/fallback ingress under the same contract.

Tasks:

1. Implement `ngrok` through the shared ingress abstraction.
2. Reuse HTTP/SSE MCP and OAuth/public URL updater where applicable.
3. Make URL rotation/reconnect explicit and observable.
4. Do not silently select ngrok when OpenAI tunnel fails.

---

## 11. Verification matrix

### 11.1 Transport matrix

| ChatGPT transport | MCP ingress | Hub | Expected |
|---|---|---:|---|
| `electron_dom` | `openai_tunnel` | OFF | normal ChatGPT turn + standard MCP surface |
| `electron_dom` | `openai_tunnel` | ON | ChatGPT reasoning + Hub MCP surface |
| `electron_dom` | unavailable | OFF/ON | fail visibly when connector capability is required; no vendor fallback |
| `codex_runtime` | runtime-owned OpenAI tunnel | explicit | existing compatibility lane preserved |
| `electron_dom` | `tailscale_funnel` | OFF/ON | future parity with OpenAI ingress semantics |
| `electron_dom` | `ngrok` | OFF/ON | future parity with OpenAI ingress semantics |

### 11.2 MCP protocol matrix

For every ingress provider where applicable:

```text
initialize
notifications/initialized
ping
tools/list
tools/call success
tools/call error
unknown method
malformed request
disconnect
restart/reconnect
```

### 11.3 Behavior matrix

Critical cases:

- Hub OFF -> ON in same BackendOS process;
- Hub ON -> OFF;
- connector/tool cache behavior across transition;
- ChatGPT connector missing;
- connector wrong name;
- tunnel authenticated but MCP child fails;
- MCP child ready but ChatGPT connector not attached;
- tunnel drops mid-tool-call;
- backend shutdown during active MCP call;
- duplicate/replayed tool call;
- OpenAI client `/v1/chat/completions` stream remains intact while MCP ingress reconnects;
- explicit `codex_runtime` does not steal the normal Electron ChatGPT tab.

---

## 12. Cross-layer regression requirements

At least one regression fixture must exercise the complete capability path:

```text
Client /v1/chat/completions
  -> BackendOS route
  -> Electron ChatGPT enqueue metadata
  -> connector selected
  -> OpenAI tunnel MCP initialize/tools/list/tools/call
  -> BackendOS canonical executor/broker
  -> MCP result
  -> ChatGPT response
  -> Electron stream
  -> BackendOS OpenAI-compatible client response
```

For Hub mode, add a fixture covering:

```text
incremental ChatGPT turn
  -> MCP launch_as_worker
  -> worker result/correlation
  -> ChatGPT continuation
  -> terminal client-visible output
```

Unit tests of the tunnel manager alone are not sufficient to claim the architecture works end to end.

---

## 13. Failure and recovery rules

### Fail closed

If `MCP_INGRESS_PROVIDER=openai_tunnel` is selected and its required configuration is invalid:

- report the exact ingress error;
- do not silently start ngrok/Tailscale;
- do not silently switch ChatGPT to `codex_runtime`;
- do not disable connector mention and submit a capability-dependent prompt as plain text.

### Explicit fallback only

Fallback may be supported later only through explicit user configuration such as a provider priority list or a manual selector. It must not be hidden recovery behavior.

### Restart

Restart must preserve:

- selected ingress provider;
- connector display name;
- Hub behavior setting;
- tunnel ID/path configuration;
- canonical MCP semantics.

It must not persist secret key contents into BackendOS settings/state.

---

## 14. Security/trust-boundary requirements

The OpenAI tunnel introduces a cloud-to-local execution boundary. Before release:

1. Validate every MCP method and tool argument through existing BackendOS schema/executor policy.
2. Do not expand filesystem/terminal authority merely because the caller arrived through OpenAI tunnel.
3. Preserve Hub-mode restricted tool surface when Hub policy requires it.
4. Keep runtime keys out of logs, crash reports, IPC and status APIs.
5. Treat tunnel-client output as external/untrusted data when parsing status/errors.
6. Bound message size and tool argument size at the MCP transport boundary.
7. Define behavior for duplicate/replayed calls and tunnel reconnects.
8. Confirm no tunnel status endpoint exposes local absolute secret paths unnecessarily.

---

## 15. Compatibility and rollback

### Compatibility

The migration must preserve:

- existing `/v1/chat/completions` client contract;
- existing Extension host behavior;
- Electron Gemini/DeepSeek behavior;
- explicit `codex_runtime` lane;
- HTTP/SSE `/mcp` for external/legacy clients;
- canonical MCP schema/executor semantics;
- existing client-owned OpenAI tool loop.

### Rollback

Each phase should remain reversible independently.

Required rollback boundary:

```text
OpenAI tunnel ingress disabled
  -> BackendOS OpenAI API still works
  -> Electron provider host still works
  -> explicit codex_runtime still selectable
  -> legacy HTTP/SSE MCP remains available where configured
```

No migration should delete existing ngrok/Tailscale launcher support until the OpenAI-tunnel path has live evidence and the later ingress-provider abstraction is proven.

---

## 16. Files/modules expected to be affected during implementation

This is an anticipated impact map, not authorization to edit them now.

BackendOS candidates:

```text
mcp_core/mcp_schema.py
mcp_core/mcp_executor.py
mcp_sse_router.py
bridge_core/settings_manager.py
bridge_core/hosts/*
launcher.py / backend supervisor
start_backend.bat / start_all.bat (only if lifecycle ownership requires it)
new BackendOS MCP stdio transport module/entrypoint
new MCP ingress provider abstraction
tests for MCP transport/ingress/host routing
```

Electron candidates:

```text
external_electron/src/config.js
external_electron/src/main.js
external_electron/src/providers/chatgpt-surface.js (only connector/status changes if needed)
external_electron tests/contract tests
```

Vendored source:

```text
external_electron/third_party/codex-chatgpt-web/6.1.17/full
```

must remain **read-only/reference evidence** unless a separate task explicitly authorizes vendor modification. The preferred implementation reuses the tunnel contract/client, not vendor-owned MCP business logic.

---

## 17. Acceptance accounting required before calling the future implementation complete

The future implementation is complete only when all mandatory criteria below are `VERIFIED`.

1. `VERIFIED` — default `electron_dom` ChatGPT uses MCP without requiring `codex_runtime`.
2. `VERIFIED` — OpenAI Secure MCP Tunnel reaches a BackendOS-owned MCP command.
3. `VERIFIED` — stdio and HTTP/SSE MCP transports share canonical schema/executor semantics.
4. `VERIFIED` — one ChatGPT connector serves Hub OFF and Hub ON, subject to documented refresh/reconnect behavior.
5. `VERIFIED` — Hub toggle does not select or start vendored ChatGPT runtime.
6. `VERIFIED` — OpenAI tunnel failure remains visible and causes no implicit ingress/transport fallback.
7. `VERIFIED` — runtime key contents never enter settings, logs, IPC or source control.
8. `VERIFIED` — exact process cleanup/restart behavior is demonstrated.
9. `VERIFIED` — explicit `codex_runtime` compatibility lane still works.
10. `VERIFIED` — `/v1/chat/completions` client-owned tool loop and final response behavior remain compatible.
11. `VERIFIED` — live ChatGPT connector turn succeeds through the selected OpenAI tunnel.
12. `VERIFIED` — a live or equivalent cross-layer Hub delegation turn reaches downstream consumer-visible completion.

If any mandatory item is `NOT VERIFIED`, `BLOCKED`, or `NOT RUN`, the implementation must be reported as partial rather than complete.

---

## 18. Recommended implementation order

The safest order is:

```text
Phase 0  prove OpenAI tunnel contract
   ->
Phase 1  BackendOS stdio MCP transport
   ->
Phase 2  BackendOS OpenAI tunnel ingress owner
   ->
Phase 3  remove Hub -> codex_runtime coupling
   ->
Phase 4  migrate connector identity to generic BackendOS name
   ->
Phase 5  lifecycle/status/UX integration
   ->
Live E2E + soak
   ->
Phase 6  Tailscale Funnel adapter
   ->
Phase 7  ngrok adapter
```

Do not begin by editing Electron's connector name or deleting existing tunnel launchers. The first required proof is that the OpenAI tunnel can launch a BackendOS-owned MCP stdio command with the needed protocol semantics and lifecycle guarantees.

---

## 19. End-state architecture

```text
                                   +---------------------------+
                                   |   OpenAI-compatible       |
                                   |   Client Harness          |
                                   +-------------+-------------+
                                                 |
                                      /v1/chat/completions
                                                 |
                                                 v
+--------------------------------------------------------------------------------+
|                                  BackendOS                                     |
|                                                                                |
|  canonical task/tool/session semantics                                         |
|                                                                                |
|  +----------------------+   +----------------------+   +---------------------+  |
|  | OpenAI API adapter   |   | MCP canonical core   |   | HostDriver/router   |  |
|  +----------------------+   | schema + executor     |   +----------+----------+  |
|                             +----------+-----------+              |             |
|                                        |                          |             |
|                             +----------+-----------+              v             |
|                             |                      |      Electron ChatGPT       |
|                             v                      v      electron_dom            |
|                       MCP stdio              MCP HTTP/SSE          |             |
|                             |                      |               |             |
+-----------------------------+----------------------+---------------+-------------+
                              |                      |               |
                    +---------+---------+      +-----+------+        |
                    | OpenAI Secure MCP |      | Tailscale  |        |
                    | Tunnel (primary)  |      | / ngrok    |        |
                    +---------+---------+      +------------+        |
                              |                                     |
                              +------------------+------------------+
                                                 |
                                                 v
                                      ChatGPT @BackendOS connector
                                                 |
                                                 v
                                            ChatGPT Web
```

The key invariant is:

> **Tunnel/provider choice changes connectivity, not BackendOS semantics.**

OpenAI Secure MCP Tunnel is the first ingress implementation because it is native to the ChatGPT/OpenAI connector environment. Tailscale Funnel and ngrok are later transport adapters, not alternate architectures.
