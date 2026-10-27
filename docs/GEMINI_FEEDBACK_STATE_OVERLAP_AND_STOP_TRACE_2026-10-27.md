# Incident Trace: Gemini Grammar-Feedback State Overlap and Apparent Self-Stop

- **Status:** `VERIFIED` for backend ordering, cumulative provider payloads, and the Extension race capable of overlapping injections and clicking a dynamic Send/Stop control. The exact browser event that produced Gemini's “You stopped this response” banner is `NOT VERIFIED` without an Extension console trace.
- **Date:** 2026-10-27 (UTC+7)
- **Affected tab:** `1048899209` (`provider=gemini`)
- **Related incident:** [Gemini unbound native tool call trace](GEMINI_UNBOUND_NATIVE_TOOL_CALL_TRACE_2026-10-27.md)

---

## 1. Conclusion

The screenshot is consistent with a real client-side lifecycle race, but it does not show a backend queue dispatching two tasks concurrently.

The verified sequence is:

1. BackendOS claims one FIFO task at a time for the tab and stores one `current_task_payload`.
2. Each malformed response queues one next `grammar-feedback-*` task only after the preceding stream terminal event.
3. Grammar feedback has `submit_enabled=false`. Its content runtime sends `STREAM_SYNC(done)` and `HARVEST` without awaiting either operation.
4. The background's muted-HARVEST branch immediately sets `busy=false`, while the `STREAM_SYNC(done)` branch is still asynchronous and Gemini's DOM can still be transitioning from generation to an idle composer.
5. The 500 ms poll can claim/inject the next feedback task; feedback is allowed to bypass normal client pacing.
6. Every Gemini injection starts an independent async IIFE. There is no per-tab injection queue, generation lease, cancellation token, or mutex.
7. `clickSend()` clicks a cached button object and does not revalidate just before the click that it is still Send rather than the same live Gemini button after it has become Stop.

```text
feedback A gets a provider terminal event
  -> content runtime fire-and-forgets STREAM_SYNC(done)
  -> content runtime fire-and-forgets HARVEST and clears its local task
  -> muted HARVEST handler sets background busy=false
  -> 500 ms poll claims feedback B and acknowledges INJECT_PROMPT early
  -> independent injector(s) race Gemini's DOM transition
  -> cached Send node can become Stop after the busy check
  -> generic button.click() can stop the response
```

No active source file intentionally invokes a Stop button. The dangerous path is a generic cached-button `.click()` in a time-of-check/time-of-use window.

Separately, malformed feedback creates a self-repeating loop: every new provider snapshot through `grammar-feedback-f3c0f79b` contains the complete previous snapshot as a prefix, then appends another attempted `run_commands` block. BackendOS did not concatenate one feedback stream into another.

---

## 2. Screenshot Limits

The screenshot establishes that Gemini received repeated native-block feedback messages and displays its Vietnamese stopped-response divider (`Bạn đã dừng câu trả lời này`) between feedback and a later raw tool block.

It does not identify the actor that requested Stop. The supplied artifacts do not include browser-console events with the click target, its `aria-label`, class, generation ID, or the `STREAM_SYNC forward` payload at the relevant time. This document therefore does not state that this exact Stop event was proven to be an Extension click.

The source and stream trace do prove that the Extension has an automatic path capable of causing it during the observed feedback cycle.

---

## 3. Backend Queue Is Sequential

`SwarmEngine._claim_pending_task()` takes the engine lock, pops only the FIFO head, and stores that one task as `tabs[tab_id].current_task_payload` before returning it. This rules out two server-side task claims for this tab in one atomic operation.

The following table was produced from persisted NDJSON timestamps and replayed with the active `unicode_frame_v1` parser.

| Task stream | First snapshot (UTC+7) | Terminal `done` (UTC+7) | Begins after prior task `done`? | Parse result |
| --- | --- | --- | --- | --- |
| `req-fd4ff442` | 12:00:14.634 | 12:00:15.639 | n/a | Unclosed `run_commands` |
| `grammar-feedback-6c1a4083` | 12:00:25.182 | 12:00:26.190 | Yes | Unclosed `run_commands` |
| `grammar-feedback-98a3c41f` | 12:00:59.049 | 12:01:00.056 | Yes | Unclosed `run_commands` |
| `grammar-feedback-684c26da` | 12:01:54.324 | 12:01:55.333 | Yes | Unclosed `run_commands` |
| `grammar-feedback-f3c0f79b` | 12:02:35.247 | 12:02:35.247 | Yes | Unclosed `run_commands` |
| `grammar-feedback-b836e635` | 12:02:43.848 | 12:02:43.848 | Yes | One valid `run_commands` block |

`bridge_debug.log` matches this order: each cycle is `detect unclosed -> enqueue one feedback continuation -> source done -> deferred switch`. For example, the server queues `grammar-feedback-684c26da` only when it has processed `grammar-feedback-98a3c41f` as terminal/unclosed.

