# Electron ChatGPT Provider — Independent Runtime Boundary

**Status:** CURRENT / AUTHORITATIVE as of 2026-11-01
**Scope:** Electron ChatGPT provider transport, BackendOS routing/queue metadata, connector mention policy, tool-call canonicalization boundary, and Extension isolation.

> **Historical-doc precedence:** older plans, audit reports and live traces that describe `browser-only` / `full` as the current ChatGPT transport record the architecture that existed at the time they were written. They remain useful evidence, but they do not override this document's `electron_dom` default + optional `codex_runtime` boundary.

## 1. Decision

Electron ChatGPT is now a first-class provider beside Gemini and DeepSeek for the ordinary provider route.

The default ChatGPT transport is `electron_dom`, owned by `external_electron` itself. It can load `https://chatgpt.com`, select/inject/send through the Electron-owned ChatGPT DOM surface, observe the assistant DOM, emit cumulative text snapshots, and terminate the BackendOS task without routing the ordinary request through `codex-chatgpt-web`.

The vendored `codex-chatgpt-web/6.1.17` tree remains available only as an optional compatibility/advanced lane:

- explicit `BACKENDOS_ELECTRON_CHATGPT_TRANSPORT=codex_runtime`; or
- ChatGPT Hub mode where existing Hub/Responses behavior still requires that runtime.

This distinction is architectural, not cosmetic. Ordinary ChatGPT provider request/response must remain operable when `config.codexRuntime == null`.

## 2. Provider route

BackendOS accepts `preferred_provider=chatgpt` in the Electron HostDriver lane. `ElectronHostDriver.SUPPORTED_PROVIDERS` is `gemini`, `deepseek`, and `chatgpt`; provider mismatch or missing idle Electron registration fails closed instead of falling back to Extension.

The normal path is:

```text
OpenAI-compatible client
  → BackendOS /v1/chat/completions
  → PromptBuilder / HostDriver route
  → preferred_provider=chatgpt
  → Electron worker registration_kind=electron, provider=chatgpt
  → shared SwarmEngine queue/persistence/idempotency
  → Electron ProviderWorker
  → ChatGPTProviderSurface (electron_dom)
  → chatgpt.com DOM
  → REQUEST_START / cumulative FINAL_TEXT / RESPONSE_END
  → ProviderWorker stream append
  → BackendOS StreamOrchestrator
  → OpenAI-compatible response
```

Shared BackendOS queue and persistence remain authoritative. No ChatGPT-specific queue, retry database, or second data plane was introduced.

## 3. Electron-owned basic ChatGPT surface

`external_electron/src/providers/chatgpt-surface.js` owns the ordinary ChatGPT browser mechanics needed by BackendOS:

- page load/probe;
- model enumeration/selection through existing BackendOS-owned ChatGPT DOM helpers;
- task preparation and assistant-turn baseline;
- prompt construction;
- composer injection and send activation;
- assistant DOM observation;
- cumulative response snapshots;
- terminal-settle detection;
- cancel/reset;
- task/session correlation and diagnostics.

The surface emits the same ProviderWorker lifecycle shape used by the other managed Electron providers: a task start, cumulative response text, then one terminal event. It does not require a local `/v1/responses` service for this basic lane.

Electron may use CDP/debugger facilities for viewport/focus/background-emulation mechanics. That does not make the vendored runtime part of the request path.

## 4. `@<BackendOS app name>` provenance

The configured connector display name is now preserved across the authoritative BackendOS task boundary:

```text
bridge_settings.backendos_connector_display_name
  → KernelDispatcher enqueue payload
  → SwarmExternalEnqueueRequest
  → SwarmEngine.enqueue_external_task
  → pending_injections persisted task
  → swarm/endpoints.py pending-task projection
  → Electron ProviderWorker task
  → ChatGPTProviderSurface.connectorName()
  → buildConnectorPromptInjectionScript(prompt, connector_name)
  → open ChatGPT mention menu with @<connector_name>
  → select exactly one matching connector row
  → re-resolve composer and verify exactly one matching connector pill
  → append the original prompt after the verified pill
  → Send
```

`mention_connector=false` bypasses connector selection and uses the ordinary prompt/send path. When connector selection is enabled, the prompt body is never treated as proof that a connector was selected: even a prompt beginning with `@OtherApp` still requires Electron to select and verify the task-scoped BackendOS connector first. Task-scoped `connector_name` takes precedence over the Electron config fallback; the final fallback remains `Codex Native2`.

