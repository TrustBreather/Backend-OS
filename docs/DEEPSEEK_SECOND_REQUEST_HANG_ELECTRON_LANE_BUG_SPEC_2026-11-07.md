# Bug Spec — DeepSeek: Request 1 Submits, Request 2 Hangs / Fails in the Electron Lane

- **Date:** 2026-11-07
- **Status:** Root cause traced at source level. Live repro instrumentation **NOT YET CAPTURED**.
- **Lane:** `electron_provider_mode=electron` (Electron managed provider host, port 3220)
- **Provider:** `deepseek` (web UI, DOM-driven)
- **Error surface:** `continuation_failed` with `continuation_reason=electron_submit_ambiguous`, `continuation_status=502`, `provider_accepted=false`
- **Repos:** BackendOS `backend-os-kernel-integrated`; Electron host `tools/BackendOS_Contract_Parts/external_electron`

---

## 0. TL;DR (VI)

Triệu chứng: request đầu tiên gửi qua LLM bình thường, nhưng request thứ hai bị "treo" ở Electron lane và cuối cùng chốt bằng `electron_submit_ambiguous` (502) — **không có một snapshot nào** từ provider.

Nguyên nhân gốc nằm ở **hợp đồng "submit xong coi như thành công"** trong `submitDeepSeek`:

1. `submitDeepSeek` **luôn** trả `success: true`, kể cả khi nút Send vẫn bị disabled và cú click hoàn toàn không có tác dụng. Biến `confirmed` có được tính nhưng **bị caller bỏ qua hoàn toàn** — nó chỉ đổi chuỗi `reason`.
2. Vì vậy `ProviderWorker` không có cách nào phân biệt "đã gửi thật" với "click trượt". Nó mở cửa sổ chờ acceptance 30 giây.
3. Với DeepSeek, **đường acceptance duy nhất** là nút cam "Send failed / Try again later" (`waitForDeepSeekRegenerate`). Không có tín hiệu thay thế (textarea rỗng, nút Stop, provider stream). Nếu prompt chưa từng được gửi → không có nút cam → poll luôn `false` → hết 30s → `electron_submit_ambiguous`.
4. Nếu người dùng đặt **Retry window = 0 (OFF)**, `pollSubmissionAcceptance` return `false` ngay lập tức (`retryWindowMs <= 0`), nên DeepSeek **mất hoàn toàn** khả năng phục hồi acceptance.

Kết quả: lỗi thật là "prompt không được submit", nhưng báo cáo ra lại là một lỗi "ambiguous" mơ hồ, khiến request 2 trông như treo 30 giây.

---

## 1. Symptom (as reported)

> "trace root cause, request 1 thì gửi qua llm được, nhưng req thứ 2 thì bị treo tại electron lane"

Observed shape:

| Turn | Behavior | Provider stream events | Terminal |
| --- | --- | --- | --- |
| Request 1 | Streams tokens normally | many `snapshot` records | `done` |
| Request 2 | No tokens at all; UI stalls ~30s | **zero** | `continuation_failed` / `electron_submit_ambiguous` / 502 |

---

## 2. Evidence

### 2.1 Matching failure artifact (historical)

`.gpt-agent/swarm/streams/req-9c07c99f.ndjson` contains exactly **one** line and nothing else:

```
kind=continuation_failed
continuation_reason=electron_submit_ambiguous
continuation_status=502
provider_accepted=false
stream_id=deepseek-328f1cd2-82b5-4cdf-8453-54185e2d58b8
tab_id=910002   mission_id=ext:6811d0   ts=1793989419.446
```

Two derived facts:

1. **Zero snapshots** → no provider output was ever correlated to this task.
2. **`stream_id` uses the hyphen/uuid form** (`deepseek-<uuid>`), *not* the timestamped provider form (`deepseek_<uuid>_<epoch>`). In `appendDirect()`, `streamId = active.providerStreamId || active.streamId`; therefore `providerStreamId` was **null** for the whole task — i.e. no provider event was ever accepted.

Contrast with a successful request in the same tab (`req-ca16e140`, `tab_id=910002`): 12 `snapshot` records carrying `stream_id=deepseek_f96d816d-…_1793992373563`, then `done`.

### 2.2 Fresh-artifact caveat (important)

Artifact scan of `.gpt-agent/swarm/streams` (newest first) shows **all recent requests completed**:

- `req-ca16e140` 02:12:57 — 12 snapshots → `done`
- `req-5f756694` 02:09:05 — 1 snapshot → `done`
- `req-5e19c8e2` 01:46:38 — 1 snapshot → `done`
- `req-da37c8d7` / `req-464d65dd` / `req-c09c84ee` 01:24:30–01:24:59 — completed

`req-9c07c99f` (ts `1793989419` ≈ 01:24-era of the previous session) is the **only** artifact in the store exhibiting the reported signature. **No post-patch artifact reproduces the hang yet.** This spec therefore documents verified code defects whose behavior matches the one observed artifact, and specifies the instrumentation required to confirm the current runtime path.

### 2.3 Not observable from artifacts

The stream NDJSON only persists `snapshot` / `retrying` / `done` / `continuation_failed`. It does **not** persist `prepared`, `send_activated`, `accepted`, or the submit result object. Therefore artifacts alone cannot tell us whether `submitDeepSeek` returned `deepseek_submit_confirmed` (confirmed=true) or `deepseek_submit_dispatched` (confirmed=false). That distinction is the primary discriminator (see §6) and requires the Electron console trace.
---

## 3. Code path trace (verified line references)

All Electron references are `external_electron/src/…`.

### 3.1 Task start

`provider-worker.js:293 runTask(task)`

- `:309` new `active` initialized with **`acceptEvents: false`** — the page-event ingress gate is closed.
- `:315-316` `acceptedPromise` / `terminalPromise` created.
- `:317-318` lease → `prepared`, emit `prepared`.

### 3.2 Pre-submit prep

`provider-worker.js:351` → `surface.prepareTask(task)` (`provider-surface.js:507`)

- `:510` drains and discards leftover page events from the previous turn.
- `:511-534` DeepSeek branch: snapshots the **current** orange retry buttons into `window.__BACKENDOS_DEEPSEEK_TASK_CONTEXT__.baseline` (a `WeakSet`) plus `taskId` / `startedAt`. This baseline is what later lets `waitForDeepSeekRegenerate` distinguish a *new* failure button from a pre-existing one.

Then `:359-360` stamps `active.submissionStartedAt` and `surface.markSubmissionBoundary(...)` (`provider-surface.js:692`).

DeepSeek uses `submissionMode !== "acceptance_race"`, so control goes to the **`else` branch at `provider-worker.js:429`**.

### 3.3 Submit (the pivot)

`provider-worker.js:430`

```js
const submit = await this.surface.submit(String(task.prompt), task);
```

`provider-surface.js:1030 submit()` dispatches by provider; `:1118-1119` → `submitDeepSeek(prompt, task)`.

### 3.4 `submitDeepSeek` internals (`provider-surface.js:1134`)

| Step | Lines | Behavior | Failure return |
| --- | --- | --- | --- |
| 1 | `1160-1168` | **Settle check**: poll `isDeepSeekGenerating()` up to 4000 ms for the Stop glyph (`M2 4.88C2 3.68009`) to clear | `success:false` / `provider_generating_settle_timeout` |
| 2 | `1170-1176` | Extract in-band `[3RD_PARTY_IMAGE:…]` payloads | — |
| 3 | `1179-1196` | Find composer textarea (`#chat-input` first), poll up to 4000 ms | `success:false` / `deepseek_textarea_not_found` |
| 4 | `1201-1222` | Paste images via synthetic `ClipboardEvent` | — (best effort) |
| 5 | `1224-1242` | **React-safe inject**: `textarea._valueTracker.setValue('')` → `HTMLTextAreaElement.prototype.value` setter → `InputEvent('input', {inputType:'insertText'})` → `Event('change')` | — |
| 6 | `1245-1268` | Locate Send button: circular primary `[role=button].ds-button--primary.ds-button--filled.ds-button--circle` that is **not** a Stop button; fallback to `aria-label*=send`, `button[type=submit]`, `.ds-button--primary`. `isSendDisabled()` checks `disabled`, `hasAttribute('disabled')`, `aria-disabled="true"`, `.ds-button--disabled`, `.ds-icon-button--disabled` | — |
| 7 | `1270-1284` | Wait up to 5000 ms for an **enabled** send button; re-dispatch `Event('input')` after 800 ms if still disabled | — |
| 8 | `1286-1288` | Guard | `success:false` / `deepseek_send_button_not_found` |
| 9 | `1290-1300` | **Click unconditionally**: `pointerdown/mousedown/pointerup/mouseup` + `btn.click()` | — |
| 10 | `1302-1311` | Confirm within 2500 ms: `textarea.value === ''` **or** `isDeepSeekGenerating()` | — |
| 11 | `1313-1330` | If unconfirmed: dispatch `keydown/keypress/keyup` Enter, wait 500 ms, re-check the same two conditions | — |
| 12 | `1332-1336` | **Always** returns success | — |