**Conclusion:** the overlap boundary is not two simultaneous backend jobs. It is the gap between a logically terminal backend stream and a Gemini page that is actually safe for a new prompt submission.

---

## 4. Cumulative Provider Text Is Upstream of BackendOS Storage

The feedback chain uses distinct provider stream IDs:

```text
gemini_req-fd4ff442
gemini_grammar-feedback-6c1a4083
gemini_grammar-feedback-98a3c41f
gemini_grammar-feedback-684c26da
gemini_grammar-feedback-f3c0f79b
```

Each has one `snapshot` plus one `done`. The first snapshot has these exact prefix relationships:

| New stream | Snapshot characters | Starts with immediately previous task snapshot? |
| --- | ---: | --- |
| `req-fd4ff442` | 168 | n/a |
| `grammar-feedback-6c1a4083` | 319 | Yes |
| `grammar-feedback-98a3c41f` | 489 | Yes |
| `grammar-feedback-684c26da` | 670 | Yes |
| `grammar-feedback-f3c0f79b` | 916 | Yes |
| `grammar-feedback-b836e635` | 246 | No; first clean replacement block |

This explains the progressively duplicated raw calls in Gemini. The first `⟶tool run_commands` remains unclosed; a later opener or attached `⟵⟶tool` falls into the same malformed body, so the parser detects the first unclosed block and queues another correction.

`/v1/swarm/streams/append` does not read a prior task stream and prefix it into a new stream ID. The cumulative text arrives in the first snapshot of each new provider stream, so it is upstream of BackendOS storage: Gemini itself, the Gemini sniffer aggregation, or their interaction. The supplied artifacts do not distinguish those upstream origins.

---

## 5. Verified Extension Dispatch Race

### 5.1 `done` and muted HARVEST have no completion fence

`providers/runtime/swarm-worker-stream.js` handles a Gemini completion by sending `STREAM_SYNC(done)` and then calling `sendHarvest(text)`.

`providers/runtime/swarm-worker-messaging.js` implements both sends as:

```javascript
chrome.runtime.sendMessage(payload);
return { sent: true };
```

It does not await a response. `sendHarvest()` also calls `session.clearTask()` immediately after issuing HARVEST.

Background message handling starts independent asynchronous branches:

```javascript
submitHarvest(...).then(sendResponse);       // HARVEST
forwardStreamSync(...).then(sendResponse);   // STREAM_SYNC
```

`forwardStreamSync()` awaits an HTTP POST. In contrast, the `submit_enabled=false` HARVEST branch makes no network request and immediately runs:

```javascript
state.busy = false;
state.activeTaskId = null;
```

Every grammar feedback is enqueued with `submit_enabled=false` by `enqueue_native_grammar_feedback()`. Thus it is possible to unlock local dispatch before the stream relay, parser continuation decision, and Gemini UI transition are mutually stable.

### 5.2 The next feedback bypasses the normal wait

The background polling interval is 500 ms. While completion pacing is active, it uses a feedback-only claim endpoint; a feedback task at the FIFO head may bypass normal client pacing. After claim, background sends `INJECT_PROMPT` but does not wait for the Gemini DOM injection/send operation to finish.

The server claim itself is correct and atomic. It has no acknowledgement that the Gemini Send/Stop control is idle, stable, and owned by the new task.

### 5.3 Gemini injection is not serialized

The Gemini injector returns success immediately after it launches:

```javascript
(async () => {
    const ready = await waitForGeminiReady();
    if (ready) await ready.injectAndSend(text ?? "");
})();
return { success: true };
```

No shared promise, queue, cancellation token, or per-tab lock protects two `INJECT_PROMPT` requests. Two injections can both be live in `waitForGeminiReady()` / `injectAndSend()` if dispatch is reopened before the previous DOM operation settles.

The existing submit-guard tests cover a single injection's canonical click. They do not cover two overlapping `INJECT_PROMPT` calls, DOM ownership, or a Send-to-Stop mutation between a busy check and click.

---

## 6. Automatic Stop Is Possible Without a `stopButton.click()` Call

No active Gemini source file contains an explicit `stopButton.click()` or equivalent Stop dispatch. The risk is instead this source sequence:

1. `findElements()` caches `this.elements.sendButton`.
2. `refreshLiveElements()` refreshes only when the element is detached, not when a connected Gemini button changes semantic role.
3. `injectAndSend()` checks `isGenerating()` and later calls `clickSend()`.
4. `clickSend()` executes `this.elements.sendButton.click()` without a final Send-label / non-`.stop` precondition.

The same module explicitly recognizes that the live control can become Stop:

```javascript
const stopButton = hasVisibleMatch('button[aria-label*="Ngừng"]');
const stopButtonEn = hasVisibleMatch('button[aria-label*="Stop"]');
this.elements.sendButton.classList.contains('stop')
```

