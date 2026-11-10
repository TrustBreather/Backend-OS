# Browser-provider runtime matrix — 2026-11-10

## Scope and provenance

This is a local, authenticated runtime matrix for the public
`POST /v1/chat/completions` client path and its Browser Extension/Electron
provider lanes.  It records only opaque request IDs, event kinds, and timing;
no prompts, provider replies, tokens, or credentials are included.

The backend was launched through `start_backend.bat` after confirming that
ports 3210, 3220, and 65355 had no listener.  Electron was reconciled through
`backend_os_supervisor.py repair --electron-only --wait-for-backend`; no
Electron binary was launched directly.  Edge was opened only to load the
unpacked extension and all Edge processes started by this matrix were closed at
the end.

The runtime settings were restored and re-read after the matrix.  In
particular, the restored state is Electron mode with ChatGPT preferred,
Gemini `isolated` injection, native-clipboard enabled as a stored preference,
and DeepSeek `default`/DeepThink off.  Test-time changes therefore do not
remain as a user setting.

## Result matrix

| Lane | Provider / configuration | Observable result | Status |
| --- | --- | --- | --- |
| Electron | DeepSeek, default mode, DeepThink off, native grammar + batch on | V1 client: HTTP 200; 7 SSE data events; content and `[DONE]` in 8.194s. Stream `req-424af109` recorded six snapshots then `done` at Electron tab `910002`. | VERIFIED |
| Electron | Gemini, `isolated`, native clipboard off | V1 client: HTTP 200; 3 SSE data events; content and `[DONE]` in 20.164s. Stream `req-0e7ad449` terminaled at Electron tab `910001`. | VERIFIED |
| Electron | Gemini, `native_clipboard`, native clipboard on | Provider accepted `req-e7fc1112`, but after 25s it remained `assigned_stuck` and had no stream artifact. The exact task was cancelled through `POST /v1/providers/gemini/cancel`; host returned `success=true`, `stop_control_clicked`. This mode is not yet fully implemented; this is an expected implementation gap, not a regression attributed to the Extension bridge patch. | NOT IMPLEMENTED / expected gap |
| Electron | ChatGPT, client tool lane | Earlier same-checkout live pair: `req-6f37d34f` persisted a `tool_call` for `client_echo_probe`; correlated browser continuation `req-9d7d7a54` produced snapshots and `done`. | VERIFIED (tool emission + continuation) |
| Electron | Gemini, forced tool choice | `req-a1428cf4` terminaled as provider text containing the requested marker, with no raw `tool_call` event. Per user acceptance, this is the expected intermediate text-grammar representation for the downstream output parser and is a pass. This matrix did not independently replay that downstream parser; raw provider text remains the direct runtime evidence. | PASS (user-accepted text-grammar parser path; raw event intentionally absent) |
| Electron | DeepSeek, tool calling | No successful structured-tool roundtrip was run in this matrix. | NOT RUN |
| Extension | Gemini before page-world fix | `req-2e7176b1` terminaled `continuation_failed`, reason `provider_submit_unconfirmed`, status 502. | FAILED (baseline) |
| Extension | Gemini after initial page-world bridge | New unpacked source run produced `req-91ea5c10`: two snapshots then `done` (`is_fallback=true`) on Extension tab `1048908465`. The task/provider terminal path is proven; the runner did not retain the client transcript for this request. The final source subsequently added only a fail-closed “Quill emitter must exist” precondition. Its rerun reached active tab `1048908754` but no durable stream terminal before the client ended; exact task `req-625fe0ed` was cancelled. | VERIFIED for bridge terminal; NOT VERIFIED for final-source live rerun and client-SSE timing |
| Extension | ChatGPT | Provision/registration succeeded for `1048908596` and auto-provisioned V1 tab `1048908604`; exact direct job `direct-ext-chatgpt-roundtrip-01` remained `queued` after 25s with no stream event. It was cancelled via the exact tab recover endpoint. Extension ChatGPT is intentionally gated as **Coming Soon**, so this is expected non-availability rather than a regression. | EXPECTED / Coming Soon |
| Extension | DeepSeek, default mode, DeepThink off | Provisioned worker `1048908615` registered with `provider=deepseek` and stream sync enabled, proving provider identity preservation. Its V1 client wrapper returned HTTP 200 and `[DONE]`; user acceptance treats that client contract as pass even though separate durable side-car artifact `req-8f2a2020` recorded a timeout after worker availability changed. That side-car behavior is outside the intended canary outcome and is not attributed to the Gemini bridge patch. | PASS (client contract); side-car anomaly recorded |

