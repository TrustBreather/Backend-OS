# Non-stream Harvest `JOB_NOT_FOUND` Audit

Status: `VERIFIED — non-stream result lifecycle mismatch; interleaving-dependent symptom`

Scope: OpenAI-compatible `POST /v1/chat/completions` with `stream=false`,
exercised through the standalone `zalo-llm-plugin` tool matrix.

## Symptom

The same non-stream request path is nondeterministic:

- Some jobs complete successfully after the stream terminal event:

  ```text
  [Bridge] Stream completion ACK for req-f61589b3: cleared=False
  [Bridge] Stream DONE for req-f61589b3
  [Bridge] Non-stream harvest success. Length: 194. Extracted 0 tools.
  ```

- Other jobs fail immediately after the completion ACK clears the task:

  ```text
  [Bridge] Stream completion ACK for req-92b0ac4e: cleared=True
  [Bridge] Stream DONE for req-92b0ac4e
  [Bridge] Non-stream harvest failed: HTTP 404 - {"status":"FAILED","summary":"External job result not found for req-92b0ac4e",...}
  ```

The same `JOB_NOT_FOUND` pattern was observed for `req-8ef97abd`,
`req-35286acf`, and `req-cb054193`. The plugin endpoint, Zalo login, and tool
policy were healthy during these runs; the failure happened after the backend
worker stream completed.

## Source-backed causal path

1. `swarm_external_enqueue()` stores the job in
   `engine.external_job_metadata` and queues the browser task. See
   `swarm/endpoints.py:520-588`.

2. For `submit_enabled=False`, the Extension deliberately skips
   `POST /external/harvest` and only unlocks the worker. See
   `Chrome_Extension/background.js:1247+`.

3. The non-stream branch of `StreamOrchestrator.generate_sse()` consumes the
   stream and then calls `wait_for_harvest()`. That function fetches:

   ```text
   GET /swarm/external/result?task_id=<job_id>
   ```

   See `bridge_core/pipeline/stream_orchestrator.py:1939+`.

4. The browser sends the terminal stream ACK to
   `POST /swarm/streams/complete`. `complete_stream_task()` checks the exact
   task, sees `submit_enabled=False`, and calls
   `_forget_external_job_no_lock(task_id)` before returning `cleared=True`.
   See `swarm_engine.py:1221-1271`, especially line 1264.

   Important correction: `_forget_external_job_no_lock()` currently removes
   callbacks, webhook secrets, parent-tab metadata, and job metadata. It does
   **not** call `external_results.pop(job_id, None)`. Therefore this audit does
   not claim that the completion ACK directly deletes `external_results`.

5. `swarm_external_result()` reads `swarm_engine.external_results[task_id]`.
   If no external harvest created that entry, it returns 404 `External job
   result not found`. See `swarm/endpoints.py:486-493`.

The resulting state machine is:

```text
enqueue external job
  → normal chat uses submit_enabled=False
  → Extension skips POST /external/harvest
  → external_results[job_id] is never created
  → browser produces stream terminal event
  → /swarm/streams/complete clears metadata
  → non-stream wait_for_harvest fetches /external/result
  → 404 JOB_NOT_FOUND
```

The observed `cleared=False`/success and `cleared=True`/404 mixture proves that
more than one task lifecycle path is present. It does not, by itself, prove a
single cleanup-only interleaving. The current source proves the stronger
contract mismatch: non-stream fetches `/external/result` for jobs that can be
enqueued with `submit_enabled=False`, while the Extension explicitly skips
`/external/harvest` for those jobs.

## Why this is not a Zalo plugin failure

The affected request reaches the backend and creates a worker job. The
standalone plugin successfully passed:

- `GET /health` on `:3210`;
- `GET /v1/models`;
- plugin manifest discovery;
- read-only `zalo_get_status`;
- direct Zalo `sendText` test to the primary contact.

The failure is in the backend's non-stream result lifecycle after stream
completion. It can prevent the LLM tool loop from receiving a final result even
when the browser worker already produced one.

## Latest Zalo no-response trace

For the Zalo inbound message `new test` from the primary contact, the native
plugin log showed:

```text
[zalo] RAW message: ... self=false ... content="new test"
[agent] message handling failed: Backend LLM HTTP 500: {"error":{"message":"Harvest Result Sync Failed..."}}
```

