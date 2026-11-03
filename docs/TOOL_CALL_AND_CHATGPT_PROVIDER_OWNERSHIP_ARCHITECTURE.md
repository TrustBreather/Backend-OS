# Tool-Call Canonicalization & ChatGPT Provider Control Ownership

**Status:** CURRENT / AUTHORITATIVE architecture trace as of 2026-11-01
**Scope:** BackendOS tool-call parsing/canonicalization, Electron provider stream transport, and ChatGPT provider-control ownership.
**Host-routing precedence:** [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md) remains authoritative for Extension-vs-Electron route/lifecycle ownership. This document defines the deeper provider-output and ChatGPT-control boundary inside the Electron lane.

> **CURRENT CHATGPT PROVIDER PRECEDENCE (2026-11-01):** ordinary Electron
> ChatGPT now defaults to the BackendOS/Electron-owned `electron_dom` surface
> and does not require `codex-chatgpt-web`. The vendored runtime remains an
> optional `codex_runtime`/Hub lane. See
> [`ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md`](ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md).
> Any older section below that describes the vendor as the mandatory/current
> ordinary ChatGPT request path is superseded by this note.

## 1. Executive decision

There are two separate problems that must not be collapsed into one module:

1. **Tool-call canonicalization** — turn provider output into BackendOS canonical tool calls and then expose them as OpenAI/MCP wire formats.
2. **Physical provider control** — select model, locate the composer, inject/send, observe the response, stream it, cancel, and detect provider errors.

Current source evidence shows:

- `bridge_core/mcp_openai_adapter.py` is **not** the live DeepSeek/Gemini model-output parser. It is a transport-neutral MCP ↔ OpenAI schema/tool-loop adapter.
- DeepSeek/Gemini Electron code normalizes provider stream text/events, while BackendOS `StreamOrchestrator` owns most native/text → canonical OpenAI tool-call parsing.
- Ordinary ChatGPT browser control now lives in Electron-owned `src/providers/chatgpt-surface.js` plus BackendOS-owned DOM helpers; this path does not require the vendored runtime.
- The vendored `codex-chatgpt-web` runtime remains available behind explicit `codex_runtime`/Hub compatibility mode and still owns the advanced Responses/browser-worker mechanics for that lane.
- `mcp_openai_adapter.py` remains transport-neutral; providers that emit text/native grammar are canonicalized by `bridge_core/tool_calls/codec.py` plus the native grammar/parser/recovery layer before OpenAI/MCP wire formatting.
- Connector mention metadata is a shared queue field (`mention_connector`, `connector_name`) and is consumed by the Electron ChatGPT surface without moving provider policy into SwarmEngine.

The target architecture is therefore:

```text
BACKENDOS CORE
  ├─ ProviderControlContract / capability semantics
  ├─ CanonicalProviderEvent / CanonicalToolCall
  ├─ ToolCallCodec (text/native grammar → canonical calls)
  ├─ OpenAI/MCP wire adapters
  └─ HostDriver routing/lifecycle
             |
             v
ElectronHostDriver / authenticated control API
             |
             v
ChatGPTProviderAdapter / GeminiProviderAdapter / DeepSeekProviderAdapter
             |
             +─ ChatGPT → Electron-owned electron_dom surface
             |             └─ optional codex_runtime vendor executor
             +─ Gemini  → Electron provider surface
             +─ DeepSeek→ Electron provider surface
```

BackendOS must own the **stable contract and canonical representation**. Electron owns the provider adapter and the default ChatGPT browser surface. The vendor may continue to provide advanced Responses/browser-worker mechanics only as a replaceable optional executor.

For ChatGPT capability/tool control, the architecture intentionally prefers the configured ChatGPT MCP app/connector boundary over pretending that ordinary visible composer text is a privileged system/developer channel. The public client contract remains OpenAI-compatible; MCP is the provider-facing capability protocol; both translate through BackendOS canonical semantics.

Do **not** move raw ChatGPT selectors, Playwright state machines or DOM scraping into Python BackendOS core merely to say the logic is "in BackendOS". That would invert the HostDriver boundary and couple the shared Console/Extension data plane to one browser vendor.

---

## 2. Current tool-call path: DeepSeek / Gemini

### 2.1 Electron responsibility

The Electron provider lane receives provider-native browser/network events and normalizes them into cumulative text plus lifecycle markers.

Relevant files:

- `external_electron/src/providers/deepseek.js`
- `external_electron/src/providers/gemini.js`
- `external_electron/src/provider-surface.js`
- `external_electron/src/provider-worker.js`
- `external_electron/src/backend-client.js`

Observed responsibility:

```text
provider page/network
  → provider-specific normalizer
  → ProviderWorker
  → cumulative FINAL_TEXT / response parts
  → POST /v1/swarm/streams/append
  → BackendOS NDJSON stream
```

`provider-worker.js` does not convert arbitrary DeepSeek/Gemini prose into OpenAI/MCP tool calls. It appends provider text as `snapshot`/`done` and carries retry/fallback metadata.

This boundary is correct. Electron should describe what the provider emitted; it should not become the authoritative business parser for BackendOS tool semantics.

### 2.2 BackendOS responsibility

The live text/native-grammar parsing currently lives primarily in:

- `bridge_core/tool_calls/codec.py`
- `bridge_core/pipeline/stream_orchestrator.py`
- `bridge_core/native_protocol.py`
- `bridge_core/native_grammar_profiles.py`
- `bridge_core/tool_schema.py`
- `bridge_core/tool_call_resolution.py`
- `bridge_core/pipeline/deepseek_foreign_tool_recovery.py`
- `bridge_core/qa_tools.py`

The first low-risk module extraction is now implemented: pure representation
helpers live in `bridge_core/tool_calls/codec.py`, while
`StreamOrchestrator` keeps compatibility aliases for its historical private
helper names. The extracted module currently owns:

- bounded tool-name normalization;
- declared native schema field discovery used by malformed-block recovery;
- optional OpenAI-shaped JSON tool-envelope extraction;
- native/structured tool-block payload decoding.

`StreamOrchestrator` still owns several lifecycle and policy concerns at once:

- cumulative provider stream consumption;
- native tool-block detection;
- grammar/profile parsing;
- tool name/schema filtering;
- tool argument coercion/validation;
- DeepSeek foreign/DSML recovery;
- optional OpenAI-shaped JSON fallback;
- OpenAI streaming `delta.tool_calls` emission;
- non-stream `message.tool_calls` emission;
- terminal `finish_reason="tool_calls"` selection.

Therefore the canonical parser is BackendOS-owned and is now partially
modularized. `StreamOrchestrator` remains oversized because stream lifecycle,
recovery policy, broker interaction and final OpenAI emission are still
interleaved; those responsibilities require separate behavior-preserving
refactors rather than another mechanical file move.

### 2.3 Why `mcp_openai_adapter.py` is not the correct parser owner

The module explicitly declares itself transport-neutral and currently owns:

- MCP tool schema → OpenAI function schema;
- OpenAI function schema → MCP tool schema;
- OpenAI tool call → MCP execution request;
- MCP result → OpenAI `role=tool` continuation;
- OpenAI streaming `delta.tool_calls` formatting;
- parsing/formatting around client-owned tool-loop continuation.

It does **not** own:

- provider browser output;
- provider stream state;
- native grammar state machine;
- DeepSeek DSML/native recovery;
- Gemini provider text parsing;
- worker/task persistence;
- provider routing or lifecycle.

Putting DeepSeek/Gemini text parsing into `mcp_openai_adapter.py` would mix three layers:

```text
provider representation
      ↓
canonical BackendOS tool-call semantics
      ↓
MCP/OpenAI wire representation
```

The middle layer needs its own stable boundary.

### 2.4 Current extraction and target package

The first extraction now exists:

```text
bridge_core/tool_calls/
  __init__.py            # stable package exports
  codec.py               # pure provider-output parsing helpers
  resolution.py          # tool-result name/call-id resolution
```

The historical `bridge_core/tool_call_resolution.py` path remains as a thin
compatibility re-export so older integrations do not break. New internal code
imports the package path directly.

Future extraction should extend this package only when a real shared contract
exists, for example:

```text
  models.py              # CanonicalToolCall / CanonicalToolResult
  native_codec.py        # larger native grammar state, if reusable
  openai_json_codec.py   # split only if codec.py grows materially
  deepseek_recovery.py   # move only after provider recovery contract stabilizes
```

The exact filenames are less important than the invariant:

> Provider-specific text recovery may plug into the canonical codec, but OpenAI/MCP wire adapters must consume canonical calls rather than own model-output parsing.

