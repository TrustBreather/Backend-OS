# Client Harness MCP Tool-Result Flow Analysis — 2026-11-03

## Scope

This document records the observed failure boundary for the live ChatGPT
Electron client-harness tool loop and evaluates, without implementing, a more
MCP-native tool-result return path.

No runtime behavior is changed by this document.

## Executive conclusion

The client-harness MCP lane reached the intended client tools successfully.
The final failure did **not** occur in `get_tools`, `action`, client execution,
tool-call ID correlation, or tab correlation.

The final request `req-c633aed7` failed at the ChatGPT Electron composer
boundary before the continuation prompt was accepted by ChatGPT:

```text
continuation_reason = prompt_not_preserved
continuation_status = 502
provider_accepted = false
tab_id = 910003
```

The current architecture is therefore a deliberate but incomplete hybrid:

- ChatGPT -> BackendOS tool discovery/call is MCP-native.
- BackendOS -> Client Harness tool execution is OpenAI `tool_calls` native.
- Client Harness -> BackendOS tool result is OpenAI `role=tool` native.
- BackendOS -> ChatGPT continuation is currently a **new Electron browser
  composer injection**, not the completion of the original MCP `tools/call`
  request.

That last boundary is exactly where `prompt_not_preserved` can break an
otherwise successful tool round trip.

## 1. Verified runtime evidence

### 1.1. All eight client tool calls were correlated back to the same ChatGPT tab

`bridge_debug.log` records four successful continuation-correlation batches:

```text
04:08:09  call_2ab33628966a, call_d21a0b4e18c1, call_be62611ad2f4 -> Tab 910003
04:09:06  call_79d6c83e3e94, call_f81e3a7ed520                 -> Tab 910003
04:09:38  call_a9c0b698765c                                     -> Tab 910003
04:10:12  call_1ce606b9c5fb, call_ce32c02687b3                  -> Tab 910003
```

This is direct evidence that the OpenAI client-harness result path retained
the call IDs and resolved the physical ChatGPT worker tab correctly.

### 1.2. The failing continuation was built for the correct tab

The prompt trace for `req-c633aed7` records:

```text
actual_enqueue_tab_id = 910003
final_prompt.bytes    = 22531
message_count         = 14
tool_count            = 8
tool_guidance.bytes   = 0
final_prompt_mode     = turn_only
tools_changed         = false
```

The request was then enqueued for Tab `910003` and a client tool registry with
eight tools was bound to the request.

### 1.3. The provider never accepted the continuation

The canonical stream artifact
`.gpt-agent/swarm/streams/req-c633aed7.ndjson` contains a single terminal
control event with:

```text
kind                = continuation_failed
continuation_reason = prompt_not_preserved
continuation_status = 502
provider_accepted   = false
```

This places the failure before a ChatGPT provider turn was accepted. It is not
evidence of a model-side tool failure or an MCP server execution failure.

## 2. Exact failure boundary in Electron

The Electron-owned ChatGPT DOM adapter uses
`buildConnectorPromptInjectionScript()` in:

```text
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\providers\chatgpt-dom.js
```

The relevant sequence is:

1. Select/verify the connector pill.
2. Insert the continuation payload into the ChatGPT composer.
3. Re-find the settled composer after connector selection.
4. Read the composer text back.
5. Normalize both strings.
6. Refuse to press Send unless the complete normalized prompt is present.

The guard is effectively:

```text
if prompt is not contained in normalized composer readback:
    fail("prompt_not_preserved")
```

This guard is behaving fail-closed: it prevents sending a continuation that
the DOM adapter cannot prove was preserved in the composer.

### What is verified

The failure is at the composer injection/readback boundary after correct tab
correlation and before Send/provider acceptance.

### What is not yet verified

The lower-level browser cause of the mismatch is still unknown. Plausible
causes include a ChatGPT composer remount after connector selection, partial
`execCommand('insertText')` application, a contenteditable normalization
change, or another DOM lifecycle transition. None of those hypotheses should
be treated as the root cause without a focused CDP/DOM trace of the failing
turn.

## 3. Current client-harness MCP flow

The active client-harness MCP profile intentionally exposes a stable native
surface rather than request-specific MCP tool names:

```text
get_tools()
action(context, tool_id, input)
```