For this matrix, the user explicitly accepts the Extension/DeepSeek client
HTTP 200 + `[DONE]` result as the canary pass condition. Its durable side-car
timeout remains recorded as a separate lifecycle anomaly rather than being
misrepresented as a regression caused by this task.

## User acceptance corrections

- **Extension DeepSeek:** client contract pass is retained even though the
  unrelated side-car lifecycle artifact timed out.
- **Electron Gemini native clipboard:** this remains a known unimplemented
  mode/logic gap; it is not a source regression from the current change. It is
  now fail-closed in the Electron lane.
- **Electron Gemini tool choice:** provider text is the user-accepted
  intermediate representation for the output parser. This matrix records the
  raw text evidence; it does not independently replay the downstream parser.
- **Extension ChatGPT:** the queued behavior is expected while the Extension
  lane is marked Coming Soon; it is not an active worker-pickup defect to fix.

## Electron native-clipboard lock

Native clipboard is now locked off for the production Electron Gemini lane.
The implementation deliberately retains low-level native helpers for focused
tests and a future re-enable, but normal Electron startup and task execution
cannot select that path.

1. `config.js` exports `GEMINI_NATIVE_CLIPBOARD_LOCKED = true` and forces both
   environment values and persisted `gemini-settings.json` values to effective
   `geminiInjectionMode: "isolated"` and clipboard false.
2. `ProviderSurface.resolveGeminiInjectionMode()` independently returns
   `isolated` when the lock is set, guarding a stale or mutated config object.
3. Electron's UI snapshot declares the lock; the Gemini Injection mode selector
   is forced to Isolated, disabled, and explains why. A UI save that attempts
   native persists the effective false/isolated pair instead.
4. The shared backend setting remains conceptually independent. It may retain
   a stored native preference for another lane, but it cannot override the
   Electron lock.

Runtime proof after a supervisor-owned Electron restart: the backend setting
was intentionally set to `native_clipboard`; the V1 Gemini canary returned
HTTP 200 with content and `[DONE]` in 12.578s. Gemini diagnostics retained no
native injection telemetry. The source creates that telemetry only after the
effective mode is native, so this is evidence the lock selected isolated and
did not dispatch native paste. The backend settings snapshot was then restored.

## Gemini Extension page-world change

The Extension Gemini failure matched an existing Electron-root-cause pattern:
an isolated-world `execCommand` can alter visible editor DOM without updating
Gemini's page-world Quill/Angular model.  The send click then has no observable
transition and eventually surfaces as `provider_submit_unconfirmed`.

The uncommitted Extension change implements this bounded path:

1. The isolated Gemini adapter writes a short-lived DOM marker and requests a
   `gemini` MAIN-world action.
2. The background service worker chooses a MAIN-world file from a fixed
   `{ deepseek, gemini }` allowlist; it never accepts a caller supplied file.
3. `gemini_main_world_inject.js` uses `rich-textarea.__quill`, inserts in
   bounded chunks, restores the emitter, emits exactly one `text-change` with
   source `user`, dispatches one input event, and checks `quill.getText()`.
4. Only a successful acknowledgement lets the isolated path skip its legacy
   insertion.  Any missing bridge, emitter, mismatch, or timeout falls back to
   the prior behavior.  The existing submit/stream code remains the owner of
   the actual send and terminal lifecycle.