`mcp_openai_adapter.py` can then remain a thin protocol adapter over `CanonicalToolCall`.

---

## 3. Current BackendOS stream contract and its limitation

`api/models.py::SwarmStreamAppendRequest` currently accepts only:

```text
kind = snapshot | delta | retrying | continuation_failed | done
text = required string
```

with optional retry/fallback/continuation metadata.

`swarm/endpoints.py::swarm_stream_append()` persists this request as NDJSON through `append_stream_log()`.

`jobs/manager.py::append_stream_log()` is explicitly **text-state aware**:

- tracks `_stream_last_text`;
- derives deltas from cumulative snapshots;
- rejects stale/equal snapshots;
- preserves retry markers without replacing the text baseline;
- fences late events after terminal kinds;
- clears the text baseline on terminal events.

This means the current stream contract is not merely a generic event bus. It is a cumulative-text state machine.

### Consequence for structured ChatGPT tool calls

Adding a `tool_calls` JSON field to the existing request without changing persistence logic is insufficient. A non-terminal event with empty `text` currently yields no text delta and can be rejected by `append_stream_log()`.

Therefore a safe structured-tool migration must make the distinction explicit.

Recommended additive contract:

```text
kind = snapshot | delta | tool_call | retrying | continuation_failed | done

tool_call event:
  - call_id
  - name
  - arguments / input
  - wire_type: function | custom
  - provider
  - source_event_id / output_index when available
  - ts
```

or an equivalent versioned `provider_event` envelope.

Required persistence invariant:

- structured non-text events are durably appended even when `text == ""`;
- they do **not** mutate `_stream_last_text`;
- text snapshot/delta logic remains byte-for-byte behaviorally compatible for Extension, Gemini and DeepSeek;
- terminal fencing still applies to structured events;
- duplicate `call_id` handling is deterministic and idempotent at the canonical tool-call layer, not inferred from text inclusion.

This is the main schema change required to stop the ChatGPT structured → text → structured round-trip.

---

## 4. Current ChatGPT execution path

### 4.1 End-to-end path

Default ordinary Electron ChatGPT path is:

```text
BackendOS task
  → Electron ProviderWorker
  → ChatGPTProviderSurface (electron_dom)
       ├─ probe/select model
       ├─ locate composer
       ├─ trigger ChatGPT's @mention UI when connector use is enabled
       ├─ select exactly one task-scoped connector row
       ├─ re-resolve composer + verify exactly one connector pill
       ├─ append the untouched prompt body after the verified pill
       ├─ fail closed + cleanup if connector/prompt verification fails
       ├─ activate Send only after those postconditions hold
       ├─ bind/observe the new assistant turn
       ├─ emit cumulative FINAL_TEXT
       └─ detect one terminal RESPONSE_END
  → ProviderWorker appends BackendOS stream
  → BackendOS StreamOrchestrator
  → OpenAI-compatible client SSE/JSON
```

The optional advanced/Hub compatibility path is separately selected as
`codex_runtime` and continues to use the vendored Responses/browser-worker
runtime. It is not a prerequisite for the ordinary provider path.

The default path does not infer connector selection from visible prompt text. A prompt beginning with another `@...` mention does not suppress BackendOS connector selection, and a missing connector never degrades into a literal `@connector prompt` send. `mention_connector=false` is the explicit ordinary-chat bypass.

### 4.2 Physical ChatGPT control ownership

For the default ordinary path the active implementation is
`external_electron/src/providers/chatgpt-surface.js` plus
`external_electron/src/providers/chatgpt-dom.js`.

The optional vendored implementation is:

`external_electron/third_party/codex-chatgpt-web/6.1.17/full/src/adapters/chatgpt-web/browser-worker.ts`

The table below describes the **optional `codex_runtime` advanced lane**, not the ordinary `electron_dom` path. Verified vendor responsibilities in that optional lane include:

| Behavior | Current implementation | Current owner |
|---|---|---|
| Model/effort resolution + selection | `selectModelAndEffort()` | vendored `ChatGptBrowserWorker` |
| Model/effort post-selection verification | `assertSelectedEffort()` | vendor |
| Composer discovery/uniqueness | `activeComposer()` | vendor |
| Prompt insertion/attachment | `insertPlainTextIntoComposer()` and attachment flow | vendor |
| Send control discovery | `CHATGPT_SEND_BUTTON_SELECTOR` | vendor |
| Send activation | `sendAttachedPrompt()` | vendor |
| Proof that submission was accepted | `waitForSubmissionAccepted()` / recovery wrapper | vendor |
| Assistant turn binding/rebinding | browser worker turn logic | vendor |
| Response DOM observation | `responseDomSnapshot()` | vendor |
| Completion/error/provider-state tracking | browser worker + turn execution/progress helpers | vendor |
| Responses API event bridge | vendored `src/bridge.ts` | vendor |

