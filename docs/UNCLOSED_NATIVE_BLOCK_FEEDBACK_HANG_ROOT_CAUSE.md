# Root Cause Analysis: Client Freeze Following Unclosed Native Block System Note Feedback

- **Status**: VERIFIED
- **Date**: 2026-10-25
- **Investigated Stream ID**: `deepseek_55bb0bfa-bf23-4b65-a00b-23977db60672_1792869501966`
- **Related Stream Files**:
  - `req-46c05170.ndjson` (Turn 1 response containing plaintext titled with `⟶#`)
  - `deepseek_55bb0bfa-bf23-4b65-a00b-23977db60672_1792869501966.ndjson` (Unsolicited generation answering the injected System Note)
- **Affected Components**:
  - `bridge_core/pipeline/stream_orchestrator.py`
  - `bridge_core/native_protocol.py`
  - `swarm_engine.py`
  - Chrome Extension `background.js`
  - Chrome Extension `providers/runtime/swarm-worker-session.js`
  - Chrome Extension `providers/runtime/swarm-worker-messaging.js`

---

## 1. Executive Summary

When DeepSeek generated a normal plaintext response beginning with `⟶# Plaintext Response (No Tools)` (turn `req-46c05170`), the user client (DeepSeek Harness / DSH Web UI) hung indefinitely on the subsequent turn (`req-2a764d07`).

The freeze is caused by a **4-stage cascading failure**:
1. **False-Positive Block Detection**: `has_unclosed_native_block()` in `native_protocol.py` matched `⟶#` as `example_open`, then required a matching `⟵` close line. Plain text has no `⟵`, causing it to falsely declare an unclosed native block.
2. **Out-of-Band System Injection**: `stream_orchestrator.py` called `engine.queue_injection()` directly without a `task_id` or `mission_id`, while simultaneously finishing the client SSE stream (`req-46c05170`) with `data: [DONE]`. This placed an orphaned prompt injection into the worker tab.
3. **Chrome Extension Deadlock (The Root Cause of the Freeze)**:
   - Tab 1048895939 (`backend-os-browser`, worker role) fetched the injection from `/v1/swarm/pending_tasks`.
   - In `background.js`, `state.busy = true` was set, but `state.activeTaskId = null`.
   - The browser generated a response (`deepseek_..._1792869501966.ndjson`), but content script `canHarvest()` returned `false` because `currentMissionId` and `currentTaskId` were both null.
   - Harvest was never sent, `reconcileBusyTask()` skipped because `activeTaskId` was null, `releaseBusyForTerminalStream()` skipped, and no timeout existed.
   - **Tab 1048895939 became permanently locked in `state.busy = true`**.
4. **Subsequent Turn Hang**: On the next turn (`req-2a764d07`), BackendOS assigned the request to Tab 1048895939 and placed it into `pending_injections`. Because the Extension polling loop was blocked by `state.busy = true`, the task was never fetched. BackendOS polled status `queued`, kept the SSE stream open to DSH, and DSH remained frozen waiting for tokens until the 120-second timeout.

---

## 2. Evidence & Timeline Reconstruction

### 2.1 Chronological Trace from Logs & Streams

| Time (UTC+7) | Entity | Event / Evidence |
|---|---|---|
| **02:18:03** | BackendOS | Receives client request `req-46c05170` from DSH. Assigns to Tab `1048895939`. |
| **02:18:05** | DeepSeek | Starts streaming output in `.gpt-agent\swarm\streams\req-46c05170.ndjson`. Line 1 delta: `⟶# Plaintext Response (No Tools)\nChào bạn!...`. |
| **02:18:20** | BackendOS | Stream finishes: `Stream completion ACK for req-46c05170: cleared=True`. |
| **02:18:20** | BackendOS | `has_unclosed_native_block()` returns `True`. Log: `[Bridge] Detected an unclosed native ::: block; ... queueing system note for Tab 1048895939.` |
| **02:18:20** | BackendOS | `engine.queue_injection(feedback_tab_id, "(System Note: ...)")` is called. |
| **02:18:20** | BackendOS | `req-46c05170` SSE stream yields `data: [DONE]` and terminates. DSH renders turn 1 text. |
| **02:18:21** | Extension / Web | Tab `1048895939` polls `/pending_tasks`, gets the System Note injection (`task_id: null`). Sets `state.busy = true`, `state.activeTaskId = null`. Injects prompt into DeepSeek. |
| **02:18:21 - 02:18:24** | DeepSeek | DeepSeek generates stream `deepseek_55bb0bfa-bf23-4b65-a00b-23977db60672_1792869501966.ndjson` answering the System Note: *"Mình không mở tool block nào ở lượt trước — toàn bộ nội dung là text thuần. Có thể bộ parse nhầm..."* |
| **02:18:24** | Extension | Stream finishes in browser. Content script calls `sendHarvest()`, but `session.canHarvest()` returns `false` (`taskId` is null). **HARVEST IS NEVER SENT. `state.busy` REMAINS TRUE FOREVER.** |
| **02:19:02** | DSH / BackendOS | User sends next turn from DSH (`req-2a764d07`). BackendOS assigns to Tab `1048895939`, pushes payload to Swarm Backend (`pending_injections`). Opens SSE response to DSH. |
| **02:19:03 - 02:21:03** | BackendOS / DSH | BackendOS polls `/swarm/jobs/status?job_id=req-2a764d07` -> returns `{"status": "queued"}` because Extension never picked it up. BackendOS holds connection. DSH spinner displays `"Deep thinking for ~m 22s"`. |
| **02:21:03** | BackendOS | 120s timeout fires: `[Bridge] Job req-2a764d07: Stream made no progress before the worker became available`. Quarantines Tab `1048895939`. Connection aborts. |