The connector operation is fail-closed. Missing/duplicate exact menu rows, missing/duplicate/lost connector pills, prompt readback failure, or missing/disabled Send all abort before submission and clear the owned composer state. Electron does not fall back to sending a literal `@<connector_name>` string as ordinary prose.

This metadata is presentation/provider-host metadata only. It does not change queue ownership or MCP semantics.

For the 2026-11-17 source-level comparison of this DOM connector flow with the optional `codex-chatgpt-web/6.1.17` browser worker (mention hydration, stale catalog refresh, selection verification and fail-closed cleanup), see [`CHATGPT_DOM_CONNECTOR_REFERENCE_COMPARISON_2026-11-17.md`](CHATGPT_DOM_CONNECTOR_REFERENCE_COMPARISON_2026-11-17.md). The comparison does not establish relative live reliability or authorize a transport change.

## 5. Why ChatGPT Web uses the MCP connector boundary

Gemini and DeepSeek managed browser lanes can receive a BackendOS-owned prompt contract directly enough for the current native-grammar/tool-call path: BackendOS can construct the provider turn, include the required instruction/tool grammar, then parse the resulting provider text back into canonical tool-call semantics.

Ordinary ChatGPT Web is different. The browser UI does **not** give BackendOS a stable first-party-API-equivalent `system`/`developer` instruction channel that BackendOS can authoritatively control for every turn. Prefixing hidden policy as ordinary visible composer text would only imitate a system prompt; it would be user-visible prompt content, could be reinterpreted by the model, and would couple BackendOS correctness to prompt wording and ChatGPT UI behavior.

Therefore the ChatGPT provider boundary is intentionally split:

- the Electron ChatGPT surface owns ordinary browser mechanics (`load/probe/model/inject/send/stream/cancel/reset`);
- `@<BackendOS app name>` selects the configured ChatGPT app/connector capability when MCP behavior is required;
- the MCP connector is the **provider-facing capability/control-plane surface** exposed to ChatGPT;
- BackendOS remains the owner of canonical tool identity, schemas, correlation, lifecycle and client-visible semantics;
- `POST /v1/chat/completions` remains the **client-facing surface** for Cline/Roo/Cursor/Aider-style clients.

The resulting architecture has two protocol faces but one semantic core:

```text
OpenAI-compatible client
  → BackendOS /v1/chat/completions
  → canonical BackendOS task/tool semantics
  → Electron ChatGPT surface
  → @<BackendOS app name> / ChatGPT MCP connector when capability use is needed
  → canonical MCP tool request/result
  → BackendOS canonical tool/result correlation
  → OpenAI tool_calls / role=tool / final response
```

`bridge_core/mcp_openai_adapter.py` exists because these two protocol faces must not leak into each other. A client harness does not need to become an MCP host merely because ChatGPT uses an MCP connector on the provider side, and ChatGPT-specific MCP behavior must not redefine the OpenAI-compatible API contract presented to clients.

This also makes future providers/apps/plugins easier to add: a new capability plugs into a BackendOS-owned canonical contract and receives the protocol adapter it needs, rather than forcing every client and provider through one ChatGPT-specific gateway.

## 6. MCP/OpenAI adapter and difficult provider outputs

`bridge_core/mcp_openai_adapter.py` is deliberately **not** a provider-output parser. Its responsibility is protocol/wire translation:

- MCP tool schema ↔ OpenAI function schema;
- OpenAI tool call ↔ MCP call representation;
- MCP result → OpenAI `role=tool` message;
- OpenAI streaming `delta.tool_calls` formatting;
- client-owned tool-loop correlation helpers.

Providers that cannot reliably emit strict OpenAI tool-call JSON — including current/future browser providers with prose/native grammar output — must normalize through the BackendOS tool-call boundary instead:

```text
provider output
  → provider event/text normalization
  → bridge_core/tool_calls/codec.py + native grammar/parser/recovery layer
  → canonical tool-call semantics
  → StreamOrchestrator lifecycle/schema gate
  → mcp_openai_adapter / OpenAI response formatting
```

Do not add DeepSeek/Gemini/ChatGPT-specific prose parsing to `mcp_openai_adapter.py`. New providers/models should extend the codec/parser/capability layer while leaving the wire adapter provider-neutral.

## 7. Optional vendored ChatGPT lane

The vendored `codex-chatgpt-web/6.1.17` source remains pinned and unmodified. It is still used when an explicitly selected advanced/Hub lane requires its Responses/browser-worker behavior.