The vendor is still a substantial dependency when the optional advanced lane is
selected, but it is no longer a mandatory dependency of ordinary ChatGPT
provider request/response.

### 4.3 What Electron owns around the vendor

Electron is not a passive wrapper. Its BackendOS-owned compatibility layer includes:

- `src/codex-runtime.js` — supervises/configures the vendored runtime;
- `src/codex-browser-host.js` — subclasses/wraps vendor BrowserHost, applies DOM compatibility aliases, focus-stealing protection and debug/control helpers;
- `src/codex-chatgpt-surface.js` — translates BackendOS task semantics to Responses requests and normalizes Responses SSE into Electron provider events;
- `src/provider-worker.js` — correlates the ChatGPT provider stream with BackendOS task/mission IDs and persists snapshots/terminal events;
- `src/main.js` / host lifecycle — Electron UI and lifecycle controls.

This is the correct location for an explicit `ChatGPTProviderAdapter` facade. The facade should be BackendOS/Electron-owned even when its internal browser executor is vendored.

### 4.4 Why the MCP connector must not become a vendored hard gateway

ChatGPT Web is not treated like Gemini/DeepSeek for instruction authority. Gemini/DeepSeek browser lanes can consume the current BackendOS prompt/native-grammar contract directly; ordinary ChatGPT Web does not expose a stable BackendOS-owned system/developer channel equivalent to a first-party API request. BackendOS therefore uses `@<BackendOS app name>` plus the configured MCP connector for explicit ChatGPT capability access instead of hiding control policy inside ordinary composer prose.

That design must remain independent of `codex-chatgpt-web`. A mandatory vendored MCP gateway would couple:

- ChatGPT browser automation;
- MCP daemon/tunnel/actions;
- Responses conversion;
- gateway/schema mapping;
- capability registration;
- provider lifecycle.

into one ChatGPT-specific implementation boundary. Adding a new provider, app or plugin would then require changing that vendor path, and replacing/upgrading the vendor could change BackendOS tool semantics.

The intended dependency direction is:

```text
provider / app / plugin
  → BackendOS capability + canonical tool contracts
  → provider adapter or MCP adapter
  → canonical task/tool/result semantics
  → OpenAI-compatible client contract
```

`mcp_openai_adapter.py` translates protocol shapes at the edge; it is not the plugin registry, provider router, browser controller or canonical schema owner. `codex_runtime` may consume those BackendOS contracts, but it must not define them.

---

## 5. ChatGPT tool-call round-trip debt

`src/codex-chatgpt-surface.js` already receives structured Responses items:

```text
response.output_item.done
  item.type = function_call | custom_tool_call
```

However, it currently converts each structured item into a native text block:

```text
:::tool <name>
<arguments>
:::
```

The block is appended to cumulative `latestText`, emitted as `FINAL_TEXT`, persisted as a text snapshot, and later parsed back into OpenAI `tool_calls` by BackendOS.

Current path:

```text
ChatGPT structured function_call
  → Electron toolBlockFor()
  → native grammar text
  → BackendOS snapshot NDJSON
  → StreamOrchestrator native parser
  → OpenAI delta.tool_calls
```

This has several avoidable risks:

- argument bytes can be reformatted or reparsed unnecessarily;
- `function_call` vs `custom_tool_call` identity is reduced to a text block;
- call IDs must be recovered/reassigned instead of preserved end-to-end;
- mixed text/tool ordering requires reconciliation logic;
- dedup currently uses a local set/text containment rather than one canonical call ledger;
- vendor already supplied structured information, so the text parser is solving a problem that no longer exists for this provider.

### Target ChatGPT path

```text
ChatGPT Responses function_call/custom_tool_call
  → ChatGPTProviderAdapter
  → CanonicalToolCall event
  → BackendOS structured stream/persistence
  → canonical tool-call ledger
  → OpenAI/MCP adapter
```