`get_tools()` resolves the request-scoped OpenAI client tool registry and
returns dynamic tool descriptors. `action()` resolves a stable `tool_id`,
validates the supplied input against the original client schema, then relays
that call to the original OpenAI client owner.

The current end-to-end flow is:

```text
Client Harness
  POST /v1/chat/completions + tools[]
        |
        v
BackendOS request-scoped client-tool registry
        |
        v
Electron ChatGPT tab
        |
        v
ChatGPT @BackendOS MCP connector
        |
        +---- tools/list -> stable get_tools + action surface
        |
        +---- tools/call get_tools()
        |       -> dynamic client-owned tool descriptors
        |
        +---- tools/call action(context, tool_id, input)
                |
                v
          BackendOS registers direct call_id
                |
                v
          OpenAI delta.tool_calls -> Client Harness
                |
                v
          Client executes local tool
                |
                v
          POST continuation with role=tool + tool_call_id
                |
                v
          BackendOS correlates exact call_id -> Tab 910003
                |
                v
          Serialize continuation text
                |
                v
          Electron injects a new composer turn into ChatGPT
```

## 4. Why this is hybrid rather than a full MCP result round trip

The important implementation detail is what `action()` returns to ChatGPT.

Today, `mcp_core/mcp_protocol.py::_relay_client_tool_request()`:

1. creates a new `call_<id>`;
2. persists/registers that call for the client harness;
3. appends an OpenAI-compatible `tool_call` event to the provider stream;
4. returns immediately to the MCP caller with a small success payload:

```json
{
  "status": "client_execution_requested",
  "call_id": "call_...",
  "tool": "..."
}
```

That MCP response is **not** the eventual result of the client-owned tool.
The original MCP `tools/call action(...)` is already complete from the MCP
protocol's point of view.

The real tool output arrives later through a separate OpenAI request:

```json
{
  "role": "tool",
  "tool_call_id": "call_...",
  "content": "..."
}
```

BackendOS then converts that later result into a continuation for the existing
ChatGPT tab. For the Electron ChatGPT provider, that continuation currently
crosses the browser composer boundary again.

Therefore the result direction is not:

```text
MCP tools/call -> wait -> MCP CallToolResult -> ChatGPT continues
```

It is:

```text
MCP tools/call
  -> "client_execution_requested"
  -> OpenAI tool_call to client
  -> later OpenAI role=tool result
  -> new browser continuation turn
```

This split is the architectural reason a browser composer failure can occur
after all client tools have executed successfully.

## 5. Is the current design wrong?

Not categorically. It solves a real protocol-ownership constraint:

- the Client Harness owns actual local tool execution;
- the client expects OpenAI Chat Completions `tool_calls` / `role=tool`;
- ChatGPT sees BackendOS through an MCP connector;
- BackendOS must bridge those two ownership domains without allowing ChatGPT
  or the browser runtime to execute client-owned filesystem/terminal tools
  directly.

The current design is therefore a valid bridge, but its continuation half has
a weaker reliability boundary than a fully native MCP call/result lifecycle.
The weak point is not the `get_tools + action` abstraction itself. The weak
point is that the eventual tool result is delivered to ChatGPT through a new
DOM-injected turn instead of resolving the MCP invocation that initiated the
tool call.

## 6. Hypothetical native MCP-result architecture

If BackendOS later chooses to make the result path MCP-native, the conceptual
flow would be:

```text
ChatGPT
  tools/call action(context, tool_id, input)
        |
        v
BackendOS creates PendingMcpInvocation
  - mcp request/session identity
  - client call_id
  - root/tool registry identity
  - target ChatGPT session/tab provenance
  - timeout/cancellation state
        |
        v
BackendOS emits OpenAI tool_call -> Client Harness
        |
        v
Client executes tool
        |
        v
Client sends role=tool + tool_call_id
        |
        v
BackendOS matches tool_call_id -> PendingMcpInvocation
        |
        v
Resolve original MCP tools/call with CallToolResult
        |
        v
ChatGPT continues natively inside the original MCP tool lifecycle
```

The key difference is that `action()` would no longer return
`client_execution_requested` as its final MCP result. Its MCP RPC would remain
pending until the client result arrives or the invocation reaches a terminal
timeout/cancellation/error state.