Step 12 verbatim:

```js
return {
  success: true,
  reason: confirmed ? "deepseek_submit_confirmed" : "deepseek_submit_dispatched",
  confirmed
};
```

### 3.5 Post-submit gate opening

`provider-worker.js:432-443` (non-race branch):

```js
this.emit("event", this.localEvent("send_activated", {...}));
this.lease.transition("send_activated");
if (!submit?.success) {                       // :437
  await this.failActive(submit?.reason || "provider_submit_failed");
  return;
}
active.expectedProviderStreamId = submit.stream_id || null;   // :441
active.acceptEvents = true;                                   // :442
```

Note `:441` reads `submit.stream_id`, which `submitDeepSeek` **never returns** → always `null`.

`:442` is the only place the page-event gate opens for DeepSeek. Until this line, `drainEvents()` (`:279-291`, guard at `:284`) and `handleProviderEvent()` (`:755-759`) both early-return.

### 3.6 Acceptance wait

`provider-worker.js:445`

```js
const accepted = active.accepted || await this.waitForAcceptanceSignal(active);
```

`waitForAcceptanceSignal` (`:478-532`):

- `:480` `timeoutMs = this.providerAcceptedTimeoutMs()`
- `:481` `pollIntervalMs = 1500`
- `:482` `deadline = Date.now() + timeoutMs`
- `:485` races the real `acceptedPromise` (resolved only by `accept()` at `:660`)
- `:497` each tick calls `workerAdapter.pollSubmissionAcceptance(this, active)`
- `:506` on deadline, one last `recoverSubmitTimeout(...)` attempt
- `:513` then `resolve(false)`

`providerAcceptedTimeoutMs()` (`:546-551`) resolves `workerAdapter.acceptedTimeoutConfigKey` → `deepseekAcceptedTimeoutMs` (`deepseek-worker-strategy.js:190`), default **30000 ms** (`config.js:401-404`).

So the acceptance window is ~30 s at a 1500 ms cadence (≈20 polls).

### 3.7 The only DeepSeek acceptance/recovery hook

`deepseek-worker-strategy.js:174-186`

```js
async function pollSubmissionAcceptance(worker, active) {
  if (worker.active !== active || active.terminal || active.deepSeekRetryPending) return false;
  const retryWindowMs = Number(worker.config.deepseekRetryWindowMs);
  if (Number.isFinite(retryWindowMs) && retryWindowMs <= 0) return false;   // :176-177

  const observed = await worker.surface.waitForDeepSeekRegenerate?.({ timeoutMs: 300 });
  if (observed?.success) { await beginRetry(worker, null, "regenerate"); return true; }
  return false;
}
```

Registered at `:191-192` as both `pollSubmissionAcceptance` **and** `recoverSubmitTimeout`.

`waitForDeepSeekRegenerate` (`provider-surface.js:636-690`) matches only:

- `div.ds-button--warning svg path[d^="M1.272 6.21348"]`
- `.ds-button--warning` buttons
- buttons whose label is exactly `retry|regenerate|try again|thử lại`
- leaf nodes whose text matches `send failed|thử lại sau|try again later`

…and rejects any candidate present in the `prepareTask` baseline `WeakSet` (`:673-674`).

This probe is **the sole** acceptance evidence available for DeepSeek before a provider stream arrives.

### 3.8 Provider stream acceptance (the normal path)

`deepseek-worker-strategy.js:127-136`: on `DEEPSEEK_STREAM_PARTIAL` → `worker.accept(event.streamId)` then `snapshot`.

`accept()` (`provider-worker.js:660-678`) resolves `acceptedResolve`, so `:445` unblocks and `:452-465` begins the terminal wait.

Producer side: `page-bridge.js:28-29` buffers events (cap 500) and `:46-53` pushes any `DEEPSEEK_*` message or `GEMINI_SNIFFER` event into `__BACKENDOS_CDP__.events`, drained by `provider-worker.js:130-133` every `config.eventDrainMs` (default 50 ms).

### 3.9 Failure classification

`provider-worker.js:447-449`

