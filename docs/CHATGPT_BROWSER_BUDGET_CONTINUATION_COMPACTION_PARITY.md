# ChatGPT Web Browser Budget, Tool Continuation, and Context Rotation

Status: current design note based on the pinned `codex-chatgpt-web` 6.1.17
reference and live BackendOS/Electron traces.

## Executive finding

ChatGPT has independent limits: model token context, one physical composer
message, attachment reserve, and tool-continuation semantics. Character count
is not a universal context limit.

The pinned reference measures these one-message boundaries:

| Reference route | Boundary | Meaning |
| --- | ---: | --- |
| Plus/Instant | `211,256` chars | Conservative default browser composer ceiling |
| Plus Medium/High | `500,000` chars | Separate server/request ceiling |
| Pro Instant | `545,000` chars | Pro Instant composer boundary |
| Pro model route | `1,635,000` chars | Pro model boundary, not a generic guarantee |
| Free/Luna | `28,000` visible input tokens | Token budget after platform reserve |

These values are not interchangeable. A client that cannot prove the selected
account/mode should use the conservative `211,256` continuation budget or fail
closed with an actionable error.

## Reference owners and lessons

Reference tree:

```text
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full
```

Important owners:

- `src/chatgpt-web-models.ts` owns model/mode-specific context and physical
  transport limits.
- `src/adapters/chatgpt-web/browser-worker.ts` preflights prompt characters,
  visible message tokens, estimated input tokens, and attachment reserves
  before opening/sending a browser turn.
- The same worker observes the network rejection `input_too_large` and the
  visible alert `The message you submitted was too long...`.
- `src/adapters/chatgpt-web/attachment-upload.ts` waits for real
  `file.processing.completed`; a file ID or preview tile alone is not proof.
- `src/chatgpt-session.ts` verifies a new/temporary chat URL. Clearing the
  composer is not session rotation.
- `compaction-handoff.ts` and `compaction-continuation.ts` preserve the
  logical task across physical browser retirement.

The reference sequence is:

```text
canonical history
  → estimate tokens + message chars + attachment reserve
  → preflight before send
  → compact/rotate when the next message cannot fit
  → create/verify a fresh chat epoch
  → submit replacement context
  → preserve task/checkpoint provenance
```

It never silently truncates a tool result, splits arbitrary JSON in the middle,
or retries the same oversized message unchanged.

## BackendOS evidence and current mismatch

`openai_bridge.py` currently protects the local HTTP/process boundary at 5 MiB
text and 50 MiB total rendered payload. That does not prove that ChatGPT's
composer accepts the message.

The previous live browser-continuation failure recorded:

```text
request_id=req-1212317f
provider=chatgpt
is_new_tab=false
final_prompt.bytes=703930
submit_reason=send_missing_or_disabled
provider_accepted=false
```

The screenshot showed the transport/image marker in the ChatGPT composer. The
failure was therefore at the provider physical-message boundary, not at the
local 5 MiB guard.

## Tool-result delivery policy

```text
browser_continuation
  ChatGPT tool call
  → client executes tool
  → role=tool request
  → BackendOS injects result into ChatGPT composer

mcp_deferred_result
  ChatGPT tool call
  → BackendOS leaves MCP action pending
  → client executes tool
  → role=tool request
  → BackendOS resumes the existing provider job/cursor
  → no second large composer injection
```

The persisted setting remains authoritative and the historical
`browser_continuation` default is preserved. `mcp_deferred_result` is still an
explicit opt-in. The mode is pinned per emitted call; oversized-result storage
below is independent of that choice.

For either delivery mode, a ChatGPT browser tool result larger than the
BackendOS inline guard (`180,000` characters) is stored verbatim under the
managed artifact store as ordered UTF-8 part files plus `manifest.json`. The
browser composer receives only a short pointer containing the manifest path,
artifact ID, counts, and an explicit choice reminder. BackendOS does not read a
part, reconstruct the result, summarize it, select a “next” part, or rotate the
chat. The model decides whether the active declared read/file capability is
needed and, if so, reads the manifest and chosen parts itself.

This is path chunking, not context compaction and not a second multipart chat
transaction. The complete body remains available at the manifest/part paths;
the pointer is the only provider-visible replacement for the oversized result.

The artifact group has this shape:

```text
.gpt-agent/jobs/mcp_default_session/artifacts/chatgpt-tool-results/<artifact_id>/
  manifest.json
  part-0001-of-NNNN.txt
  part-0002-of-NNNN.txt
  ...
```

The manifest is a request-level index. Its `results[]` entries preserve each
`tool_call_id` and `tool_name`, then record that result's exact ordered part
paths, UTF-8 byte/character counts, per-part SHA-256, and whole-result
SHA-256. A failed write leaves the original inline result untouched and records
a diagnostic error; it never advertises a partial manifest.

The physical admission decision is still request-level: multiple individually
small results can exceed the composer budget in aggregate. The stored data
boundary is result-level: the model can read only the `results[]` entry it
needs instead of reconstructing every result.

## Compaction and fresh-session contract to adopt

1. Stop same-session retry when the next physical message cannot fit.
2. Preserve canonical history, user intent, tool correlation, completed results,
   pending work, and the exact next action.
3. Produce one bounded, self-contained checkpoint outside the oversized tool
   result being compacted.
4. Require structured handoff acceptance; text that merely resembles a summary
   is not proof.
5. Retire/abort the old physical turn only after checkpoint/cursor ownership is
   settled.
6. Start and verify a fresh temporary/new chat epoch.
7. Submit replacement context through the same size preflight.
8. Reattach only current task connector, images, and capability metadata.
9. Continue the logical BackendOS task without creating a duplicate Swarm job
   or losing the original tool correlation.

For the ordinary `electron_dom` provider, path chunking is implemented at the
BackendOS prompt boundary. Full structured browser compaction/new-chat handoff
remains a separate owner-aware lifecycle and must run only when the context
window/compaction threshold is near; clearing the composer is not an acceptable
substitute for that lifecycle. A large individual tool result alone does not
trigger compaction or a new chat.

## Do not copy blindly

- Do not use one `200,000` magic number for every account/model.
- Do not call artifact path chunking compaction; it must preserve the complete
  original result and leave part selection to the model.
- Do not treat composer insertion, file ID, or HTTP 200 alone as acceptance.
- Do not switch delivery mode for an already-emitted tool call.
- Do not close/reset a provider tab before checkpoint/cursor ownership settles.
- Do not make the vendored launcher the BackendOS queue or MCP owner.

## Evidence retained

- Failed continuation: `req-1212317f`, `final_prompt.bytes=703930`,
  `send_missing_or_disabled`.
- Successful live image roundtrip after native file-input repair:
  `req-79da29c1`, `snapshot → done`, `chatgpt_dom_send_clicked`, HTTP 200,
  provider returned to `idle`.
- Deferred MCP existing-job continuation evidence is recorded in
  `docs/CLIENT_HARNESS_MCP_TOOL_RESULT_FLOW_ANALYSIS_2026-11-03.md`.