## 7. Benefits of a native MCP-result path

The main expected benefits are architectural rather than cosmetic:

- No Electron composer reinjection for ordinary client tool results.
- No need to re-select/re-verify the connector pill for every tool result.
- No `prompt_not_preserved` guard on the result-return path.
- MCP-native structured success/error result semantics.
- A direct lifecycle relation between the initiating MCP request and the
  eventual client result.
- Cleaner separation: Electron remains browser/provider transport, while
  tool-result correlation remains in BackendOS protocol/lifecycle code.

It would also make the protocol story easier to reason about:

```text
ChatGPT-facing side: MCP request -> MCP result
Client-facing side:  OpenAI tool_call -> OpenAI role=tool result
BackendOS:            correlation/translation bridge between the two
```

## 8. Costs and unresolved questions before any redesign

A native MCP-result implementation would be materially more stateful. It
should not be implemented until the following are verified.

### 8.1. Pending MCP call lifetime

The most important unknown is whether the OpenAI/ChatGPT MCP connector and the
current tunnel transport allow one `tools/call` request to remain pending long
enough for arbitrary client-harness execution.

This must be measured empirically. A design that assumes an unlimited MCP RPC
lifetime could be less reliable than the current bridge if the connector,
tunnel, proxy, or ChatGPT side enforces a short deadline.

### 8.2. Cancellation and disconnect semantics

The design needs explicit rules for:

- ChatGPT cancels the tool call;
- client disconnects after receiving the OpenAI tool call;
- Electron/tab is replaced while the MCP call is pending;
- tunnel reconnects;
- BackendOS restarts;
- duplicate or late `role=tool` messages arrive.

### 8.3. Parallel tool calls

Multiple MCP `action()` calls may be active at once. Each pending MCP request
must have an independent identity and must map one-to-one to the OpenAI
`tool_call_id` returned to the client.

The system must preserve ordering semantics without incorrectly forcing
serialization where the client/provider supports parallel calls.

### 8.4. Persistence and restart recovery

Persisting correlation metadata is possible, but a process restart cannot
necessarily resurrect the underlying network request that was waiting for an
MCP response. The architecture must define whether restart means:

- terminal failure of outstanding MCP calls;
- reconnect/resume if the transport supports it;
- replay through a new provider turn;
- or an explicitly unsupported recovery boundary.

### 8.5. Error representation

Client execution failures must map intentionally to MCP `CallToolResult`
error semantics. They must not be flattened into a successful text payload or
silently converted into a generic provider continuation failure.

## 9. Recommended decision gate before implementation

Do not redesign this path solely because `req-c633aed7` hit
`prompt_not_preserved`.

Two independent questions should be answered first:

1. **DOM defect question:** why did the 22,531-byte continuation fail the
   composer preservation guard on this turn?
2. **Protocol architecture question:** can the OpenAI MCP connector/tunnel
   safely keep `tools/call action(...)` pending for the real duration of a
   client-harness tool execution, including parallel calls and cancellation?

If the MCP pending-call lifetime is sufficient, a deferred native MCP result
path is architecturally cleaner and removes the browser composer from the
normal result loop. If the MCP transport has a short or unstable deadline, the
current hybrid design may remain necessary, in which case the Electron
continuation injection path itself needs to be hardened and tested.

## 10. Acceptance accounting for this analysis

| Criterion | Status | Evidence |
| --- | --- | --- |
| Identify whether the observed client tools executed/correlated | VERIFIED | Eight call IDs correlated to Tab 910003 in `bridge_debug.log` |
| Identify the final failure boundary | VERIFIED | `req-c633aed7.ndjson`: `prompt_not_preserved`, 502, `provider_accepted=false` |
| Confirm correct continuation route/tab before failure | VERIFIED | prompt trace: `actual_enqueue_tab_id=910003`, 14 messages, 8 tools |
| Confirm Electron fail-closed readback guard | VERIFIED | `external_electron/src/providers/chatgpt-dom.js` composer readback check |
| Determine exact low-level DOM cause | NOT VERIFIED | Requires focused live CDP/DOM trace |
| Determine whether current result path is full native MCP | VERIFIED: NO | `action()` returns `client_execution_requested` before actual client result |
| Determine feasibility of deferred MCP result architecture | NOT VERIFIED | Requires live measurement of MCP/tunnel pending-call timeout and cancellation behavior |