It is no longer the owner of the **default ordinary ChatGPT provider request path**. Therefore future maintenance must not reintroduce a mandatory external or vendored-runtime dependency merely to inject/send/stream a normal ChatGPT provider task.

More importantly, the vendored runtime must not become BackendOS's canonical MCP gateway. Making it mandatory would collapse several responsibilities into one ChatGPT-specific hard boundary: browser automation, MCP daemon/tunnel/actions, gateway mapping, Responses translation and provider lifecycle. That would force every new provider, capability or plugin to modify or conform to a vendor-specific path and would split schema/tool ownership between BackendOS and the vendored runtime.

The intended dependency direction is the reverse:

```text
provider / app / plugin
  → BackendOS-owned capability contract
  → provider adapter or MCP adapter as required
  → canonical BackendOS semantics
  → OpenAI-compatible client surface
```

`codex_runtime` may remain a replaceable executor for explicit compatibility/advanced behavior, but it must not own the canonical gateway, schema registry, capability registry or future plugin registry. Removing or replacing that executor must not require changing the public OpenAI contract or the canonical MCP/tool model.

## 8. Chrome Extension boundary

The Chrome Extension baseline is intentionally unchanged:

- ChatGPT remains present in provider UI/registry compatibility surfaces;
- Dashboard preferred-provider/provisioning UI keeps the ChatGPT option disabled/Coming Soon;
- this Electron implementation does not authorize enabling ChatGPT in the Extension.

Electron and Extension may share BackendOS contracts, but they do not share runtime ownership. Enabling Electron ChatGPT must not silently enable or mutate Extension ChatGPT behavior.

## 9. Verification snapshot — 2026-11-01

### VERIFIED

- Electron syntax check: `npm run check` — PASS.
- Electron contract suite: `npm run test:contract` — 64 tests PASS.
- Electron behavior contracts: `node --test tests/behavior-contracts.test.js` — 7/7 PASS.
- Electron three-provider fixture: `npm run test:provider-fixture` — PASS; three managed provider views were present and `upstream_artifacts == null` for `electron_dom`. The fixture separately proved: exact `Fixture Connector` pill + prompt body succeeds; a missing connector emits `continuation_failed` without any `snapshot`/`done` or browser send; `mention_connector=false` still completes an ordinary ChatGPT turn without a connector pill.
- BackendOS focused routing/adapter/codec suite: `40 passed` across `tests/test_electron_provider_host_routing.py`, `tests/test_mcp_openai_adapter.py`, and `tests/test_tool_call_codec.py`.
- BackendOS connector-name queue preservation is asserted for both normal enqueue projection and direct local enqueue.
- Chrome Extension provider-availability regression: 8/8 PASS; ChatGPT option remains disabled.
- `git diff --check` passes for the changed BackendOS and Electron work checked in this session.

### NOT RUN / NOT VERIFIED

- No authenticated live ChatGPT account turn was executed against `https://chatgpt.com` in this session.
- No claim is made that every current ChatGPT account/UI variation is covered by the local fixture.
- No commit or push is part of this change set.

## 10. Maintenance invariants

1. `preferred_provider=chatgpt` in Electron mode must resolve only a matching Electron ChatGPT worker.
2. Ordinary `electron_dom` ChatGPT must remain usable with `config.codexRuntime == null`.
3. Vendored runtime stays optional for ordinary provider request/response.
4. Shared SwarmEngine/KernelDispatcher remain queue/persistence/idempotency owners.
5. `backendos_connector_display_name` must survive enqueue → queue → pending projection before Electron consumes it.
6. Provider-specific output parsing belongs in the codec/native-grammar layer, not `mcp_openai_adapter.py`.
7. Extension ChatGPT remains gated until separately implemented and authorized.
8. No silent cross-host fallback when Electron provider routing fails.
9. ChatGPT capability/tool control uses the configured MCP connector boundary; do not emulate a privileged system/developer channel by hiding BackendOS policy in ordinary visible composer text.
10. MCP is a provider/capability-facing protocol surface; OpenAI Chat Completions is the client-facing protocol surface. Both must map to the same BackendOS canonical semantics.
11. Vendored `codex-chatgpt-web` may be an optional executor, but it must never become the authoritative MCP gateway/schema registry/plugin registry.
12. New provider/app/plugin integrations should bind to BackendOS-owned capability contracts first, then select a protocol/provider adapter, so adding a plugin does not require editing a ChatGPT-specific vendor runtime.