The busy result is a time-of-check; the generic cached `.click()` is a later time-of-use. A connected button can become Stop after the check. Independent injectors widen that window because each can observe a transient non-busy state before either observes the other caller's Send action.

This is the verified source-level mechanism capable of producing the apparent self-stop. The exact screenshot click remains `NOT VERIFIED` without a recorded target `aria-label`/class and generation ID.

---

## 7. Root Cause Statement

### VERIFIED

The lifecycle is linearized at the wrong boundary. For muted feedback, the Extension releases task ownership when it locally dispatches HARVEST, rather than only after all of the following are true:

```text
terminal stream accepted
AND corrective continuation decision known
AND Gemini generation ended
AND Gemini composer/Send control is verified idle and stable
AND no earlier injector remains in flight
```

At the same time, the Gemini content runtime allows concurrent injector flows and trusts a cached dynamic Send/Stop element. The repeated cumulative malformed feedback snapshots create repeated opportunities to enter this race.

### NOT VERIFIED

- Whether the stopped answer in the screenshot came from this cached-button race, a manual user Stop click, or Gemini provider behavior.
- Whether the cumulative prefixes originated in Gemini's response itself or a missed/reset boundary in the sniffer aggregator.
- The exact completion ordering of the two Chrome runtime messages for any individual feedback turn.

---

## 8. Required Evidence and Safe Fix Direction

Capture one sanitized live timeline with:

```text
task_id, mission_id, generation_id
INJECT_PROMPT received / injector start / injector finish
Send target aria-label + class immediately before click
Stop visibility/class on every busy transition
STREAM_SYNC(kind=snapshot|done) dispatch and HTTP result
HARVEST dispatch and muted-unlock time
background busy / activeTaskId before and after each message
pending-task claim time and next task_id
```

The decisive proof is a click whose target is already `aria-label~="Stop|Ngừng"` or has `.stop`.

The source fix below does not silently split malformed `⟵⟶tool` into executable tool calls. It adds a narrow terminal-relay handshake, a per-tab Gemini injection queue, and a live Send-control revalidation immediately before click.

```text
feedback A done -> delayed Gemini DOM idle -> feedback B
-> exactly one injector / exactly one Send click / zero Stop clicks
```

---

## 9. Verification Accounting

| Acceptance criterion | Status | Evidence |
| --- | --- | --- |
| Determine whether BackendOS claims two simultaneous tasks | `VERIFIED` | Locked FIFO claim source and each snapshot begins after the preceding task's persisted `done`. |
| Trace the repeated malformed feedback sequence | `VERIFIED` | Six streams, parser replay, log continuation IDs, and prefix-growth measurements. |
| Identify where cumulative text enters the pipeline | `VERIFIED` | It exists in each new stream's first snapshot; BackendOS stream storage does not prefix another task stream. |
| Identify a source-level injection-overlap route | `VERIFIED` | Fire-and-forget completion messages, immediate muted unlock, 500 ms polling/feedback bypass, and no injection mutex. |
| Identify a source-level automatic Stop-click route | `VERIFIED` | Cached dynamic control, TOCTOU busy check, generic `.click()`, and explicit `.stop`/Stop recognition. |
| Prove the screenshot's exact Stop was made by Extension code | `NOT VERIFIED` | No click-target or generation console evidence is available. |
| Validate a live remediation | `NOT RUN` | Source fix has focused local coverage; no browser reload or live Gemini replay was executed. |

---

## 10. Source Fix Applied After This Trace

The minimal fix changes only the Extension boundary that owns the race:

1. `background.js` no longer releases a `submit_enabled=false` feedback task when muted HARVEST arrives alone. It records that HARVEST and releases only after the matching `STREAM_SYNC(done)` relay has succeeded for the same `task_id`. The inverse ordering is supported too: if the terminal relay arrives first, the later matching muted HARVEST releases the task. A stale terminal ID cannot release a newer task.
2. `providers/gemini/gemini-injector.js` now uses one promise tail per content-script instance, serializing Gemini prompt injections in one tab without cross-tab global state.
3. `gemini-dom-module.js` re-queries the live submit control for every click; it refuses a button with a Stop label, `.stop`, or `.stop-icon`, and it does not emit the Enter fallback while Gemini is generating.

Focused local verification after the source change:

| Check | Result |
| --- | --- |
| New lifecycle/Stop regression suite | `4 passed` |
| Existing Gemini submit guard | `17 passed` |
| Gemini generation correlation | `7 passed` |
| Gemini temporary-chat bootstrap | `4 passed` |
| Gemini stream framing | `4 passed` |
| Provider injection order / Client contract / provision stream capability | `1 + 1 + 1 passed` |
| Background simulation, including both muted-HARVEST/terminal-relay orders and stale terminal | `117 passed` |
| JavaScript syntax and diff whitespace checks | `PASS` |

`NOT VERIFIED`: live Gemini browser E2E after reload. The trace's historical Stop event remains un-attributed; this patch prevents the identified Extension route rather than claiming retrospective proof of that click.