## 11. No implementation performed

This analysis does not change the MCP schema, Electron provider behavior,
client tool broker, continuation logic, tunnel configuration, or ChatGPT
connector behavior. It is a design/evidence record only.

## 12. Implementation update — opt-in deferred MCP result lifecycle

The analysis above records the pre-implementation state. A later implementation
on the same date added the native-result experiment as a separate, opt-in
lifecycle while preserving the existing browser continuation path as the
default.

### 12.1. Runtime setting and scope

The persisted setting is:

```text
chatgpt_client_tool_result_mode = browser_continuation | mcp_deferred_result
```

`browser_continuation` remains the default and rollback path. Electron exposes
the same setting as a dedicated experimental checkbox near ChatGPT Hub
behavior. The mode is independent of `chatgpt_hub_enabled` and applies only to
the Electron ChatGPT direct `client_harness` tool lane. Gemini, DeepSeek,
Extension routing, Hub worker delegation, and the stable MCP connector surface
remain unchanged.

The public ChatGPT connector surface is still only:

```text
get_tools()
action(context, tool_id, input)
```

Dynamic client tools are not promoted into native MCP action definitions.

### 12.2. Deferred lifecycle

When `mcp_deferred_result` is selected, the mode is pinned to each emitted
direct tool call. Changing the Dashboard setting after emission cannot reroute
that in-flight call.

The implemented flow is:

```text
ChatGPT MCP action(...)
  -> BackendOS keeps tools/call pending
  -> BackendOS emits OpenAI delta.tool_calls to the Client Harness
  -> first /v1/chat/completions response ends with finish_reason=tool_calls
     without ACK/cleanup of the provider job
  -> Client Harness executes the local tool
  -> Client sends role=tool + tool_call_id
  -> BackendOS attaches that HTTP request to the existing ChatGPT provider job
     at the persisted stream cursor; no new Electron composer submission
  -> pending MCP action resolves with the real client result
  -> ChatGPT continues inside the same provider/MCP lifecycle
  -> final ChatGPT output streams on the attached HTTP request
  -> final completion owns the provider stream ACK/cleanup
```

Timeout and cancellation are terminal errors in deferred mode. There is no
silent fallback to `browser_continuation`.

### 12.3. Verification performed

Focused BackendOS lifecycle/settings/MCP transport tests: `22 passed`.

Broader impacted BackendOS regression set: `153 passed`.

Electron syntax/contract verification: `npm run check` passed and
`npm run test:contract` passed `92/92` tests.

Live runtime verification after restarting BackendOS + Electron from the
updated source:

- MCP ingress reported `provider=openai_tunnel`, `status=ready`,
  `runtime_identity=backendos`.
- All three Electron workers registered and became idle; ChatGPT was Tab
  `910003`.
- Settings round-trip succeeded:
  `browser_continuation -> mcp_deferred_result -> browser_continuation`.
- A real ChatGPT request using client tool `fixture_echo` produced HTTP 200,
  `finish_reason=tool_calls`, call ID `call_14ab6a8c9a8a`, and the expected
  arguments.
- The `role=tool` continuation returned HTTP 200 with `finish_reason=stop` and
  ChatGPT consumed the exact client result.
- Backend log evidence for job `req-1a1c386e` recorded:
  `Deferred MCP tool boundary` at cursor `1188`, then
  `Attached deferred client tool continuation`, then
  `Reusing existing provider job`. Only the first request created the Swarm
  job; the continuation did not enqueue a second provider task.
- The durable stream artifact contained
  `snapshot -> tool_call -> snapshot -> done`.
- The broker persisted the call as `status=completed`,
  `result_delivery_mode=mcp_deferred_result`, `resume_stream_offset=1188`,
  with the real client result and `result_is_error=false`.
- The runtime setting was restored to `browser_continuation` after the live
  test.

The configured embedded CDP port was not listening in the normal Electron DOM
transport during this run, so the live proof used the authenticated Electron
runtime diagnostics plus BackendOS/Swarm/broker artifacts rather than a CDP
DOM trace.