Native text grammar remains necessary for Gemini/DeepSeek or any provider that only exposes text.

This allows the same downstream client contract while preserving stronger provenance for ChatGPT.

---

## 6. ChatGPT model-check/model-list debt

There are currently two different model-related implementations.

### Production turn selection

The vendored `ChatGptBrowserWorker` performs the actual model/effort selection and verifies the selected control before submission.

### Electron dashboard/lifecycle enumeration

`external_electron/src/main.js::getProviderModels()` separately executes JavaScript in the ChatGPT page and scrapes:

- `button[data-testid="model-switcher-dropdown-button"]`;
- fallback buttons whose aria-label contains `select chatgpt model`;
- `[role="menuitemradio"]` / `[role="menuitem"]` entries.

This is a second provider-DOM implementation with independent selectors and semantics.

### Target ownership

BackendOS should own the stable model contract:

```text
list_models(provider, worker/session)
  → [{ id, label, selected, capabilities? }]
```

Electron should expose one ChatGPT adapter implementation of that contract.

The adapter may delegate to a vendor catalog/runtime capability when available, or use one owned DOM fallback, but there should be only one normalized source for both lifecycle API and dashboard consumers.

Do not keep a dashboard-only model scraper that can disagree with the model logic used for an actual turn.

---

## 7. Ownership matrix: current vs target

| Concern | Current owner | Target authoritative owner | Implementation location |
|---|---|---|---|
| Public OpenAI `/v1/chat/completions` semantics | BackendOS | BackendOS | BackendOS API/pipeline |
| MCP ↔ OpenAI schema translation | BackendOS `mcp_openai_adapter.py` | BackendOS | protocol adapter |
| Canonical tool-call identity/schema | split across parser/broker/wire code | BackendOS | canonical tool-call model |
| DeepSeek/Gemini text → tool calls | BackendOS `StreamOrchestrator` | BackendOS codec | extracted parser/codec service |
| ChatGPT structured tool calls | vendor structured → Electron text → Backend parser | BackendOS canonical event contract | Electron adapter emits structured event; BackendOS persists/relays |
| Stream task correlation | BackendOS + Electron worker metadata | BackendOS | SwarmEngine/stream contract |
| Provider route selection | HostDriver | HostDriver | BackendOS |
| Provider capability semantics | distributed | BackendOS contract | provider capability model |
| ChatGPT browser process/surface | Electron `electron_dom` by default; optional vendor lane | Electron adapter | external Electron host |
| ChatGPT composer/model/send DOM mechanics | Electron-owned basic surface; vendor only in optional advanced lane | Electron ChatGPT adapter | non-vendor Electron source, optional third-party executor |
| ChatGPT DOM compatibility shims | Electron | Electron ChatGPT adapter | non-vendor Electron source |
| ChatGPT model-list contract | Electron custom scraper | BackendOS contract + one Electron implementation | HostDriver control API / adapter |
| Cancellation/reset error semantics | shared but provider-specific in places | BackendOS contract, Electron translation | HostDriver + provider adapter |

---

## 8. What “bring ChatGPT control back to BackendOS” means

The phrase should be implemented at the **contract ownership** level.

### Bring into BackendOS ownership

BackendOS should define and test:

- task/submission identity;
- continuation/session identity;
- provider capability descriptors;
- normalized model descriptor shape;
- canonical text/reasoning/tool-call event schema;
- tool-call ID and tool-result correlation semantics;
- cancellation/reset outcomes;
- normalized error codes and retryability;
- terminal success/failure semantics;
- persistence rules and idempotency;
- OpenAI/MCP public wire conversion.

### Keep out of BackendOS core

Do not copy into shared Python core:

- ChatGPT CSS/test-id selectors;
- Playwright `Locator` logic;
- SPA remount/rebind heuristics;
- send-button activation details;
- ChatGPT DOM serialization;
- ChatGPT account UI quirks;
- vendor-specific browser helper processes.

These are implementation details of `ChatGPTProviderAdapter`, its Electron-owned default surface and, when selected, its optional vendored executor.

This separation lets BackendOS change or replace the third-party runtime without changing the public/behavioral contract, while preserving the Extension lane when Electron is disabled.

---

## 9. Target interfaces

The exact language/API can evolve, but the contracts should have this shape.

### 9.1 Provider control contract

