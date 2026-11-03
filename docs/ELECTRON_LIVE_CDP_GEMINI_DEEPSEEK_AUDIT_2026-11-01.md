# Electron Live CDP Audit — Gemini + DeepSeek — 2026-11-01

## 1. Scope

This audit starts BackendOS through the normal source launcher and reuses the
existing authenticated Electron profile:

```text
C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\start_backend.bat
```

The purpose is to verify the real OpenAI-compatible request path, the Electron
provider control boundary, stream/non-stream assembly, cancellation, cleanup,
and model discovery for the Gemini and DeepSeek managed workers. It does not
claim release readiness or clean-machine packaging.

Acceptance status in this document uses `VERIFIED`, `NOT VERIFIED`, `BLOCKED`
and `NOT RUN` literally. A provider quota/error message that travels through the
pipeline correctly proves transport/lifecycle behavior; it does not prove a
normal successful model answer.

## 2. Runtime and provider ownership

The launcher brought up:

```text
BackendOS :3210
Electron  :3220
Gemini    worker 910001
DeepSeek  worker 910002
ChatGPT   worker 910003
```

Gemini and DeepSeek reached `idle`, had no `active_task_id`, and reported an
installed provider surface at epoch `1` before the live cases were run.

### CDP ownership

Gemini/DeepSeek production execution does **not** depend on a public DevTools
HTTP endpoint such as `http://127.0.0.1:65355/json/list`.

`external_electron/src/provider-surface.js` attaches directly to each managed
provider `webContents.debugger`:

```text
debugger.attach("1.3")
Runtime.enable
Page.enable
Emulation.setFocusEmulationEnabled
Input.dispatchKeyEvent
```

That internal debugger is the authoritative CDP boundary for provider input,
focus and native keyboard control. Port `65355` is associated with the optional
upstream ChatGPT BrowserHost/devtools exposure and is not a prerequisite for the
Gemini or DeepSeek worker path. During this audit there was no current `65355`
listener owned by the BackendOS Electron host, while both provider workers were
operational.

One trace restart of `start_backend.bat` returned launcher exit code `15` after
printing the supervisor reconciliation banner. This is **not** counted as a
startup PASS. Independent process and HTTP inspection immediately afterward
showed a new `python launcher.py` process, a new Electron process, BackendOS
health HTTP `200`, and Electron health HTTP `200` with authentication. The
launcher/supervisor exit-code discrepancy is therefore a separate operational
issue, not evidence that the provider runtime failed to start.

## 3. DeepSeek — live result

DeepSeek's primary request/response lifecycle is verified on the real provider
page.

| Cell | Evidence | Result |
|---|---|---|
| Streaming `/v1/chat/completions` | `tests/live-canary.js`, worker `910002` | **VERIFIED** — `5` SSE JSON chunks, `171` assistant characters, `[DONE]`, worker returned `idle` |
| Non-stream `/v1/chat/completions` | `tests/live-nonstream-case.js` | **VERIFIED** — HTTP `200`, JSON content type, one choice, `141` assistant characters, no OpenAI error, worker returned `idle` |
| Active cancellation | `tests/live-cancel-case.js`, task `req-ba4c7ea3` | **VERIFIED** — visible stop-square became ready; Electron clicked the provider-owned stop control; stream terminalized as `continuation_failed(cancelled, 499)`; SSE closed with `[DONE]`; worker returned `idle` with no active task |

The provider page bridge after the cases recorded the expected real event
sequence family:

```text
DEEPSEEK_PROMPT_SEND
DEEPSEEK_INJECTION_DONE
DEEPSEEK_STREAM_PARTIAL ...
DEEPSEEK_STREAM_CAPTURED
```

Observed aggregate counts at the final diagnostic snapshot were `3` prompt
sends, `3` injection completions, `14` partial events and `3` captured terminal
events. These are page-world/provider events, not fixture-only unit events.

### DeepSeek retry coverage

The existing operator retry probes expect a separately exposed DevTools target
inventory on `:65355`. That is not the current Gemini/DeepSeek production CDP
architecture, so those particular probes are not valid evidence for the current
internal-debugger path without adaptation. Retry behavior remains covered by the
existing contract/fixture tests and prior historical live audits; a new live
natural-retry cell using the internal `webContents.debugger` boundary was
**NOT RUN** in this audit.