```js
if (!accepted) {
  await this.failActive("electron_submit_ambiguous");
  return;
}
```

`failActive` (`:859-871`) → `finish("continuation_failed", "", { continuationReason: reason, continuationStatus: 502 })` → exactly the single NDJSON record observed in §2.1.

**Key taxonomy defect:** `electron_submit_ambiguous` means only *"we could not prove acceptance within 30 s"*. It is emitted identically whether (a) the click silently failed, (b) the provider accepted but the monitor never reported it, or (c) a new send-failure banner appeared but was filtered out by the baseline `WeakSet`. These are three very different faults sharing one error code.

---

## 4. Root cause

The hang is not one bug; it is a **contract gap** amplified by three concrete defects. The gap is: *DeepSeek's submit result is treated as authoritative success without ever encoding whether the prompt actually left the composer.*

### D1 (critical) — `submitDeepSeek` returns unconditional `success: true`

`provider-surface.js:1332-1336` hardcodes `success: true`. Only three conditions can produce `success: false`, and **none of them covers "the send button was disabled so the click was a no-op"**:

- `provider_generating_settle_timeout` (`:1166-1168`)
- `deepseek_textarea_not_found` (`:1194-1196`)
- `deepseek_send_button_not_found` (`:1286-1288`)

The `confirmed` flag *is* computed (`:1304-1330`) but is used only to choose between two `reason` strings. `ProviderWorker` reads `submit.success` and `submit.stream_id` (`:437`, `:441`) — **never `submit.confirmed`**.

Consequence: an unconfirmed dispatch is indistinguishable from a confirmed one at the worker boundary, so the worker proceeds to a 30 s acceptance wait for a prompt that was never sent.

### D2 (critical) — the send button is clicked without re-checking `isSendDisabled`

`provider-surface.js:1270-1284` loops while `Date.now() - sendWaitStartedAt < 5000`, breaking only on `sendBtn && !isSendDisabled(sendBtn)`.

When 5 s elapse with the button still disabled, the loop **exits by timeout**, `sendBtn` is non-null, so the guard at `:1286` does not fire, and `:1300 clickButton(sendBtn)` dispatches pointer/mouse/click at a **disabled** control. On DeepSeek's React composer a disabled primary button has no active `onClick`, so the click is a pure no-op — but `submitDeepSeek` still reports success.

This is the most likely mechanism for "request 1 fine, request 2 dead":

- **Request 1** — composer is empty, `_valueTracker` is at `''`, the React state update from the injected `InputEvent` enables Send within the first polling ticks. Click lands. Confirmed.
- **Request 2** — the composer is transitioning from the previous turn. The settle check at `:1160-1168` only watches the **Stop glyph**; it does not wait for the composer to be re-enabled, nor for the previous turn's `_valueTracker`/React state to be recreated. If Send is still `aria-disabled="true"` (or carries `ds-button--disabled`) when the 5 s window closes, D2 fires.

### D3 (high) — the retry window can disable DeepSeek's only acceptance path entirely

`deepseek-worker-strategy.js:176-177`:

```js
const retryWindowMs = Number(worker.config.deepseekRetryWindowMs);
if (Number.isFinite(retryWindowMs) && retryWindowMs <= 0) return false;
```

`config.js:352` accepts `saved.windowMs` in `0..300000`, and the Provider Studio slider exposes **0 = OFF** (per the interactive retry slider work). With `windowMs === 0`:

- `pollSubmissionAcceptance` returns `false` immediately, every tick;
- `recoverSubmitTimeout` is the *same function*, so the deadline fallback is also a no-op.

DeepSeek then has **zero** acceptance recovery apart from `DEEPSEEK_STREAM_PARTIAL`. When D1/D2 mean no stream will ever arrive, the request is guaranteed to burn the full 30 s and terminate as `electron_submit_ambiguous`.

### D4 (medium) — the error taxonomy is lossy

`electron_submit_ambiguous` (`provider-worker.js:448`) conflates three distinct faults (§3.9). Operators cannot tell "submit failed" from "accepted but unobserved" from "banner filtered by baseline". This is what makes the symptom present as an opaque "hang" rather than an actionable failure.

### D5 (low/medium) — baseline `WeakSet` can suppress a genuine failure banner

