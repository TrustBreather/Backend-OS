# Incident Trace: Gemini Native Tool Call Was Rejected, Then Reappeared Unbound

- **Status:** `VERIFIED` for the persisted-stream, parser, and routing trace. No
  production fix is included in this document.
- **Date:** 2026-10-27 (UTC+7)
- **Affected registered tab:** `1048899209` (`provider=gemini`)
- **Native profile:** `unicode_frame_v1`
- **Client-visible symptom:** Gemini showed a syntactically valid-looking
  `run_commands` block, but no OpenAI-compatible `tool_calls` event reached the
  client to execute it.

---

## 1. Conclusion

There are two separate facts in the trace, and both are necessary to explain
the symptom.

1. The task-bound response `req-8f453cbb` was **not** the single valid block
   visible at the bottom of the Gemini page. Its persisted snapshot contains
   two `run_commands` blocks concatenated as one response, with the first
   close and the second open marker on the same physical line:

   ```text
   ⟵⟶tool run_commands
   ```

   Unicode Frame requires `⟵` to be the only content on its line. The strict
   boundary scanner therefore does not close the first block there; it reaches
   the final standalone `⟵`, and the parser receives the attached boundary as
   body line 8. The parser rejects it before emitting a client tool call.

2. The later `gemini_1793076938536.ndjson` snapshot **does** parse as one
   valid `run_commands` call. It was written at `11:55:38.536 +07:00` with
   `task_id=null` and `mission_id=null`, however. The grammar-feedback task had
   already completed at `11:55:22.194 +07:00` and BackendOS had acknowledged
   its completion. The late snapshot consequently belongs only to the manual
   provider stream `gemini_1793076938536`; no active `/v1/chat/completions`
   SSE loop was polling that stream and nothing could emit its parsed call to
   the OpenAI client.

The direct break is therefore:

```text
provider snapshot with attached native boundaries
  -> strict parser rejects the task-bound response
  -> task-bound grammar-feedback response returns prose and finishes
  -> later valid-looking snapshot has no task/mission correlation
  -> stream is persisted as a manual provider artifact, not relayed as a tool call
```

This is **not** evidence that the Unicode array syntax in the visible final
block is invalid. The exact standalone final block parses successfully.

---

## 2. Scope and Evidence Sources

The trace is read-only. It covers the files supplied for the incident and the
authoritative local runtime log:

| Artifact family | Result |
| --- | --- |
| `req-*.ndjson` and `gemini_req-*.ndjson` | Each requested `req`/`gemini_req` pair is byte-identical. They are task-stream and provider-stream aliases, not separate Gemini attempts. |
| `gemini_grammar-feedback-*.ndjson` and `grammar-feedback-*.ndjson` | Each requested grammar-feedback pair is byte-identical aliases. |
| `bridge_debug.log` | Gives task creation, parser rejection, feedback enqueue, deferred switch, completion ACK, and terminal ordering. |
| Current BackendOS / Extension source | Identifies the strict close rule, parser failure path, task/mission capture, manual stream fallback, and append endpoint behavior. |

The requested alias pairs are retained unchanged. The SHA-256 of
`req-8f453cbb.ndjson` and `gemini_req-8f453cbb.ndjson` is identical:
`4C3EA765399203A8C82DEC4E95028DF04F004F0B68B2A8833705D944307FB33D`.

---

## 3. Timeline (UTC+7)