## 4. Gemini — live result and current blocker

### 4.1 Earlier failure reproduced in this audit session

Before the later restart/replay, a real Gemini streaming task
`req-23904de7` failed visibly with:

```text
continuation_failed
continuation_reason=provider_empty
continuation_status=502
```

A separate diagnostic task `req-0871de2d` proved that the Gemini UI had accepted
the request and was genuinely generating: the provider surface was `accepted`,
`GeminiDOM.isGenerating()` was true and a visible stop control was present.
During that active generation the page bridge observed transport starts/ends but
no `FINAL_TEXT` before the terminal fence. Exact task recovery/cancel succeeded
and returned the worker to a clean state.

This localizes that failure to the Gemini transport/parser correlation boundary,
not to target routing, prompt injection or send activation.

### 4.2 Current replay is quota-limited

After restart, the same public OpenAI-compatible path produced content again,
but the content was the Gemini provider's quota-limit message rather than the
requested canary marker:

```text
Bạn đã sử dụng hết số lượt yêu cầu cho tính năng này. Hạn mức sẽ sớm được đặt lại.
```

That text is `82` characters in the persisted/public response and is the same
length observed by the non-stream probe.

| Cell | Evidence | Result |
|---|---|---|
| Streaming public path | real `/v1/chat/completions` canary, worker `910001` | **VERIFIED for transport/lifecycle only** — HTTP `200`, SSE content and `[DONE]`; provider text reached the client; normal successful model answer is **BLOCKED** by quota |
| Non-stream public path | `tests/live-nonstream-case.js` | **VERIFIED for assembly/lifecycle only** — HTTP `200`, JSON, one choice, `82` characters, worker returned `idle`; answer quality remains **BLOCKED** by quota |
| Active cancellation | `tests/live-cancel-case.js`, task `req-8e229123` | **VERIFIED** — stop control became ready, Electron clicked it, stream terminalized as `continuation_failed(cancelled, 499)`, SSE closed and worker returned `idle` |

The final Gemini page-bridge snapshot contained:

```text
REQUEST_START  17
FINAL_TEXT      8
RESPONSE_END   17
```

The most recent `FINAL_TEXT` was the 82-character quota response. Therefore the
adapter demonstrably parses some current Gemini `batchexecute` payloads; it is
not legitimate to infer from this quota path that a normal successful-generation
payload is also parsed correctly.

### 4.3 Transport trace

A temporary, env-gated diagnostic listener was attached to Electron's internal
CDP `Network` domain to inspect only metadata for the controlled canary turn. It
was removed from source after capture.

For the current quota-limited turns, the observed generation-adjacent network
traffic was `/_/BardChatUi/data/batchexecute` with RPC IDs including:

```text
CNgdBe
I4z33b
ESY5D
VxUbXb
aPya6c
PCck7e
NkpXw
```

No live `StreamGenerate` request was observed by that CDP capture. The existing
Electron compatibility wrapper still treats current `batchexecute` traffic as a
provisional transport start and feeds cloned response bytes into the retained
`GeminiStreamProcessor`.

The diagnostic did not persist request headers, cookies or arbitrary response
text, and the temporary instrumentation is not part of the final source diff.

### Gemini conclusion

`VERIFIED`: routing to worker `910001`, prompt/send acceptance, provider busy
state, current `batchexecute` event ingress, quota-text delivery, stream and
non-stream public assembly, cancellation, terminal cleanup and return-to-idle.

`NOT VERIFIED / BLOCKED`: a normal successful Gemini answer after the current
quota resets, and therefore the final root cause of the earlier real
`provider_empty` on a successful generation. Do not widen the parser or add a
DOM-text fallback based only on the quota response.

The next safe replay after quota reset is a controlled marker canary. It should
require a real assistant marker to travel through:

```text
request accepted
→ task-owned batchexecute transport
→ REQUEST_START
→ FINAL_TEXT(marker)
→ RESPONSE_END
→ BackendOS snapshot/done
→ OpenAI SSE/JSON
→ worker idle
```