The backend log for the same turn was:

```text
[Bridge][DEBUG] Received 4 tools
[Bridge] Pushing payload to Swarm Backend: req-b40148ff
[Bridge] Job created in Swarm Backend: req-b40148ff
[Bridge] Stream completion ACK for req-b40148ff: cleared=True
[Bridge] Stream DONE for req-b40148ff
[Bridge] Non-stream harvest failed: HTTP 404 - External job result not found
```

The attached DeepSeek screenshot shows the browser worker had already generated
a native `zalo_send_message` block with the correct primary `threadId`. That
block never reached the plugin executor because the non-stream HTTP request
failed while fetching the worker result. Therefore this is not a bad Zalo
thread ID or a missing sender metadata issue; the failure is between backend
harvest and the plugin's LLM completion response.

## Stream vs non-stream behavior

`stream=true` returns the live `StreamingResponse` directly from the SSE
generator and does not enter the non-stream `wait_for_harvest()` REST fetch.
The specific 404 mismatch documented here is therefore in the non-stream
hybrid wrapper. A direct stream probe returned HTTP 200 SSE and the stream
matrix produced tool calls; that does not claim stream mode is race-free under
stress or late/out-of-order events.

## Smallest safe fix options

The backend should choose one authoritative lifecycle, then add a regression
test around the irreversible boundary:

1. Keep the final external result available until `wait_for_harvest()` has read
   it, then release it with an explicit result-ack/TTL cleanup; or
2. Change the non-stream path to consume an immutable terminal snapshot from
   the stream store instead of fetching a mutable `external_results` entry
   after completion cleanup.

Do not make the client retry blindly after `JOB_NOT_FOUND`: the browser side
effect already completed and a retry could duplicate the user-visible action.

## Required regression cases

- `COVERED`: normal stream completion with `cleared=False` and result fetch.
- `COVERED`: current source has an exact task/tab completion guard.
- `NOT COVERED`: `submit_enabled=False` non-stream job is intentionally handled
  without `/external/harvest` but still reaches `/external/result`.
- `NOT COVERED`: completion ACK happens before non-stream result fetch and the
  final result remains readable when an external result exists.
- `NOT COVERED`: duplicate terminal ACK does not remove the result before the
  first reader consumes it.
- `NOT COVERED`: restart/recovery between stream terminal event and result
  fetch preserves or explicitly reports the terminal result.

No production backend source was changed by this audit. The finding is ready
for a focused backend patch and regression test.

## Reproduction rerun (2026-10-13 10:10–10:11 local)

The current on-disk plugin commit was `3f6c14f` and the native plugin was
serving on `127.0.0.1:8787`; backend PID `17044` was listening on `:3210`.
The plugin health response reported `loggedIn=true`, `ownId=630043224773209519`,
`standaloneAgent.enabled=true`, and backend
`http://127.0.0.1:3210/v1`.

The verification commands and outcomes were:

```text
npm test
11 passed, 0 failed, exit 0

npm run test:llm3210
backend health/token/models: PASS
plugin manifest/read-only zalo_get_status: PASS
OpenAI non-stream chat: FAIL, HTTP 500:
  Browser AI failed: Task was cancelled because its worker tab is no longer available
summary: pass=5 fail=1, exit 1

ZALO_MATRIX_DRY_RUN=1 ZALO_MATRIX_STREAM=1 node scripts/llm-tool-matrix.mjs
LLM calls=8; tools=4; pass=9; blocked_or_expected=1; errors=0; omitted=0; llm_error=no
exit 0
```

The backend log for the failed non-stream request records the exact early
failure path:

```text
[Bridge] Job req-d2146d57: Task was cancelled because its worker tab is no longer available
[Bridge] Timeout cleanup ACK for req-d2146d57: HTTP 200
[Bridge] Non-stream aborted due to early stream error: Task was cancelled because its worker tab is no longer available
```

This confirms the plugin is not reaching its tool executor for that turn. The
plugin's `StandaloneAgent.completeWithTools()` calls `llmClient.complete()`
without `stream: true` (`standaloneAgent.js:169-175`), so normal Zalo inbound
messages select the backend's fragile non-stream hybrid wrapper. The plugin
unit tests and stream matrix pass because they validate the parser/tool path or
explicitly exercise `stream=true`; they do not prove the default Zalo runtime
path works while the backend worker lifecycle is unstable.