| Time | Artifact / log | Observed fact |
| --- | --- | --- |
| 11:50:58 | `bridge_debug.log` | BackendOS creates `req-3dbfd612` for the same Gemini tab. |
| 11:51:23 | `req-3dbfd612.ndjson`, log | The output has an attached close followed by prose, so it is detected as an unclosed `search_codebase` block. BackendOS enqueues `grammar-feedback-1bf20c84`. |
| 11:51:37 | `gemini_grammar-feedback-1bf20c84.ndjson`, log | Corrected `search_codebase` block parses; the feedback task receives completion ACK and ends. |
| 11:51:54–11:52:55 | `req-15b9f103`, `req-dcf3dcf5`, `req-0212b28d` | Offline parser replay finds complete, parseable native blocks in each response; the final `req-0212b28d` contains the same five-command `run_commands` shape but with a standalone close. |
| 11:53:03 | `bridge_debug.log` | BackendOS creates task-bound request `req-8f453cbb`. |
| 11:54:23.402 | `req-8f453cbb.ndjson` | The first snapshot contains the duplicated/attached-boundary `run_commands` response. |
| 11:54:23 | `bridge_debug.log` | BackendOS logs `Native grammar error on line 8: expected path=value or a Unicode batch marker`, queues `grammar-feedback-2e0d220b`, and suppresses the rejected block from the client response. |
| 11:54:24 | `bridge_debug.log` | The `req-8f453cbb` source stream is done; the orchestrator switches to `grammar-feedback-2e0d220b`. |
| 11:55:22.193–.194 | `gemini_grammar-feedback-2e0d220b.ndjson` | The correction response is only `I seem to be encountering an error. Can I try something else for you?`; it contains no native tool block and is terminal. |
| 11:55:22 | `bridge_debug.log` | `Stream completion ACK for grammar-feedback-2e0d220b: cleared=True`, followed by `Stream DONE`. |
| 11:55:38.536 | `gemini_1793076938536.ndjson` | A valid-looking five-command `run_commands` snapshot arrives, but the record has `task_id=null`, `mission_id=null`, and no `done` event. This is 16.342 seconds after the feedback task's terminal record. |

---

## 4. Exact Parser Failure

### 4.1 What the task-bound snapshot actually contains

`req-8f453cbb.ndjson` has only one persisted snapshot plus its terminal
`done` record. The snapshot is the authoritative cumulative provider text;
its relevant structure is:

```text
⟶tool run_commands
commands=＠
＋<command 1>
＋<command 2>
＋<command 3>
＋<command 4>
＋<command 5>
－
⟵⟶tool run_commands
commands=＠
＋<command 1>
...
－
⟵
```

The five commands are the same `Get-Content -Raw` reads shown in the image.
They are intentionally abbreviated here because they are not the malformed
part of the payload.

### 4.2 Why line 8 is the reported error

`bridge_core/native_protocol.py` requires a strict standalone close line:

```python
if not in_cdata and (line == close_marker or decorated_close):
    return cursor, cursor + len(raw_line)
```

The line `⟵⟶tool run_commands` is neither a standalone close nor an allowed
decorated close. It also does not begin with the tool opener, so the scanner
continues until the final standalone `⟵`. The first block's body becomes:

```text
 1  commands=＠
 2  ＋<command 1>
 3  ＋<command 2>
 4  ＋<command 3>
 5  ＋<command 4>
 6  ＋<command 5>
 7  －
 8  ⟵⟶tool run_commands
 9  commands=＠
10  ＋<command 1>
...
```

`bridge_core/unicode_grammar.py` accepts `＋...` array items and `－` scope
closes, but any other non-empty line without `=` raises:

```python
raise _grammar_error(line_no, "expected path=value or a Unicode batch marker")
```

That yields the log's error at body line 8. The user-visible feedback says
`parameter=commands; received=bare continuation line` because
`_native_grammar_diagnostic()` deliberately attributes a bare line to the
nearest prior assignment. It does **not** mean that `commands=＠` itself was
invalid.

### 4.3 Why no tool call was sent to the client

In the streaming parser, `parse_grammar_to_json()` is called before the SSE
chunk containing `delta.tool_calls`. On `NativeGrammarError`, the orchestrator
does all of the following instead:

1. logs `Rejected native tool block`;
2. enqueues a task-bound `grammar-feedback-*` continuation;
3. marks the malformed source span processed; and
4. continues without yielding a tool call for that span.