Run it multiple times before declaring the earlier `provider_empty` resolved.

## 5. Model discovery is not yet clean

The lifecycle model endpoint is present for both workers, but current provider
quality is asymmetric.

### Gemini

`GET /v1/lifecycle/workers/910001/models` returned entries including:

```text
Tự động
3.1 Pro
4 Argon
Cấp độ tư duy
Thấp Nhanh chóng và hiệu quả
Trung bình Độ sâu cân bằng
Cao Cực kỳ kỹ lưỡng
```

This proves the DOM probe can discover the current menu, but it also proves that
the current parser conflates model identities with the thinking-effort section.
All returned items were `selected=false`, so selected-state detection is also not
yet reliable enough for a normalized model contract.

### DeepSeek

`GET /v1/lifecycle/workers/910002/models` returned an empty model list. Current
`external_electron/src/main.js::getProviderModels()` only implements a Gemini
DOM branch; DeepSeek falls through to `[]`.

Therefore model discovery is **NOT VERIFIED as a normalized cross-provider
capability**. The API endpoint exists, but provider-specific extraction still
needs a typed model/effort descriptor instead of returning arbitrary menu text.

## 6. Acceptance accounting

| Criterion | Status |
|---|---|
| Start BackendOS via `start_backend.bat` using existing profile | **VERIFIED** for resulting runtime state; one restart returned launcher exit `15`, documented separately |
| Real Electron Gemini/DeepSeek workers register | **VERIFIED** |
| Gemini/DeepSeek use internal Electron CDP | **VERIFIED** |
| External `:65355` required for Gemini/DeepSeek production path | **FALSE / VERIFIED NOT REQUIRED** |
| DeepSeek streaming | **VERIFIED** |
| DeepSeek non-stream | **VERIFIED** |
| DeepSeek cancellation and cleanup | **VERIFIED** |
| Gemini prompt/send/provider-busy path | **VERIFIED** |
| Gemini stream/non-stream transport of current provider quota response | **VERIFIED** |
| Gemini active cancellation and cleanup | **VERIFIED** |
| Gemini normal successful answer after quota reset | **BLOCKED** |
| Earlier Gemini `provider_empty` root cause fully closed | **NOT VERIFIED** |
| Gemini model enumeration normalized | **NOT VERIFIED** |
| DeepSeek model enumeration implemented | **NOT VERIFIED / currently empty** |
| Live natural retry through internal CDP | **NOT RUN** |

## 7. Source-change policy from this audit

No production parser or provider behavior was changed on the basis of the
quota-limited Gemini replay. The only persistent changes from this audit are
documentation corrections. Temporary network instrumentation used to identify
the live transport was removed before final diff verification.

No commit or push is part of this audit.

## 8. Final source/runtime verification

After removing the temporary Gemini network instrumentation, the Electron host
was restarted **Electron-only** through `backend_os_supervisor.py` while all
three managed providers were idle. This prevents the final runtime from relying
on code that existed only during the diagnostic capture.

Post-restart status:

```text
BackendOS :3210  health=200
Electron  :3220  health=200  host_instance_id=8548
ChatGPT   910003  idle  epoch=1  active_task_id=null
Gemini    910001  idle  epoch=1  active_task_id=null
DeepSeek  910002  idle  epoch=1  active_task_id=null
```

Final static/contract verification:

```text
external_electron npm run check          PASS
external_electron npm run test:contract  70/70 PASS
node --check src/provider-surface.js      PASS
BackendOS git diff --check               PASS
Electron git diff --check                PASS
```

The final Electron source contains no matches for the temporary diagnostic
symbols `BACKENDOS_GEMINI_NETWORK_TRACE`, `BACKENDOS_GEMINI_TRACE_MARKER`,
`geminiNetworkTrace`, or `Network.getResponseBody`.

The launcher exit-code `15` observation remains separate and unresolved. The
supervisor source itself returns `0` on a normal completed `start`, while the
captured Electron log around the restart contains `shutdown requested
reason=supervisor_stop` followed by Windows `Terminate batch job (Y/N)?`
prompts. That is enough to keep the launcher discrepancy visible, but not enough
to claim a root cause without a focused launcher reproduction.