`prepareTask` (`provider-surface.js:511-534`) records currently-visible orange buttons into a `WeakSet` baseline, and `waitForDeepSeekRegenerate` rejects candidates found in it (`:673-674`). This correctly prevents attributing a *previous* turn's stale banner to the new task. But if request 2 reuses the *same DOM button node* (React recycles nodes), a genuinely new failure on request 2 can be rejected as "pre-existing", silently pushing the task to the 30 s timeout.

---

## 5. Why request 1 succeeds and request 2 fails

| Factor | Request 1 | Request 2 |
| --- | --- | --- |
| Composer state | empty, tracker at `''` | mid-transition from previous turn |
| Stop-glyph settle check | passes trivially | passes once Stop clears — **but does not prove Send is enabled** |
| React state after inject | re-renders promptly, Send enables | may lag; `_valueTracker` / React state recreated on reuse |
| Send button at click time | enabled | may still be `disabled` / `aria-disabled="true"` |
| Result of `clickButton` | real submit | no-op click (D2) |
| `submitDeepSeek` return | `confirmed:true` → real acceptance | `success:true` + `confirmed:false` (**D1 hides it**) |
| Acceptance signal | `DEEPSEEK_STREAM_PARTIAL` within a few hundred ms | none — nothing was sent |
| Terminal | `done` with N snapshots | `continuation_failed` / `electron_submit_ambiguous` after 30 s |

The asymmetry is structural: the only pre-acceptance state the code inspects is the **Stop glyph**, while the state that actually gates submission is the **Send button's enabled flag** and the **React value tracker**.

---

## 6. Discriminating hypotheses (needs live trace)

From the artifacts alone, `electron_submit_ambiguous` has three possible upstream causes. In priority order:

| # | Hypothesis | Would show in the Electron console as | Confidence |
| --- | --- | --- | --- |
| H1 | Submit never landed (D1+D2) | `send_activated submit_result=true submit_reason="deepseek_submit_dispatched"`, then no `accepted` event, then `task failed: electron_submit_ambiguous` | **High** — matches the zero-snapshot artifact and `providerStreamId === null` |
| H2 | Provider accepted but monitor never correlated the stream | `submit_reason="deepseek_submit_confirmed"` or `accepted`, but no `DEEPSEEK_STREAM_PARTIAL`, and page-bridge `stats.byType` shows `DEEPSEEK_*` events with a `streamId` rejected by `isCurrentStream` (`deepseek-worker-strategy.js:18-29`) | Medium |
| H3 | Genuine send-failure banner existed but was filtered by the baseline `WeakSet` (D5) | `deepseek_regenerate_button_not_found` repeatedly while the page visibly shows the orange retry button | Low–Medium |

**H1 is leading** because §2.1 shows the terminal record used the uuid stream form, proving `active.providerStreamId` was never set — consistent with "no provider activity at all", not with "activity that was filtered".

The `submit_reason` string in the `send_activated` local event (`provider-worker.js:432-435`) is the single most valuable discriminator and is currently **not persisted to NDJSON**. Persisting it is Fix F4 below.

---

## 7. Fix plan

Ordered by risk reduction per line changed. F1–F3 are the actual defect fixes; F4–F6 make the next occurrence diagnosable instead of opaque.

### F1 — Make submit honesty structural (fixes D1)

`provider-surface.js` `submitDeepSeek` return becomes a tri-state contract the worker must honour:

```js
return {
  success: confirmed,                          // unconfirmed is NOT success
  reason: confirmed ? "deepseek_submit_confirmed" : "deepseek_submit_unconfirmed",
  confirmed
};
```

and in `provider-worker.js:437`, classify explicitly instead of the generic `provider_submit_failed`:

```js
if (!submit?.success) {
  await this.failActive(
    submit?.reason === "deepseek_submit_unconfirmed"
      ? "deepseek_submit_unconfirmed"
      : (submit?.reason || "provider_submit_failed")
  );
  return;
}
```

Effect: a silently-failed submit becomes an **immediate, precise** failure instead of a 30 s ambiguous hang. This is the highest-value change and does not depend on knowing which of H1/H2/H3 is active.

> Note: `deepseek_submit_unconfirmed` must be added to any reason allow-list used by BackendOS for `continuation_reason` rendering, so the client sees an actionable message rather than a raw code.

### F2 — Never click a disabled send button (fixes D2)

In `provider-surface.js`, before `clickButton(sendBtn)` at `:1300`:

```js
if (isSendDisabled(sendBtn)) {
  return { success: false, reason: "deepseek_send_button_stayed_disabled", confirmed: false };
}
```