---

## 3. Detailed Root Cause Breakdown

### Stage 1: The False Positive in `native_protocol.py`

In `bridge_core/native_protocol.py` (lines 763–798):
```python
def has_unclosed_native_block(
    text: str, valid_tool_names=None, *, profile=None
) -> bool:
    cursor = 0
    while cursor < len(text):
        tool_open = _native_tool_open_pattern(profile).search(text, cursor)
        checkpoint_open = _native_checkpoint_open_pattern(profile).search(text, cursor)
        example_open = _native_example_open_pattern(profile).search(text, cursor)
        candidates = [
            match for match in (tool_open, checkpoint_open, example_open) if match
        ]
        ...
        opener = min(candidates, key=lambda match: match.start())
        if opener is example_open:
            close = _find_example_close_line(text, opener.end(), profile)
        else:
            close = _find_close_line(text, opener.end(), profile)
        if close is None:
            return True
        cursor = close[1]
```

- When the model used `⟶# Plaintext Response (No Tools)` as a markdown heading, `_native_example_open_pattern` matched `⟶#`.
- `_find_example_close_line` scans forward looking for `_tool_close_marker(profile)` (`\n⟵`).
- Because this was pure conversational text, no `⟵` was ever output.
- `close is None` evaluates to `True`, so `has_unclosed_native_block()` returned `True`.

**Design Contradiction**: The system note text says:
> *"If this was meant to be an example in text, use `⟶# <tool_name>` instead."*

This implies `⟶#` is an escape hatch for plaintext examples, yet the parser requires `⟶#` to be closed with `⟵` or it treats it as an invalid block!

---

### Stage 2: Legacy Out-of-Band `engine.queue_injection`

In `bridge_core/pipeline/stream_orchestrator.py` (lines 2957–2989):
```python
if use_native_grammar and has_unclosed_native_block(
    clean_buf_for_parity,
    valid_tool_names,
    profile=native_grammar_profile,
):
    log_to_file(...)
    try:
        from swarm_engine import swarm_engine as engine
        engine.queue_injection(
            feedback_tab_id,
            f"(System Note: You opened a native block (`{native_tool_open_marker} <name>` or `{native_checkpoint_open_marker}`) without a standalone closing line (`{native_tool_close_marker}`). If this was meant to be an example in text, use `{native_example_open_marker} <tool_name>` instead.)"
        )
    except Exception as e:
        log_to_file(f"[Bridge] Failed to queue global parity note: {e}")

finished_job_ids.add(job_id)
chunk = { ... "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}] }
yield f"data: {json.dumps(chunk)}\n\n"
yield "data: [DONE]\n\n"
asyncio.create_task(cleanup_job(job_id))
return
```

Unlike modern grammar feedback (`enqueue_native_grammar_feedback()`, line 947), which issues an in-band continuation via `/swarm/external/enqueue` with a registered `client_job_id` and switches the active stream, line 2970 is an obsolete pattern:
- It calls `engine.queue_injection(tab_id, prompt)` directly.
- In `swarm_engine.py:841`, `_queue_injection_no_lock()` receives `mission_id=None` and `task_id=None`.
- It closes the client stream immediately (`data: [DONE]`), severing the client from whatever the LLM does next.

---

### Stage 3: Chrome Extension Deadlock (The Direct Hang Cause)

In `Chrome_Extension/background.js`:

#### A. Setting `state.busy = true` with `activeTaskId = null`
Lines 1549–1554:
```javascript
if (!isHub) {
    state.busy = true;
    state.activeTaskId = data.task_id || null; // <--- null!
    if (state.busyTimeout) clearTimeout(state.busyTimeout);
    state.busyTimeout = null;
    state.lastTaskStatusCheckTs = 0;
}
```
For worker tabs (`role === 'backend-os-browser'`), any prompt received sets `busy = true`. Since `data.task_id` is `null`, `state.activeTaskId` becomes `null`.

#### B. Content Script Refuses to Send HARVEST
In `providers/runtime/swarm-worker-messaging.js` (lines 25–31):
```javascript
function sendHarvest(text) {
    if (!session.canHarvest()) {
        return {
            sent: false,
            reason: "not_task_bound_or_already_harvested"
        };
    }
    ...
    sendRuntimeMessage({ action: "HARVEST", ... });
}
```
In `providers/runtime/swarm-worker-session.js` (lines 87–89):
```javascript
function canHarvest() {
    return !!currentMissionId && !!currentTaskId && !streamHarvested;
}
```
Since both `currentMissionId` and `currentTaskId` were null, `canHarvest()` returned `false`. **The HARVEST message was dropped.**

#### C. `reconcileBusyTask` Fails to Unlock
In `background.js` (lines 1351–1354):
```javascript
async function reconcileBusyTask(tabId, state, now = Date.now()) {
    if (!state?.busy || !state.activeTaskId || !GLOBAL_TOKEN) {
        return { checked: false, reason: 'not_task_bound' };
    }
```
Because `state.activeTaskId` is null, `reconcileBusyTask` immediately returns `'not_task_bound'` without checking the server or clearing `state.busy`.

#### D. Polling Loop Permanently Blocked
In `background.js` (lines 1421–1424):
```javascript
if (state.busy) {
    await reconcileBusyTask(tabId, state);
    return; // <--- Exits before calling /pending_tasks!
}
```
Because `state.busy` is never reset to `false`, the worker tab stops polling `/v1/swarm/pending_tasks` forever.

---

### Stage 4: Client Turn 2 Freeze

1. When the user sends the next query in DSH (`req-2a764d07`), BackendOS routes it to Tab `1048895939`.
2. BackendOS enqueues the job into `pending_injections[1048895939]`.
3. BackendOS initiates an SSE connection to DSH.
4. Tab `1048895939` never polls `/pending_tasks` due to `state.busy === true`.
5. `stream_orchestrator.py` polls `/swarm/jobs/status?job_id=req-2a764d07`. The job is found in `pending_injections`, so `/swarm/jobs/status` returns:
   ```json
   { "status": "queued" }
   ```
6. Because `"queued"` is considered an active state, BackendOS waits:
   `[Bridge] Job req-2a764d07: swarm status=queued; keeping the assigned worker alive while its stream is being created.`
7. DSH receives no SSE tokens and displays a perpetual spinner: `"Deep thinking for ~m 22s"`.
8. After 120 seconds, BackendOS times out with:
   `[Bridge] Job req-2a764d07: Stream made no progress before the worker became available`
   and quarantines the tab.

---

## 4. Architectural Remediation Plan

To resolve this issue completely and prevent regressions, three distinct fixes are required:

### Fix 1: Align `has_unclosed_native_block` with the Active Specification
- An example marker (`⟶#` or `:::#`) in text must either:
  1. Not trigger an unclosed block error if it has no closing marker and no valid tool signature inside, OR
  2. Only trigger if it immediately encloses an unclosed tool call declaration.
- Do not falsely flag standard conversational headers or prose starting with `⟶#`.

### Fix 2: Remove or Deprecate Out-of-Band `queue_injection` in `stream_orchestrator.py`
- Line 2970 in `stream_orchestrator.py` should NOT inject raw prompts into worker tabs out-of-band after terminating the client turn.
- If a turn has an unclosed block, it should either:
  - Be handled by `enqueue_native_grammar_feedback()` in-band as a continuation (so the client stream stays attached), OR
  - Deliver the parity note in the next turn's system/developer instruction projection rather than injecting it behind the client's back.

### Fix 3: Chrome Extension Defense-in-Depth for Unbound Tasks
- In `Chrome_Extension/background.js`:
  1. If `data.task_id` is null / absent on a worker tab:
     - Either do not set `state.busy = true`, OR
     - If `busy` is set, attach a bounded fallback timer (e.g. 15s) so an orphaned injection cannot lock the worker forever.
  2. In `providers/runtime/swarm-worker-messaging.js`:
     - If an injection with `!isTaskBoundContext()` completes generation, send an `UNLOCK` or clear `busy` so the tab is restored to the idle pool.