The latest `worker tab is no longer available` error is a separate early-stream
failure mode from the previously observed `JOB_NOT_FOUND` result-lifecycle
mismatch. Both are backend-side failures before the plugin can parse the
assistant's `zalo_send_message` block. No Zalo source or production backend
source was changed during this rerun.

## Plugin-side mitigation (2026-10-13)

The standalone plugin was changed at
`C:\Users\NCO\OneDrive\Desktop\New folder (22)\hermes-zalo-plugin\standaloneAgent.js:172`
so every Zalo auto-reply LLM turn explicitly sends `stream: true`. The
round-trip unit test now asserts that flag. This avoids the backend's failing
non-stream hybrid wrapper for the normal Zalo path; it does not repair callers
that intentionally request `stream:false`.

Runtime verification after restarting the native plugin:

```text
plugin PID=9616, port=8787
health: loggedIn=true, sessionDead=false, standaloneAgent.enabled=true
backend: http://127.0.0.1:3210/v1

ZALO_MATRIX_DRY_RUN=1 ZALO_MATRIX_STREAM=1 node scripts/llm-tool-matrix.mjs
LLM calls=5; tools=4; pass=5; blocked_or_expected=2; errors=0; omitted=0; llm_error=no
exit 0
```

The matrix used `DRY_RUN`, so it did not send a new message to the primary
contact. A real inbound primary-to-secondary Zalo turn is still required to
prove the complete external delivery path after restart; the current evidence
proves the live plugin/backend stream path and tool execution, not that
unobserved inbound turn.

## Zalo no-delivery trace and plugin fix (2026-10-13 10:19–10:21 local)

The screenshot's `ji` turn correlated with backend requests
`req-4313c76d`, `req-d8fd2c12`, `req-0b40ead2`, and `req-ece273f1`. All four
reached the stream path and ended with `Stream completion ACK` plus `Stream
DONE`; none returned `JOB_NOT_FOUND` or HTTP 500. This ruled out the earlier
non-stream backend failure for this turn.

An E2E harness then used the real `:3210` backend and real plugin
`StandaloneAgent`, but replaced the Zalo client's `sendText` with a capture
function so no additional external message was sent during diagnosis. The
result before the fix was:

```text
inbound thread: 604266163942060403
LLM tool send target: 604266163942060400
```

The model was producing outbound tool calls, but the last three digits were
wrong, so Zalo delivery went to a different/non-visible thread. The plugin now
binds every `zalo_send_message` executed inside an auto-reply turn to the
original inbound `message.threadId` and `message.threadType`. The generic
`POST /tool` contract remains unchanged for explicitly requested external
tool calls.

After the fix, the same real-backend harness captured two tool sends, both to
the correct thread:

```text
sendCalls[0].threadId = 604266163942060403
sendCalls[1].threadId = 604266163942060403
exit 0
```

The plugin regression suite passed `11/11`. The native plugin was then
restarted as PID `9728` with `standaloneAgent.enabled=true`. Post-restart
stream matrix verification used `DRY_RUN` and passed:

```text
mode=stream; LLM calls=4; tools=4; pass=5; blocked_or_expected=1;
errors=0; omitted=0; llm_error=no; exit=0
```

The only remaining unverified cell is the visible delivery of a fresh real
primary-to-secondary inbound turn after this restart; the user can perform
that final Zalo check without any further configuration change.

## Non-stream output and tool-call parser trace (2026-10-13)

Status: `VERIFIED — parser branch`; `NOT VERIFIED — raw production payload
format for the suspected full-raw-output turn`

The non-stream response path is:

```text
GET /swarm/external/result?task_id=<job_id>
  → result_res.json()["result"]
  → repair_json(harvest_data)
  → final_clean_text
  → selected parser based on use_native_grammar_protocol
  → message.content + optional message.tool_calls
```

Source-backed behavior:

- `bridge_core/pipeline/stream_orchestrator.py:1972-1987` unwraps the
  external result and converts it to `final_clean_text`.
- With `use_native_grammar_protocol=true`,
  `iter_native_tool_blocks(final_clean_text, valid_tool_names=...)` is used.
- With native grammar disabled, the only string fallback is the legacy
  `<call:tool_name>...</call:tool_name>` regex.