```text
submit(task, session) -> provider_submission_id
cancel(task/session) -> normalized outcome
reset(session) -> normalized outcome
probe() -> ProviderHealth
list_models(session/provider) -> ModelDescriptor[]
```

`BaseProviderHostDriver` remains the host-routing/lifecycle boundary. Provider control can sit behind the Electron host API rather than importing Electron/vendor code into BackendOS.

### 9.2 Canonical provider events

```text
ProviderTextSnapshot
  task_id
  provider_stream_id
  text
  cumulative=true
  provider
  ts

ProviderToolCall
  task_id
  provider_stream_id
  call_id
  name
  arguments
  wire_type=function|custom
  provider
  source_event_id?
  output_index?
  ts

ProviderRetry
ProviderFailure
ProviderDone
```

### 9.3 Canonical tool-call model

Minimum fields:

```text
call_id: str
name: str
arguments: JSON-compatible value or canonical JSON string
source_provider: str
source_type: native_text | openai_json | responses_function | responses_custom | recovered
source_event_id: optional str
index: optional int
```

Wire-specific details should be retained as provenance when needed but must not dictate core routing logic.

---

## 10. Safe migration sequence

The migration should be additive and preserve Console/Extension behavior first.

### Phase 0 — Lock current behavior with tests

Add/retain contract tests proving:

- Electron OFF does not import/use Electron provider code;
- Extension text stream remains unchanged;
- DeepSeek/Gemini native grammar tool parsing remains unchanged;
- ChatGPT current structured tool call reaches the client today, even though it takes the text round-trip;
- existing `done`/continuation failure ordering and late-snapshot fencing remain intact.

### Phase 1 — Extract canonical tool-call model/codec inside BackendOS

**PARTIALLY IMPLEMENTED (2026-11-01).** Pure parsing helpers have been moved out
of `StreamOrchestrator` into `bridge_core/tool_calls/codec.py` without changing
wire behavior. Historical private helper names remain imported aliases in
`StreamOrchestrator` so existing tests/consumers do not break.

Tool-result resolution was also moved under
`bridge_core/tool_calls/resolution.py`; the old root-level module is now a
compatibility facade. `build_armored.py` compiles both new tool-call modules so
the production build boundary matches the source architecture.

Current flow:

```text
provider text → tool_calls.codec → StreamOrchestrator lifecycle/schema gate
              → existing OpenAI output
```

The explicit `CanonicalToolCall` model is still future work; introducing it is
coupled to the structured provider-event migration in Phase 2. No Electron
schema change was made in this phase.

### Phase 2 — Add structured provider stream event support

Extend `SwarmStreamAppendRequest` and `append_stream_log()` so a structured tool event:

- persists without non-empty text;
- does not update text delta baseline;
- obeys terminal fencing;
- preserves task/mission/provider stream correlation;
- has deterministic duplicate handling.

Keep all existing event kinds compatible.

### Phase 3 — ChatGPT structured passthrough

Change `CodexChatGPTSurface` so `response.output_item.done` tool items are emitted as structured provider events rather than converted to `:::tool` text.

For mixed text/tool responses:

- preserve event order;
- preserve `call_id`/item identity;
- persist text snapshots independently;
- terminate only after the authoritative Responses terminal event.

Keep a temporary compatibility flag if rollback is needed, but do not keep both paths active simultaneously for the same call.

### Phase 4 — Unify ChatGPT model discovery

Replace the parallel `main.js::getProviderModels()` ChatGPT scraper with the single ChatGPT adapter model implementation.

Dashboard and BackendOS lifecycle API must consume the same normalized result.

### Phase 5 — Normalize provider-control errors/capabilities

Map vendor errors into BackendOS-owned error codes at the adapter boundary, for example:

```text
provider_model_control_unavailable
provider_session_expired
provider_rate_limited
provider_submit_not_accepted
provider_response_unavailable
provider_cancelled
```

Vendor exception classes/messages remain diagnostic detail, not public contract.

### Phase 6 — Remove compatibility debt

Only after cross-layer tests and live Electron verification:

- remove ChatGPT `toolBlockFor()` structured→text conversion;
- remove duplicate model scraper;
- shrink `StreamOrchestrator` to orchestration + canonical codec consumption;
- keep native grammar parser for text-only providers.

---

## 11. Cross-layer regression requirements

Because the important defects are at representation boundaries, unit tests alone are insufficient.

Required fixtures/cases:

### ChatGPT structured tool call