And strengthen the wait loop so it re-injects on the **React** channel, not only a bare `Event('input')`:

- keep `_valueTracker.setValue('')` (`:1278-1280`),
- re-dispatch the same `InputEvent('input', { inputType: 'insertText' })` used at `:1237-1240` (today the retry path at `:1281` dispatches a weaker generic `Event`),
- optionally re-run the native setter before re-dispatching.

This closes the window where the composer's React state never learns about the text.

### F3 — Separate "retry window OFF" from "acceptance detection" (fixes D3)

`deepseek-worker-strategy.js:176-177` currently lets a UI preference (`windowMs = 0`, meaning *do not auto-retry*) silently disable the *acceptance probe*. Split the two concerns:

```js
// Acceptance probing must always run; windowMs gates retry attempts, not detection.
const observed = await worker.surface.waitForDeepSeekRegenerate?.({ timeoutMs: 300 });
if (observed?.success) {
  if (retryWindowMs > 0) { await beginRetry(worker, null, "regenerate"); return true; }
  await worker.finish("continuation_failed", "", {
    continuationReason: "deepseek_send_failed_no_retry",
    continuationStatus: 502
  });
  return true;
}
return false;
```

### F4 — Persist the submit verdict (fixes D4 diagnosability)

`provider-worker.js:432-435` already emits `submit_result` / `submit_reason` in the local `send_activated` event, but BackendOS only persists `snapshot` / `retrying` / `done` / `continuation_failed`. Either:

- (preferred) include `submit_reason` in the `continuation_failed` extra payload via `appendDirect` so the NDJSON record carries it, or
- log it at `info` level on the Electron side so a console capture is sufficient.

Without this, H1/H2/H3 can never be separated from artifacts.

### F5 — Widen DeepSeek acceptance evidence beyond the orange banner

Add non-banner acceptance signals so H2 stops masquerading as a submit failure:

- **textarea cleared** — after submit, `textarea.value === ''` is a strong acceptance hint already computed as part of `confirmed`;
- **Stop glyph appeared** — `isDeepSeekGenerating()` (`:1153-1158`) transitioning false→true after `submissionStartedAt`;
- carry whichever fired back as `confirmed` and let `pollSubmissionAcceptance` accept it.

### F6 — Baseline hardening (fixes D5, optional)

Replace the identity-based `WeakSet` baseline with a content/timestamp predicate: a banner counts as "new" if its text or `startedAt` post-dates `context.startedAt`, even when React reuses the node. Lower priority; only pursue if H3 is confirmed.

---

## 8. Test plan

### 8.1 Contract tests (Electron, `external_electron/tests`)

| ID | Test | Asserts |
| --- | --- | --- |
| T1 | `submitDeepSeek` reports unconfirmed honestly | With a stub DOM whose Send button stays `aria-disabled="true"`, submit returns `success:false`, `reason:"deepseek_send_button_stayed_disabled"` (or `deepseek_submit_unconfirmed`), `confirmed:false` |
| T2 | Worker fails fast on unconfirmed submit | Driving `runTask` with the T1 surface, `failActive` is called with `deepseek_submit_unconfirmed` **without** waiting `deepseekAcceptedTimeoutMs` |
| T3 | Disabled button is never clicked | Click-spy asserts zero `pointerdown` / `click` dispatches when `isSendDisabled` is true |
| T4 | Retry window 0 does not disable detection | `deepseekRetryWindowMs = 0` + a visible warning banner ⇒ precise terminal, not a 30 s timeout |
| T5 | Confirmed submit still succeeds | Regression: enabled button + textarea cleared ⇒ `success:true`, `confirmed:true`, normal `done` path unchanged |
| T6 | Submit verdict is persisted | `continuation_failed` extra payload carries `submit_reason` |

Guard the existing suites: `npm run check`, `npm run test:contract` (currently 128 passing), and `tests/deepseek-retry-acceptance.test.js`.

### 8.2 BackendOS regression

`pytest tests/test_electron_provider_host_routing.py tests/test_native_stream_orchestrator.py tests/test_stream_retry_lease.py tests/test_behavior_canonical_contracts.py` — must stay green; add a case asserting a `deepseek_submit_unconfirmed` `continuation_failed` renders an actionable client message rather than the raw code.

### 8.3 Live E2E (required to close this bug)