This behavior is visible in
`bridge_core/pipeline/stream_orchestrator.py` around the parse/reject path
(lines 1844–1927). It is why the first `run_commands` block was correctly
prevented from executing: the contract fails closed on malformed framing.

---

## 5. Offline Replay of Every Relevant Native Block

The following replay used the repository's active Unicode Frame profile,
`iter_native_tool_blocks()`, and `parse_grammar_to_json()` directly against
the persisted NDJSON deltas. It performed no network calls and wrote no
runtime state.

| Stream | Native-block replay result |
| --- | --- |
| `gemini_req-3dbfd612` | No complete block; `search_codebase` is detected as unclosed because its close has trailing prose. |
| `gemini_grammar-feedback-1bf20c84` | `search_codebase` parses to its three query strings. |
| `gemini_req-15b9f103` | Both `run_commands` and object-array `read_files` blocks parse. |
| `gemini_req-dcf3dcf5` | One `run_commands` block parses. |
| `gemini_req-0212b28d` | One five-item `run_commands` block parses. |
| `gemini_req-8f453cbb` | One scanner-visible `run_commands` block is found, but parsing fails exactly on body line 8 (`⟵⟶tool run_commands`). |
| `gemini_grammar-feedback-2e0d220b` | No native tool block; it is plain error prose. |
| `gemini_1793076938536` | One five-item `run_commands` block parses successfully. |

The replayed final arguments are structurally equivalent to:

```json
{
  "commands": [
    "Get-Content -Raw manifest.json",
    "Get-Content -Raw popup.js",
    "Get-Content -Raw background.js",
    "Get-Content -Raw devtools.js",
    "Get-Content -Raw devtools_panel.js"
  ]
}
```

This proves the final standalone syntax itself was not the parser failure.
It does **not** prove that this call was eligible for execution, because its
stream had already lost task ownership.

---

## 6. Why the Later Valid Snapshot Cannot Reach the Client

### 6.1 The persisted wire record has no task correlation

The sole record in `gemini_1793076938536.ndjson` has:

```json
{
  "stream_id": "gemini_1793076938536",
  "tab_id": 1048899209,
  "task_id": null,
  "mission_id": null,
  "kind": "snapshot"
}
```

There is no `req-*` stream alias, continuation job, or terminal `done` record
for this snapshot. By contrast, task-bound provider snapshots carry the
current `task_id` and are mirrored into both `req-*` and `gemini_req-*` files.

### 6.2 The Extension has an explicit unbound/manual-stream path

The Gemini bridge captures its `stream_id`, `mission_id`, and `task_id` at
generation start only if the session is task-bound
(`providers/gemini/gemini-sniffer-bridge.js`, lines 44–65). Its partial-output
path otherwise forwards undefined IDs. The shared stream bridge then does:

```javascript
stream_id: payload?.stream_id || session.getActiveStreamId(payload?.stream_id),
mission_id: payload?.mission_id ?? session.getMissionId(),
task_id: payload?.task_id ?? session.getTaskId(),
```

For an unbound session, `getActiveStreamId()` intentionally creates a manual
provider ID such as `gemini_<timestamp>`, while `getMissionId()` and
`getTaskId()` remain null (`providers/runtime/swarm-worker-session.js`, lines
95–126). The observed `gemini_1793076938536` name and empty IDs exactly match
that path.

### 6.3 The Backend accepts a manual stream but cannot relay it as a task

`SwarmStreamAppendRequest` makes `task_id` and `mission_id` optional
(`api/models.py`, lines 593–609). In `/v1/swarm/streams/append`, the task
stream is authoritative only when `req.task_id` is non-empty:

```python
task_stream_id = req.task_id if req.task_id and req.task_id != req.stream_id else None
if task_stream_id and append_stream_log(task_stream_id, entry) is False:
    return {"status": "ignored", "reason": "task_stream_terminal_or_duplicate"}
append_stream_log(req.stream_id, entry)
```