```text
Responses function_call event
  → Electron adapter structured event
  → /v1/swarm/streams/append
  → NDJSON persistence
  → StreamOrchestrator/canonical ledger
  → OpenAI delta.tool_calls
  → finish_reason=tool_calls
```

Assert the same `call_id`, name and arguments survive every hop.

### Mixed ChatGPT text + multiple tools

Test ordered sequence:

```text
text delta
→ function_call A
→ more text or response item boundary
→ custom_tool_call B
→ response.completed
```

Assert no duplicate calls and no text/tool reordering.

### DeepSeek/Gemini text-only tool call

Replay provider text fixture through the canonical codec and assert the same downstream OpenAI tool call behavior as before extraction.

### Stream persistence

Test:

- structured event with empty text persists;
- structured event does not alter `_stream_last_text`;
- late structured event after terminal is rejected;
- duplicate structured call is deterministic;
- retry marker does not corrupt text baseline;
- existing snapshot revision semantics are unchanged.

### Model listing

Assert dashboard/lifecycle and actual ChatGPT turn selection use one normalized model source and cannot silently disagree.

---

## 12. Anti-drift invariants

1. Electron OFF preserves the historical Console/Extension provider path.
2. `SwarmEngine` remains the authoritative task/queue/persistence owner; provider adapters do not create a second task store.
3. `KernelDispatcher` remains host-neutral.
4. `mcp_openai_adapter.py` remains a wire/schema adapter, not a provider text parser.
5. Native grammar parsing remains BackendOS-owned for text-only providers.
6. Structured provider calls must never be converted to text merely to be parsed back into structure.
7. Call identity and provider provenance must survive every affected boundary.
8. Vendor-specific ChatGPT DOM code stays outside shared BackendOS core.
9. Vendor source under `external_electron/third_party/**` stays pristine; BackendOS-specific behavior is implemented in the adapter/facade around it.
10. Dashboard model enumeration and production model selection must not have independent sources of truth.
11. Error/public lifecycle semantics are BackendOS-owned; vendor messages are diagnostics.
12. A feature flag may choose the Electron lane, but it must not change the meaning of shared OpenAI/MCP contracts.
13. Electron Gemini/DeepSeek runtime assets are pinned inside `external_electron`; runtime must not resolve the live `Chrome_Extension` checkout. Cross-repo sync is an explicit reviewed update, never an implicit filesystem dependency.
14. ChatGPT MCP/app connector access is a provider-facing capability boundary; OpenAI Chat Completions remains the client-facing boundary.
15. Do not emulate a privileged ChatGPT system/developer channel by treating ordinary visible composer prose as authoritative hidden instructions.
16. Vendored runtimes may execute optional provider mechanics, but canonical gateway/schema/capability/plugin ownership stays in BackendOS.
17. A new provider/app/plugin must be integrable through BackendOS-owned contracts without requiring edits to `third_party/codex-chatgpt-web/**`.

---

## 13. Source-of-truth map

### BackendOS

| Source | Role |
|---|---|
| `bridge_core/mcp_openai_adapter.py` | MCP/OpenAI schema and tool-loop wire conversion |
| `bridge_core/tool_calls/codec.py` | pure provider-output/tool-block parsing helpers; no routing, persistence or browser ownership |
| `bridge_core/tool_calls/resolution.py` | call-id/name resolution for client tool-result continuations |
| `bridge_core/tool_call_resolution.py` | compatibility re-export for the historical import path |
| `bridge_core/pipeline/stream_orchestrator.py` | stream lifecycle, recovery/policy integration, schema gate and OpenAI output; compatibility aliases preserve old helper imports |
| `bridge_core/native_protocol.py` | native grammar primitives |
| `bridge_core/native_grammar_profiles.py` | grammar profile/capability registry |
| `bridge_core/tool_schema.py` | tool schema/validation support |
| `bridge_core/tool_call_resolution.py` | structured tool-call resolution helpers |
| `bridge_core/pipeline/deepseek_foreign_tool_recovery.py` | DeepSeek-specific foreign grammar recovery |
| `api/models.py::SwarmStreamAppendRequest` | current provider stream wire schema |
| `swarm/endpoints.py::swarm_stream_append` | stream append API |
| `jobs/manager.py::append_stream_log` | text-delta persistence and terminal fencing |
| `bridge_core/hosts/*` | Extension/Electron host route and lifecycle boundary |