1. Start BackendOS from source (`start_backend.bat`) and the Electron host (`start_external_electron.bat`) — restart both; a stale process cannot load these fixes.
2. Attach a debugger/console capture to the DeepSeek provider `webContents`.
3. Send **request 1**, let it complete to `done`.
4. Immediately send **request 2** on the same tab while the previous turn's UI is still settling.
5. Capture, with timestamps:
   - `send_activated` → `submit_result`, `submit_reason`
   - whether an `accepted` event follows, and its `provider_stream_id`
   - `__BACKENDOS_CDP__.summary()` → `byType`, `lastDetails` (proves whether any `DEEPSEEK_*` event existed)
   - the final `task failed: <reason>` line
6. Correlate with the new `.gpt-agent/swarm/streams/req-*.ndjson`.

**Pass criteria**

- Post-fix, an unconfirmed submit terminates in **seconds** with `deepseek_submit_unconfirmed` (not 30 s / `electron_submit_ambiguous`).
- A healthy request 2 still reaches `done` with ≥1 snapshot and a timestamped provider `stream_id`.

---

## 9. What is verified vs not

**Verified (source + artifact):**

- `submitDeepSeek` returns `success:true` unconditionally; `confirmed` is unused by the caller (`provider-surface.js:1332-1336`; `provider-worker.js:437,441`).
- A disabled send button is still clicked after the 5 s wait expires (`provider-surface.js:1270-1300`).
- `deepseekRetryWindowMs <= 0` short-circuits the only acceptance probe (`deepseek-worker-strategy.js:176-177`).
- `electron_submit_ambiguous` is emitted whenever 30 s of acceptance polling yields nothing (`provider-worker.js:445-449`, `859-871`).
- `req-9c07c99f` contains exactly one `continuation_failed` record, no snapshots, and a uuid-form `stream_id` ⇒ `providerStreamId` was never set.

**NOT verified:**

- Which of H1/H2/H3 caused `req-9c07c99f` — requires the live console capture in §8.3.
- That the **current** build reproduces the hang: all artifacts from 01:24–02:12 completed normally, and no post-patch second-request failure exists in the stream store.
- Any live browser E2E. No BackendOS or Electron process was restarted during this investigation, and no source was modified.

---

## 10. References

**Electron host** (`external_electron/src/`)

- `provider-worker.js` — `:130-133` event drain timer · `:279-291` drain gate · `:293` `runTask` · `:309` `acceptEvents:false` · `:351` `prepareTask` · `:430` submit call · `:432-443` post-submit gate · `:437` success check · `:441-442` stream id + gate open · `:445` acceptance wait · `:447-449` ambiguous failure · `:478-532` `waitForAcceptanceSignal` · `:546-551` `providerAcceptedTimeoutMs` · `:660-678` `accept()` · `:755-759` `handleProviderEvent` · `:859-871` `failActive`
- `provider-surface.js` — `:507-535` `prepareTask` DeepSeek baseline · `:636-690` `waitForDeepSeekRegenerate` · `:692` `markSubmissionBoundary` · `:1030` `submit` · `:1118-1119` DeepSeek dispatch · `:1134-1339` `submitDeepSeek` · `:1160-1168` settle · `:1224-1242` React-safe inject · `:1262-1268` `isSendDisabled` · `:1270-1284` send wait · `:1290-1300` click · `:1302-1330` confirm · `:1332-1336` return
- `providers/deepseek-worker-strategy.js` — `:18-29` `isCurrentStream` · `:36-90` `beginRetry` · `:127-136` PARTIAL acceptance · `:137-171` CAPTURED terminal · `:174-186` `pollSubmissionAcceptance` · `:188-199` strategy registration
- `config.js` — `:330` retry window default · `:352` saved `windowMs` clamp · `:397` poll cadence · `:400-404` accepted timeouts
- `page-bridge.js` — `:28-29` event buffer · `:46-53` event ingress

**BackendOS**

- `.gpt-agent/swarm/streams/req-9c07c99f.ndjson` — failure artifact (§2.1)
- `.gpt-agent/swarm/streams/req-ca16e140.ndjson` — successful control (§2.1)
- `bridge_core/hosts/electron_driver.py` — provider→tab resolution for the Electron lane

---

## 11. Suggested next action

Implement **F1 + F2 + F4** together (small, self-contained, immediately converts a 30 s opaque hang into a precise fast failure with a persisted verdict), then run §8.3 to determine whether the residual cause is H1, H2, or H3 before touching F5/F6.