Thus the endpoint faithfully persists this unbound snapshot, but it has no
job ID for `StreamOrchestrator.generate_sse()` to poll. It is a diagnostic or
manual-provider stream, not a response belonging to an open client request.

Had the late snapshot carried `task_id=grammar-feedback-2e0d220b`, the
terminal guard would instead reject it because that task stream had already
persisted `done`. It cannot reopen the completed SSE after the fact.

---

## 7. Root Cause and Boundaries

### VERIFIED root cause

The provider emitted a malformed task-bound native response by joining a close
marker and the next opener on one line. This violates the declared Unicode
Frame boundary contract. BackendOS rejected the malformed aggregate before
execution, generated a bounded grammar-feedback continuation, and did not
receive a corrected native call while that continuation remained task-bound.

The later valid-looking snapshot was an unbound manual stream after the
feedback task had ended, so it could not become a client tool call.

### NOT VERIFIED from the supplied artifacts

- Whether the unbound snapshot came from a separate Gemini generation,
  delayed DOM/network observation of the correction generation, or a browser
  UI retry cannot be determined without the Extension console trace carrying
  `generation_id`, `STREAM_SYNC forward`, and task/mission fields.
- The artifacts do not show an HTTP response for the unbound
  `/v1/swarm/streams/append` call. The persisted record proves it was accepted
  into that manual stream, but not the precise Extension-side event sequence.
- No live remediation or browser E2E replay was run. This document makes no
  claim that a future native call will be delivered.

---

## 8. Safe Follow-Up, If a Fix Is Authorized

Do not normalize `⟵⟶tool` into two executable blocks as an opportunistic
parser shortcut. The present standalone-close rule is a deliberate safety
boundary; splitting malformed provider text would change the protocol and
could execute text that the current parser correctly rejects.

Before changing behavior, choose and test one explicit contract:

1. **Provider repair only:** retain strict parsing; improve the prompt/feedback
   so Gemini emits exactly one standalone `⟵` and no repeated block. Capture a
   corrected `grammar-feedback-*` stream while it is task-bound.
2. **Protocol-level recovery:** specify exactly when an attached
   close/open pair is recoverable, preserve provenance, and add a regression
   sequence covering `snapshot with attached boundary -> recovery decision ->
   client-visible tool_calls`.
3. **Unbound-stream observability:** retain manual streams, but log a bounded
   warning that includes the provider stream ID and explicitly says no active
   task can consume it. Do not attach it to the last completed task.

The minimum live evidence for any chosen fix is:

```text
task-bound Gemini REQUEST_START
  -> STREAM_SYNC snapshot(task_id=<current job>)
  -> parser accepts exactly one native block
  -> OpenAI SSE delta.tool_calls is observed by the client
  -> client tool result produces the next task-bound request
  -> terminal done/ACK and session cleanup are recorded
```

---

## 9. Verification Accounting

| Acceptance criterion | Status | Evidence |
| --- | --- | --- |
| Trace each supplied stream/alias and establish their relationship | `VERIFIED` | NDJSON field inspection and identical alias-file SHA-256 values. |
| Identify why `req-8f453cbb` was not emitted as a client tool call | `VERIFIED` | Exact persisted `⟵⟶tool` body line 8, parser replay, runtime rejection/feedback logs, and parse-before-relay source path. |
| Determine whether the final visible five-command syntax is itself invalid | `VERIFIED` | Offline replay parses it to one `commands` array with five strings. |
| Identify why the final valid-looking record did not reach the client | `VERIFIED` | Null task/mission IDs, post-terminal timestamp ordering, Extension manual-stream path, and optional-ID append contract. |
| Identify the originating browser event that dropped task ownership | `NOT VERIFIED` | Requires Extension console/network events absent from supplied artifacts. |
| Prove a remediation in a live Gemini browser session | `NOT RUN` | No production code changed and no live browser replay was authorized or performed. |