### Electron

| Source | Role |
|---|---|
| `src/provider-worker.js` | provider event/task correlation, BackendOS stream append |
| `src/backend-client.js` | BackendOS stream/control HTTP client |
| `src/providers/deepseek.js` | DeepSeek event normalization |
| `src/providers/gemini.js` | Gemini event normalization |
| `src/provider-surface.js` | provider browser surface operations for non-ChatGPT providers |
| `src/providers/chatgpt-surface.js` | default Electron-owned ChatGPT load/probe/inject/send/stream/cancel/reset surface |
| `src/codex-chatgpt-surface.js` | ChatGPT Responses facade; current structured→text compatibility conversion |
| `src/codex-browser-host.js` | ChatGPT BrowserHost compatibility/focus/debug facade |
| `src/codex-runtime.js` | vendored runtime supervision/configuration |
| `src/main.js::getProviderModels` | current duplicate ChatGPT/Gemini UI model enumeration |

### Vendored ChatGPT runtime

| Source | Role |
|---|---|
| `third_party/codex-chatgpt-web/6.1.17/full/src/adapters/chatgpt-web/browser-worker.ts` | physical ChatGPT browser turn state machine |
| `.../chatgpt-ui/composer.ts` | composer/send selectors |
| `.../chatgpt-ui/model-picker.ts` | model/effort UI support |
| `.../src/bridge.ts` | Responses event bridge, including structured tool-call items |
| `.../src/adapters/chatgpt-web/turn-execution.ts` | turn settlement/execution semantics |

---

## 14. Evidence accounting for this trace

### VERIFIED

- `mcp_openai_adapter.py` declares and implements transport-neutral MCP/OpenAI conversion; it does not own provider routing/lifecycle.
- pure tool-output parsing helpers are now extracted to `bridge_core/tool_calls/codec.py`; production stream lifecycle and remaining parsing integration stay in `StreamOrchestrator` and supporting BackendOS grammar/schema/recovery modules.
- tool-result call/name resolution is grouped under `bridge_core/tool_calls/resolution.py`, with the old import path preserved as a compatibility facade.
- `StreamOrchestrator` no longer depends on `openai_bridge` for `parse_grammar_to_json`; the codec depends directly on `bridge_core.parsers`.
- focused parser/schema/compatibility tests pass: `27 passed` for codec/non-stream/schema coverage and `56 passed` for the full native stream orchestrator plus MCP/OpenAI adapter regression set.
- direct consumer/build regression tests pass: `54 passed` across native tool-result frames, single-worker client tool-loop behavior, armored build assets and release trust-anchor checks.
- Electron DeepSeek/Gemini worker path sends cumulative text snapshots to BackendOS rather than canonical OpenAI/MCP tool-call objects.
- `SwarmStreamAppendRequest` is text-first and has no structured tool event kind.
- `append_stream_log()` performs cumulative-text delta computation and would require explicit structured-event handling.
- `CodexChatGPTSurface` converts Responses `function_call`/`custom_tool_call` items into native grammar text blocks.
- the default `electron_dom` ChatGPT path is Electron-owned and can run with `config.codexRuntime == null`.
- the vendored `ChatGptBrowserWorker` still owns model/effort selection, composer/send/Responses behavior only when the optional `codex_runtime`/Hub lane is selected.
- Electron provider model discovery is exposed through the provider surface first, with compatibility fallback where required.

### NOT VERIFIED / NOT RUN

- No live ChatGPT browser turn was started.
- No live DeepSeek/Gemini task was started.
- No schema migration or compatibility flag has been implemented.
- The explicit `CanonicalToolCall` model and structured provider event are not yet implemented.
- No claim is made that the proposed structured provider event contract is runtime-compatible until the migration tests above are implemented.

---

## 15. Final architecture rule

Use this decision rule when adding future provider behavior:

```text
If it defines WHAT BackendOS means
  → BackendOS core contract/canonical model.

If it translates a provider's output into that meaning
  → provider adapter / canonical codec.

If it converts canonical meaning to/from OpenAI or MCP
  → wire adapter (including mcp_openai_adapter.py).

If it clicks, scrapes or observes a provider web UI
  → Electron/provider implementation behind the adapter.
```

That boundary keeps BackendOS authoritative without coupling the stable Console/Extension core to ChatGPT's DOM or to a specific third-party browser implementation.