The live bridge run removed the observed Extension/Gemini
`provider_submit_unconfirmed` terminal. The later emitter-availability guard
is regression-tested; its final-source replay was inconclusive and was cleaned
up as exact task `req-625fe0ed`. No evidence shows that this guard or the
bridge caused a regression, so it was not reverted. The change does not
implement native clipboard, the intentionally Coming Soon Extension ChatGPT
lane, or the separate Extension DeepSeek side-car lifecycle.

## Regression assessment and rollback decision

**Decision: keep the uncommitted Gemini bridge; do not revert.** No observed
failure has a demonstrated causal link to this change.

- The DeepSeek MAIN-world route preserves the historical file whenever a
  caller does not explicitly request `provider: "gemini"`; the new provider
  file selector is a fixed allowlist rather than caller-controlled dispatch.
- Gemini's legacy isolated insertion remains the fallback for bridge absence,
  execution error, timeout, missing Quill, missing emitter, or text mismatch.
  It is skipped only after a matching page-world acknowledgement.
- The pre-bridge runtime baseline was a concrete Gemini
  `provider_submit_unconfirmed` terminal. The bridge run produced task-bound
  snapshots and done, which is improvement evidence rather than a regression.
- The later final-source run was inconclusive, not a demonstrated failure of
  the source change. Its delta since the successful bridge run only adds a
  fail-closed check for a missing Quill emitter; that check is covered by the
  focused test and cannot create a false bridge success.
- Native clipboard and Coming-Soon Extension ChatGPT are outside the changed
  Gemini bridge path. The Extension DeepSeek side-car anomaly is recorded, but
  the user accepts its V1 client contract as pass and no causal connection to
  the bridge was observed.

Rollback would restore the known Gemini `provider_submit_unconfirmed` baseline
without evidence that it cures any of the separate observations above, so it
would be a regression by itself. If a future exact final-source replay proves
the bridge is the cause of a new failure, revert only the eight Extension files
listed in the uncommitted-change section; do not touch unrelated BackendOS
dirty work.

## Verification performed

In `Chrome_Extension`:

- `node --check` passed for each changed runtime JavaScript file.
- Focused bridge tests passed: 6/6 Node subtests, including canonical Quill
  write, one `text-change`, no-emitter refusal, bridge acknowledgement, and
  legacy fallback behavior.
- Related suite passed: 8 Node subtests; background simulation reported 127
  cases and provider registry contract reported 106 cases.
- `git diff --check` has no whitespace errors. Git reports only normal Windows
  LF-to-CRLF warnings for files already governed by the repository attributes.
- Electron lock verification: `npm run check` passed and the full Electron
  contract suite passed 192/192, including startup config, runtime surface,
  UI projection, and save-coercion lock tests.

## Toggle coverage and remaining gaps

Covered combinations are Electron/Extension route selection, provider
selection, default DeepSeek mode, isolated Gemini, native-clipboard Gemini,
and the current native grammar + batch setting.  The following are not proven
by this matrix and must not be represented as working:

- native grammar disabled and batch disabled combinations;
- DeepThink enabled;
- ChatGPT hub mode variations on the current Extension worker;
- structured tool calls for Electron DeepSeek and all Extension providers;
- an independent downstream-parser replay for the user-accepted Gemini text
  tool representation;
- a final-source/timing proof of the client-side Extension/Gemini stream
  transcript.

## Cleanup and next action

No test task was intentionally left active. The native Gemini task and
Extension ChatGPT queued job were cancelled by exact provider/tab identity.
All Edge processes opened for this matrix were closed, and the original bridge
settings were restored and verified via `GET /v1/bridge_settings`.

Before shipping the Extension change, obtain a final-source Gemini live replay
if the release policy requires it. Native clipboard must remain documented as
not fully implemented until it receives its own implementation and runtime
proof.