- Every matched block becomes an OpenAI-compatible entry in
  `message.tool_calls` at `stream_orchestrator.py:2317-2323`.
- If no block matches, the remaining text is returned as
  `message.content`, `tool_calls` is omitted, and `finish_reason` is
  `stop` at `stream_orchestrator.py:2326-2346`.

The current root configuration is:

```text
use_native_grammar_protocol=true
use_native_grammar_batch_mode=false
native_grammar_syntax_version=beta
```

Therefore a valid native block such as:

```text
:::tool zalo_send_message
threadId=...
text=...
:::
```

is parsed into `message.tool_calls`. The focused regression test
`test_non_stream_native_grammar_feedback_is_not_returned_as_assistant_text`
passed, and the existing native grammar retry test passed as well:

```text
2 passed
```

The runtime log also proves the parser is active for malformed native output:

```text
[Bridge] Rejected native tool block: Native grammar error ...
[Bridge] Queued native grammar feedback ...
```

That is evidence of parser execution, not evidence that every production
output format is recognized.

### Compatibility gap

If `final_clean_text` is an OpenAI-style JSON object such as:

```json
{"tool_calls":[{"type":"function","function":{"name":"zalo_send_message","arguments":"{...}"}}]}
```

the current non-stream string parser does not extract it. Native parsing looks
for `:::tool ... :::`; legacy parsing looks for `<call:...>...</call:...>`.
The JSON object would therefore be returned as assistant `content` with
`finish_reason=stop`.

This is a source-level compatibility gap, but it is `NOT VERIFIED` as the
format of the specific raw production payload behind the `Extracted 0 tools`
logs. Those logs record only the final length and extracted count; they do not
persist the raw result, so `Extracted 0 tools` alone cannot distinguish plain
assistant text from an unrecognized JSON tool-call envelope.

The current Zalo standalone agent explicitly requests `stream=true` at
`hermes-zalo-plugin/standaloneAgent.js:172`, so the default Zalo inbound path
uses the streaming parser and does not prove or disprove this non-stream JSON
fallback gap. Other callers that explicitly request `stream=false` remain in
scope.

### Optional fallback decision

Do not enable a broad raw-output fallback based only on the current log count.
If accepting OpenAI JSON tool-call envelopes is part of the intended contract,
add an explicit opt-in setting such as
`nonstream_tool_call_fallback_enabled=false` and test this order:

```text
structured result/tool_calls
  → native :::tool parser
  → legacy <call:...> parser
  → optional OpenAI JSON tool_calls fallback
  → plain assistant content
```

The fallback must be opt-in until the wire contract is confirmed, because
blindly parsing arbitrary JSON/prose as a tool call could execute unintended
actions. At the time of the original trace no production parser source had
been changed; the opt-in implementation is recorded in the section below.

## Opt-in structured tool-call fallback (2026-10-13)

Status: `IMPLEMENTED — disabled by default`

The backend now has an optional setting:

```json
"nonstream_tool_call_fallback_enabled": false
```

When enabled, the non-stream result path accepts an OpenAI-shaped JSON
envelope containing `tool_calls`, including the common nested `message` or
`choices[0].message` shapes. It converts only declared tool names into the
existing OpenAI-compatible `message.tool_calls` structure. Undeclared names,
plain text, and malformed JSON are ignored and continue through the existing
native/legacy parser path.

The default remains `false`; the current native beta contract is unchanged.
The implementation is in:

- `bridge_core/settings_manager.py` — strict boolean setting/default;
- `bridge_core/pipeline/stream_orchestrator.py` — opt-in envelope extraction;
- `tests/test_nonstream_tool_call_fallback.py` — structured extraction,
  undeclared-name rejection, and malformed/plain-text bypass cases.

Verification:

```text
test_nonstream_tool_call_fallback.py: 4 passed
test_non_stream_native_grammar_feedback_is_not_returned_as_assistant_text: passed
test_native_stream_retries_invalid_grammar_as_internal_feedback: passed
```

This fallback does not repair the separate `JOB_NOT_FOUND` lifecycle mismatch;
it only prevents a confirmed-compatible OpenAI JSON tool envelope from being
returned as raw assistant content when a caller explicitly enables the
setting. The current root runtime has not enabled the flag, and no claim is
made that the historical `Extracted 0 tools` payloads were JSON envelopes.
