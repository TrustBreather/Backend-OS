# BackendOS Electron Migration — Git Diff và Behavior Audit

> **Historical audit:** this file preserves migration/diff evidence from earlier
> Electron work. For the current authoritative Console/Extension-vs-Electron
> behavior contract, use
> [`CONSOLE_EXTENSION_VS_ELECTRON_BEHAVIOR.md`](CONSOLE_EXTENSION_VS_ELECTRON_BEHAVIOR.md)
> together with [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md) and
> current source/tests. Do not use historical absolute paths or old verification
> counts in this audit as current architecture requirements.

> **BASE-PARITY CORRECTION (2026-11-01):** A base-relative audit found and then
> corrected route/Hub policy leakage in the HostDriver split. Focused tests now
> verify the Console/Extension resolver, stale-setting gate, Hub/MCP route gate,
> 404/quarantine recovery, context rotation and cache ownership against the
> intended base-compatible contract. The implementation evidence and remaining
> live-runtime gates are documented in
> [`BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT_2026-11-01.md`](BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT_2026-11-01.md).
> That document takes precedence for current compatibility status.

**Ngày audit:** 2026-10-29
**Workspace:** `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`
**Branch:** `codex/electron-cdp-browser-host-g0-g2`
**Base commit:** `7e53120f6e52be8fa840febca17c8c01d59f084d`
**Phạm vi:** BackendOS control plane, Electron provider host, vendored `codex-chatgpt-web`, Gemini/DeepSeek CDP transport và live OpenAI-compatible matrix.

> **CURRENT IMPLEMENTATION PRECEDENCE (2026-10-31):** This audit records a
> migration-era source state. Current host routing/lifecycle ownership is
> defined by [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md).
> Historical evidence below is preserved, but statements that place Electron
> route policy directly in `PromptBuilder` or `openai_bridge.py` are superseded
> by the HostDriver boundary.

> **CURRENT CHATGPT RUNTIME ERRATUM (2026-10-31):** the active Electron runtime
> is now the self-contained vendored `6.1.17` tree at
> `external_electron/third_party/codex-chatgpt-web/6.1.17/full`, pinned to
> committed `v6.1.17` / `860fa576...`. Treat older `6.1.13` zero-drift/parity
> wording below as historical evidence only; current provenance and sync policy
> are defined by
> [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md).

> **Scope warning:** This document is a provider-host/migration baseline and
> records evidence for the ordinary OpenAI-compatible provider route. Its
> successful Gemini/DeepSeek/ChatGPT provider cells do **not** prove the later
> ChatGPT Hub behavior layer, public MCP worker delegation, owner-scoped gate,
> or client-owned tool continuation. Those claims are audited separately in
> `ELECTRON_BEHAVIOR_LAYER_CHATGPT_BRAIN_CLIENT_TOOL_BROKER_PLAN.md` Section
> 2.3, where the current behavior-layer status remains `PARTIAL`/
> `NOT VERIFIED` until cross-repo live traces exist.

> **CURRENT ORDINARY CHATGPT PROVIDER ERRATUM (2026-11-01):** the default
> Electron ChatGPT provider transport is now `electron_dom`, owned by
> `external_electron/src/providers/chatgpt-surface.js`; ordinary inject/send/
> cumulative-stream/terminal behavior does not require the vendored runtime.
> Vendored `6.1.17` is retained only for explicit `codex_runtime`/Hub behavior.
> See [`ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md`](ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md).

## 1. Cách đọc diff hiện tại

Worktree hiện có hai loại thay đổi:

1. `git diff` của file tracked.
2. File untracked mới, đặc biệt là BackendOS integration files, docs và live tools. Electron implementation và vendored ChatGPT runtime hiện nằm ở sibling module `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`.

Vì vậy `git diff --stat` chỉ hiển thị phần tracked:

```text
11 tracked files
199 insertions
21 deletions
```

Nó không hiển thị nội dung của:

```text
external_electron/ (sibling module; not part of this BackendOS repository)
docs/ELECTRON_CDP_*.md
backend_os_supervisor.py
tests/electron_*.py
tools/electron_cdp_inspect.js
```

Vendor source phải được đánh giá bằng source inventory/provenance/hash, không bằng việc `git diff` rỗng. Active vendor snapshot hiện nằm tại:

```text
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full\
```

Các file upstream cốt lõi đã được hash-compare với checkout nguồn và không bị sửa trong integration:

```text
launcher/electron/browser-host.cjs
launcher/electron/control-server.cjs
launcher/electron/runtime-supervisor.cjs
launcher/electron/runtime.cjs
src/server.ts
src/bridge.ts
src/responses/parser.ts
src/responses/state.ts
src/adapters/chatgpt-web/index.ts
```

Kết luận lịch sử tại thời điểm audit: BackendOS chủ yếu thay đổi adapter/host/control plane. Fresh Git-tag provenance ngày 2026-10-31 đã phát hiện hai patch route-lifecycle trong vendored launcher; xem erratum và tài liệu sync ở trên trước khi dùng câu này làm current-state evidence.

## 2. Behavior target trước khi thay đổi

Flow cũ phải được bảo toàn khi Electron OFF:

```text
OpenAI-compatible client
  → BackendOS /v1/chat/completions
  → GatewayPipeline / PromptBuilder
  → Extension/manual Client hoặc auto-provision
  → Chrome/Edge provider page
  → Extension stream/harvest
  → BackendOS persisted stream
  → OpenAI JSON/SSE
```

Invariant khi Electron OFF:

- `electron_browser_host_enabled=false` giữ route Extension.
- `electron_provider_mode=extension` không tạo Electron worker route.
- Manual Client/Hub/worker selection hiện hữu không bị thay đổi.
- Extension tiếp tục là rollback/behavioral baseline.
- Không tự động mở provider tab mới chỉ vì Electron host đang sống.

## 3. Behavior target sau migration

Electron chỉ thay provider/browser transport plane:

```text
OpenAI-compatible client
  → BackendOS public API/pipeline
  → selected provider worker
  → Electron ProviderAdapter
  → provider-specific browser transport
  → canonical ProviderEvent
  → BackendOS stream append/complete
  → OpenAI JSON/SSE
```

BackendOS vẫn là owner duy nhất của:

- public request/response contract;
- provider routing policy;
- task ID và worker ID correlation;
- prompt construction và client instruction policy;
- tool/MCP policy;
- native grammar/parser;
- persisted NDJSON stream;
- terminal fence;
- cancellation semantics;
- approval/recovery.

Electron là owner của:

- process/profile/partition;
- CDP target và WebContents lifecycle;
- provider DOM/network adapter;
- provider session/auth probe;
- provider submit/observe/cancel boundary;
- provider surface quarantine/restart;
- worker registration/heartbeat.

Electron không được trở thành Hub, scheduler, tool executor, MCP server hoặc parser thứ hai.

## 4. Phân tích các file tracked đã thay đổi

| Nhóm | File | Behavior thay đổi | Hành vi mong muốn |
|---|---|---|---|
| Environment | `.env.example` | Thêm flag Electron, host token env-only, runtime port, provider list, supervisor/watch settings | Electron OFF mặc định; secret không commit; bật Electron phải explicit |
| Registration schema | `api/models.py` | `registration_kind` nhận thêm `electron` | Worker Electron dùng lại Swarm contract hiện hữu, không tạo schema queue mới |
| Route selection | `bridge_core/hosts/__init__.py`, `extension_driver.py`, `electron_driver.py` | New work chọn HostDriver từ settings; existing tab giữ owner theo persisted `registration_kind` | Electron OFF không import Electron driver; tab đang tồn tại không bị feature-toggle migrate; không fallback ngầm giữa host lanes |
| Settings | `bridge_core/settings_manager.py` | Normalize Electron mode, URL, worker IDs; loại token khỏi persistence | `electron_browser_host_token` không được ghi vào `bridge_settings.json`; mode invalid fail-safe |
| Settings state | `bridge_settings.json` | Persist Electron route state và provider worker IDs | Đây là user-owned state; không overwrite prompt/policy ngoài scope |
| Public routing | `openai_bridge.py` + HostDriver boundary | `get_target_tab_id()` là compatibility/orchestration seam; host policy được delegate cho driver tương ứng | `/v1/chat/completions` vẫn là façade OpenAI-compatible; exact provider/owner validation nằm trong owning driver |
| Launcher | `start_all.bat` | Có nhánh supervisor khi `BACKENDOS_ELECTRON_AUTO_START=1` | BackendOS ready trước Electron; một owner lifecycle; legacy backend-only giữ nguyên khi OFF |
| Shutdown | `stop_all.bat` | Bỏ global `taskkill` Python, chuyển exact supervisor stop | Không kill process ngoài workspace; stop phải drain/cleanup đúng owner |
| Worker registry | `swarm_engine.py` | `VALID_REGISTRATION_KINDS` nhận `electron` | Electron dùng heartbeat/pending/stream contract hiện hữu |

### 4.1 Tracked diff nào là chủ ý?

- Electron route OFF by default.
- `dual_shadow` normalized nhưng chưa implement, nên phải reject chứ không fallback.
- Token Electron env-only.
- `preferred_provider` là route policy, không phải hard-code DeepSeek.
- Worker IDs là internal identity, không phải browser tab ID.
- `start_all.bat` không tự bật Electron nếu flag không bật.
- `stop_all.bat` không còn kill mọi `python.exe`.

### 4.2 Tracked diff nào sửa defect?

- Trước đây BackendOS có thể chọn Extension route dù Electron worker đã register; route selection hiện truyền explicit Electron mode/provider.
- `dual_shadow` trước đây có nguy cơ rơi về route khác; hiện trả lỗi structured.
- Token host trước đây có nguy cơ bị coi như persisted setting; hiện bị chặn khỏi settings store.
- Launcher stop trước đây có thể ảnh hưởng Python process ngoài; hiện dùng exact ownership marker.

## 5. Electron host behavior

Các file untracked chính:

- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\main.js`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\provider-worker.js`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\provider-surface.js`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\backend-client.js`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\lease.js`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\codex-runtime.js`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\codex-browser-host.js`
- `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\src\codex-chatgpt-surface.js`

### 5.1 Desired common lifecycle

```text
starting
  → auth_required | page_ready
  → idle
  → prepared
  → send_activated
  → accepted
  → streaming
  → terminal
  → idle
```

Failure path:

```text
renderer/target loss
  → exact active task terminal failure if needed
  → provider quarantine
  → supervisor repair only when idle/no active task
  → new Electron epoch/registration
  → page_ready | auth_required
```

Không resend task tự động sau một submit ambiguous. Nếu runtime crash trong active task, task cũ fail visible; runtime mới nhận task mới sau recovery.

### 5.2 ProviderWorker behavior

`ProviderWorker` dùng chung:

- registration/heartbeat;
- pending task claim;
- one task per lease;
- accepted fence;
- snapshot append;
- terminal complete;
- cancellation;
- orphan reconciliation;
- quarantine;
- exact cleanup.

Provider-specific raw event không được leak vào BackendOS. Adapter phải normalize thành canonical event:

```text
accepted
snapshot
done
failed
cancelled
```

## 6. Provider-specific diff và behavior

### 6.1 Gemini

Behavior source baseline lấy từ Extension, không copy Chrome API:

```text
gemini-dom-module.js
  → composer discovery
  → rich text injection
  → attachment/submit readiness
  → canonical click/Enter fallback

sniffer-injected.js + host patch
  → current batchexecute response
  → GeminiStreamProcessor
  → FINAL_TEXT/RESPONSE_END
```

Live desired behavior:

```text
BackendOS task
  → worker 910001
  → Gemini composer injection
  → batchexecute request
  → page bridge FINAL_TEXT/RESPONSE_END
  → snapshot/done
  → OpenAI SSE [DONE]
  → worker idle
```

Verified in final matrix:

```text
task: req-60316ef5
HTTP: 200
snapshot → done
content_length: 82
worker: idle
```

Observed transient failure cell:

```text
electron_submit_ambiguous / 502
```

Đã replay riêng thành công. Không thêm blind retry production vì ambiguous submit có thể đã xảy ra side effect.

### 6.2 DeepSeek

Behavior source baseline:

```text
deepseek_prompt_injector.js
  → textarea/React-compatible injection
  → submit event

deepseek_stream_monitor.js
  → XHR/fetch response
  → THINK/RESPONSE accumulation
  → terminal capture
```

Live desired behavior:

```text
BackendOS task
  → worker 910002
  → DeepSeek prompt injection
  → DEEPSEEK_PROMPT_SEND
  → DEEPSEEK_INJECTION_DONE
  → DEEPSEEK_STREAM_PARTIAL
  → DEEPSEEK_STREAM_CAPTURED
  → snapshot/done
  → OpenAI SSE [DONE]
  → worker idle
```

Verified in final matrix:

```text
task: req-97ffaabb
HTTP: 200
snapshot × 3 → done
content_length: 46
worker: idle
```

### 6.3 ChatGPT

ChatGPT có hai lớp, không được trộn:

```text
Electron DOM compatibility/debug layer
  → inspect composer/model/send
  → draft injection/readback

Production ChatGPT provider layer
  → untouched upstream BrowserHost/RuntimeSupervisor
  → local upstream /v1/responses
  → upstream browser send/stream/terminal
```

Live DOM findings:

- `div.ProseMirror[contenteditable=true]` hoạt động.
- model picker `Select ChatGPT model` hoạt động.
- chọn `GPT-5.6 Sol` hoạt động.
- draft inject/readback hoạt động.
- Extension selector `button:has(svg circle)` là false-positive trên `Scheduled` sidebar button.
- DOM click trả acknowledgement nhưng không tạo provider message/response; target reload và auth state lệch tạm thời.

Vì vậy DOM layer không được dùng để thay upstream send/stream.

Production desired behavior:

```text
BackendOS task
  → CodexChatGPTSurface
  → bundled upstream codex-chatgpt-web /v1/responses
  → upstream BrowserHost
  → ChatGPT Web
  → Responses stream
  → snapshot/done/failed
  → OpenAI SSE [DONE]
```

Verified in final matrix:

```text
task: req-4351357f
HTTP: 200
snapshot × 2 → done
content_length: 524
worker: idle
```

## 7. Supervisor/lifecycle changes

[backend_os_supervisor.py](../backend_os_supervisor.py) thêm exact ownership cho:

```text
BackendOS :3210
Electron  :3220
Runtime   :17842
Watchdog
```

Desired behavior:

```text
start
  → reuse healthy owned process
  → refuse foreign listener
  → start missing owner

repair
  → restart idle quarantined Electron host
  → never interrupt active task

stop
  → authenticated graceful shutdown
  → exact tree fallback only if ownership matches
```

Live evidence:

- renderer target loss → provider quarantine;
- `repair --electron-only` → exact Electron host restart;
- all providers return idle;
- post-repair DeepSeek canary passes;
- runtime PID kill during ChatGPT task → upstream RuntimeSupervisor restart;
- old task fails visible `502`, new ChatGPT task passes.

## 8. OpenAI-compatible contract

Current public compatibility surface:

```http
POST /v1/chat/completions
GET  /v1/models
```

Provider-independent behavior:

- `stream=true` returns OpenAI SSE;
- terminal `[DONE]` is required;
- `stream=false` uses the same persisted task/stream owner;
- exact provider model maps to exact Electron worker;
- provider unavailable returns structured error;
- no silent Gemini/DeepSeek/ChatGPT fallback;
- worker IDs remain internal routing identities;
- stream artifact must end in `done` or visible `continuation_failed`;
- worker must return idle after terminal.

The final live matrix produced:

| Provider | Task | HTTP | Terminal | Content | Cleanup |
|---|---|---:|---|---:|---|
| ChatGPT | `req-4351357f` | 200 | `done` | 524 | `idle` |
| Gemini | `req-60316ef5` | 200 | `done` | 82 | `idle` |
| DeepSeek | `req-97ffaabb` | 200 | `done` | 46 | `idle` |

Artifacts:

- `.gpt-agent/swarm/streams/req-4351357f.ndjson`
- `.gpt-agent/swarm/streams/req-60316ef5.ndjson`
- `.gpt-agent/swarm/streams/req-97ffaabb.ndjson`

## 9. Intentional differences versus defects

### Intentional

- Electron route OFF by default.
- Extension remains fallback/behavioral baseline.
- Upstream vendor source is not modified.
- ChatGPT full upstream tools/compaction/previous-response semantics stay outside current BackendOS route.
- ChatGPT DOM adapter is debug/prepare only.
- No provider-side tool execution in Electron renderer.
- No silent provider fallback.

### Defects found and fixed

- Electron workers registered but route still selected Extension: fixed explicit route/provider selection.
- `dual_shadow` fell through silently: now structured rejection.
- Electron host token could be persisted: now env-only.
- Stop script could kill unrelated Python processes: replaced with exact supervisor ownership.
- ChatGPT cancellation abort became `502` instead of `499`: fixed cancellation ownership.
- Renderer loss diagnostics returned HTTP 500: structured `provider_surface_unavailable` returned.
- Runtime restart left stale ChatGPT PID in status: probe refresh added.
- `contents.isDestroyed is not a function` cleanup error: safe `WebContentsView` destroyed handling added.
- CDP page websocket helper false timeout: browser-level `Target.attachToTarget` support added.
- Matrix runner performed invasive ChatGPT session inspection during active turns: changed to read-only worker/runtime status.
- Gemini's current `batchexecute` transport can emit several provisional requests before its final generation ID: retain the accepted fence, rebind only on final text, and ignore provisional response-end terminals. Live long-turn replay `req-aeeb16e1` now completed `snapshot → done` rather than the previous false `provider_empty` terminal.
- DeepSeek cancellation assumed a labelled native `<button>`, while the current live UI exposes a visible `DIV[role=button]` stop-square control. CDP confirmed the exact control during `accepted`; cancellation now binds only to its enabled primary/circle stop glyph, never to the visually related Send control.
- Active renderer loss had no `render-process-gone`/`destroyed` owner in `ProviderWorker`, and event-drain loss could quarantine without terminalizing the exact task. The common lifecycle owner now emits one visible `continuation_failed` `502` before quarantining, and ignores duplicate failure signals during shutdown.
- Late provider artifacts could bind to the next BackendOS task because the worker had no per-turn ingress fence. The host now drains pre-task page events, binds ChatGPT to the exact `submit()` trace ID, filters Gemini to IDs owned by the current host transport turn token, and rejects DeepSeek IDs whose request-start timestamp predates the exact submission boundary or differs from the accepted stream.
- `reconcileActiveTask()` read `this.active` after an awaited BackendOS status request. A concurrent terminal path could clear that lease and cause a `TypeError`; reconciliation now snapshots the lease and returns if it changed before the status response arrives.
- The first ingress gate implementation drained the page queue while `surface.submit()` was still awaiting. Some providers can synchronously start their browser fetch inside that call, so their valid `REQUEST_START` was discarded and became `electron_submit_ambiguous`. The worker now leaves the page queue intact while `acceptEvents=false`; pre-task queue removal remains exclusively in `surface.prepareTask()`.
- ChatGPT adapter startup/probing performed a redundant session probe (`surface.load()` already probes, then Worker probed again), and diagnostics/heartbeat calls could overlap. The adapter now reuses `load()`'s probe and coalesces concurrent `probe()` calls without changing the upstream BrowserHost's session/auth contract.
- Electron workers previously registered with `include_system_prompt=false`, which made the public route intentionally emit `turn_only` prompts and omitted initial BackendOS system/tool guidance. They now register with `include_system_prompt=true`. When their fixed worker ID receives a new Electron registration ID, `/v1/swarm/register` resets only the prompt-session cache, so a new renderer incarnation receives the initial contract without disturbing Extension/manual routing state.

### 9.1 Live failure/recovery matrix (2026-10-29)

| Cell | Fault / action | Evidence | Result |
|---|---|---|---|
| Gemini long transport correlation | Multiple current `batchexecute` requests before final ID | `req-aeeb16e1` | `snapshot → done`; no false early terminal |
| ChatGPT active cancellation | Upstream runtime cancellation | previous live replay `req-bead26ae` | `continuation_failed(cancelled, 499)` |
| Gemini active cancellation | Provider stop control | `req-cf7ec935` | `continuation_failed(cancelled, 499)` |
| DeepSeek active cancellation | CDP-observed stop-square, no BackendOS recovery fallback | `req-728d51a8` | `continuation_failed(cancelled, 499)`, SSE closed, worker idle |
| DeepSeek renderer loss while active | CDP `Page.crash` after accepted | `req-b7be6b32` | `continuation_failed(electron_renderer_lost, 502)`, SSE closed, worker quarantined, no replay |
| Quarantined-host recovery | `backend_os_supervisor.py repair --electron-only` after prior cell | owned Electron restart, then DeepSeek canary | repaired host exposes all providers idle; new DeepSeek canary streamed 6 chunks / 192 chars |
| Gemini renderer loss while active | Attempted CDP `Page.crash` matrix | `req-2d789859` | **NOT COVERED**: Gemini returned its provider quota-limit message and completed before an accepted/streaming fault point; no renderer crash was sent |
| DeepSeek stale-event isolation | CDP injects a previous-looking `DEEPSEEK_STREAM_PARTIAL` sentinel into the real page bridge during a new task | `req-dd5e8241` | **PASS**: 258 persisted records (`257 snapshot`, `1 done`), no sentinel record, normal `done`, worker idle |
| ChatGPT post-fence failure cleanup | Live canary after trace-ID ingress fencing | `req-b29fbdf9` | **PASS for visible failure cleanup**: upstream returned `server_is_overloaded`, BackendOS persisted `continuation_failed/502`, then runtime `active_browser_turns` returned to `0`; a successful post-fence ChatGPT canary remains unverified because this external attempt was overloaded |
| DeepSeek post-fence canary | New host after fence/reconciliation reload | live canary | **PASS**: 7 SSE chunks, 317 content characters, worker idle |
| Public OpenAI fixture after ingress gate | Isolated BackendOS + one Electron host + fake provider pages | `npm run test:public-chat-fixture` | **PASS**: Gemini `stream=false` returns one JSON choice; DeepSeek SSE returns `[DONE]`; no Extension fallback, one host window and worker IDs `910001/910002` |
| Live DeepSeek OpenAI modes after final reload | `stream=true`, then `stream=false` | live canary + non-stream probe | **PASS**: SSE 4 chunks / 263 chars; JSON HTTP 200 / one choice / 375 chars; worker idle after both |
| DeepSeek epoch/navigation loss | CDP `Page.reload` after accepted | `req-60f84825` | **PASS**: `continuation_failed(electron_target_replaced, 502)`, SSE terminal, worker quarantined; supervisor safely restarted the exact host; post-repair DeepSeek canary produced 5 chunks / 166 chars |
| ChatGPT adapter diagnostic concurrency | Eight concurrent host diagnostics after probe-coalescing reload | `/v1/providers/chatgpt/diagnostics` | **PASS**: eight HTTP 200 responses; ChatGPT remained authenticated/idle with zero active browser turns. This does not prove absence of all upstream BrowserHost log warnings. |
| ChatGPT short post-coalescing canary | Live upstream browser turn | `req-cdc715d8` | **NOT SUCCESSFUL, correctly visible**: canonical artifact terminal is `continuation_failed(upstream_server_error, 502)`; public SSE normalizes it as `provider_continuation_failed`; worker/runtime returned idle. This is upstream provider error provenance, not a silent migration failure. |
| Electron full prompt contract after restart | DeepSeek tool/system request, Electron-only restart, same BackendOS process, repeated request | `req-e0350808` then `req-b4e45e1b` | **PASS**: both initial turns record `include_system_prompt=true`, `is_new_tab=true`, `contract_plus_turn`, system/developer projection, and `[AVAILABLE TOOLS]` guidance; second proves registration-incarnation cache reset. |
| Local host/runtime fixture sweep | Provider, backend endpoint, BrowserHost, managed runtime, startup, runtime-bundle fixtures | npm fixture scripts | **PASS**: canonical Gemini/DeepSeek snapshot→done paths, one-host UI ownership, managed upstream runtime lifecycle, and bundled runtime start→stop all pass. Fixture listeners are cleaned; only live `3210/3220/17842` remain afterward. |

The active-renderer test is intentionally destructive to that one provider renderer. It is run only after an accepted task is correlated, and its success condition is an explicit failed terminal—not a successful response.

The public fixture has its own host (`:3224`) and explicit embedded CDP port (`:43218`), so it does not contend with the user-owned live Electron CDP endpoint (`:65355`) during matrix execution.

`npm run provenance` from `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron` records the current Electron lock and SHA-256 inventory for host files and the five pinned Gemini/DeepSeek provider assets under the versioned local snapshot. Electron no longer hashes or loads the live sibling Extension checkout at runtime. It is source provenance only, not a signed release artifact or clean-install proof.

## 10. Remaining gates

`NOT VERIFIED`:

- adversarial late-event replay after an epoch change (DeepSeek same-epoch CDP stale-event isolation is covered; Gemini and ChatGPT live variants remain open);
- active renderer-loss replay for Gemini and ChatGPT individually (the common lifecycle branch and DeepSeek live cell are covered; Gemini is currently blocked by its provider quota response, so do not generalize this to every renderer implementation);
- live Gemini current-transport/non-stream replay after its quota limit clears;
- successful (not merely visible-failure) ChatGPT post-trace-fence replay after upstream overload clears;
- clean packaging/install;
- signed artifact;
- rollback artifact;
- Extension baseline regression replay after all live patches;
- full upstream Responses tool/function/compaction/previous-response semantics in BackendOS.

The last item is intentionally outside the current route, not an accidental missing clone.

### 10.1 Packaged Electron release status

Read-only inspection of the current one-file build pipeline shows that
`build.spec`/`build_armored.py` package the BackendOS server and Extension
bundle, but do **not** package the sibling `external_electron/` module, its Electron/npm
runtime, or its vendored `codex-chatgpt-web/`. The existing `dist_armored`
artifact therefore cannot truthfully advertise the Electron host as shipped.

`start_all.bat` now fails closed only when a packaged installation explicitly
sets `BACKENDOS_ELECTRON_AUTO_START=1` and lacks the required sidecar. Default
packaged backend-only behavior remains unchanged. This prevents a silent
Electron-to-backend-only downgrade; it is not a replacement for a release
sidecar or bundled Electron distribution.

The full release decision remains open and must choose one explicit design:

1. versioned Electron sidecar next to `gpt_agent.exe`, including npm/Electron
   and vendored codex runtime; or
2. a separately installed signed Electron host with a versioned compatibility
   contract.

Until that design is built and verified on a clean machine, clean package /
install / rollback remains `NOT VERIFIED`.

## 11. Commands/evidence used

```powershell
Set-Location C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron
npm run test:contract
npm run check
npm run live-matrix
python backend_os_supervisor.py status
python backend_os_supervisor.py repair --electron-only
GET  http://127.0.0.1:3220/v1/lifecycle/status
GET  http://127.0.0.1:3220/v1/providers
GET  http://127.0.0.1:65355/json/list
```

Final live state after matrix:

```text
BackendOS :3210 — healthy
Electron  :3220 — healthy, one host window
Runtime   :17842 — owned/healthy
CDP       :65355 — active
ChatGPT   — idle/authenticated
Gemini    — idle
DeepSeek  — idle
```

> **Historical-state note:** the `:65355` line above records the state of that
> specific older matrix. It is not a Gemini/DeepSeek production requirement.
> The 2026-11-01 live audit verified that current managed Gemini/DeepSeek
> surfaces execute through Electron `webContents.debugger` directly and remain
> operational without a BackendOS-owned `:65355` listener. See
> `docs/ELECTRON_LIVE_CDP_GEMINI_DEEPSEEK_AUDIT_2026-11-01.md`.

No commit or push was performed. Existing dirty/tracked files, untracked vendor files, Extension workspace and handover history remain preserved.

### 11.1 Focused Gemini contract replay and ChatGPT availability result (2026-10-29)

The current Gemini Web `batchexecute` response can contain a valid concise
assistant answer that is shorter than the retained Extension parser's legacy
generic-text threshold.  A one-sentence request made that path observable:
the transport reached `REQUEST_START → RESPONSE_END`, but no `FINAL_TEXT` was
emitted, leaving the accepted task without a terminal stream candidate.

At the time of this historical repair, the parser change was made at the
Extension source boundary, `Chrome_Extension/sniffer-injected.js`, rather than
adding a different Electron-only parser, and Electron then loaded the generated
`Chrome_Extension/dist` artifact. That runtime coupling has since been removed:
current Electron consumes a versioned local provider-asset snapshot under
`external_electron/runtime_assets/providers/`, refreshed explicitly from the
Extension production bundle. The repaired sniffer admits a short candidate only
after decoding the provider's embedded JSON payload, still rejects framing/RPC
tokens, URLs and identifier-like metadata, and retains the existing known
Gemini answer paths.  Both source and dist framing regressions cover an
encoded current transport response containing `OK.`.

CDP on the live Gemini renderer observed the page world emitting duplicate
identical cumulative `FINAL_TEXT` events for the synthetic short fixture even
though source and dist unit framing each emit one.  That renderer interaction
is not silently propagated: `ProviderWorker` now appends a Gemini snapshot
only when cumulative text changes.  Its contract test proves a duplicate
event cannot duplicate public output.  The provider-side cause of that
renderer-only duplication remains `NOT VERIFIED`; the BackendOS stream
invariant is covered.

Live replay after an exact idle-only Electron restart:

| Provider / cell | Evidence | Result |
|---|---|---|
| Gemini full initial contract | `req-7272358d`, new Electron registration | **VERIFIED**: public `POST /v1/chat/completions` returned HTTP 200; trace recorded `include_system_prompt=true`, `is_new_tab=true`, `contract_plus_turn`, system/developer persona, one tool, initial prompt `12532` bytes and tool guidance `6011` bytes; task emitted `snapshot → done`, and worker `910001` returned idle. The provider response was its 82-character quota-limit message, so normal model-content quality after quota reset remains **NOT VERIFIED**. |
| Gemini concise-response parser | Source + obfuscated `dist` framing regression; post-restart CDP renderer probe | **VERIFIED at the adapter boundary**: decoded `batchexecute` `OK.` produces `FINAL_TEXT` in both inputs and in the live renderer. The worker deduplicates renderer-identical cumulative events. Live normal short-answer replay is **BLOCKED** by the above Gemini quota limit. |
| ChatGPT public OpenAI non-stream | `req-cd2b6720`, then one bounded retry `req-e7ac9a28` | **NOT VERIFIED for successful content**: both calls reached the untouched upstream Responses runtime and terminalized visibly (`server_is_overloaded` then `upstream_server_error`, both 502). BackendOS did not hang or silently fallback; worker/runtime returned idle with zero active browser turns and runtime probe then reported authenticated. The public response correctly surfaced an OpenAI-shaped error. |

This cell proves failure semantics and cleanup, not a successful current
ChatGPT OpenAI-compatible response.  Do not mark the ChatGPT success gate
complete until the upstream service accepts a turn and a fresh
`/v1/chat/completions` request returns a non-empty JSON choice.

### 11.2 Runtime trace after shared-settings UX (2026-10-29)

The real runtime trace after the Electron control-plane settings update found
one provider-specific terminal bug and one lifecycle cleanup race:

| Cell | Evidence | Result |
|---|---|---|
| DeepSeek real canary | `live-canary`, worker `910002` | **PASS**: HTTP/SSE content, 3 chunks, worker idle and no residual task |
| Gemini before fence | active task `req-9927c6ac`, CDP page bridge | **FAIL reproduced**: `REQUEST_START → RESPONSE_END` with no `FINAL_TEXT` left the worker `accepted/provisional` and the canary waiting |
| Gemini bounded terminal fence | external Electron commit `e686678`, contract `26/26`, replayed canary | **PASS for failure visibility/cleanup**: same empty candidate now persists `continuation_failed(provider_empty,502)`; worker returns idle instead of remaining stuck. Normal model content is still provider/quota dependent. |
| ChatGPT real canary | `req-5f05ff73`, current upstream page | **BLOCKED by upstream challenge**: `cloudflare_challenge_detected/not_reloaded`, `authenticated=false`, no visible composer; exact recovery cancel returned HTTP success and worker/runtime cleaned. |
| ChatGPT cancellation settle fence | orphaned runtime turn after `req-f82a450c` exact cancel | **PATCHED**: `CodexChatGPTSurface.cancel()` now waits up to 5 seconds for managed runtime `/healthz` to report `active_browser_turns=0` and `active_http_turns=0`, returning `runtime_idle` evidence; commit `7fcbc6f` and contract `26/26`. |
| Electron restart cleanup | `restart --electron-only` stale process trace | **FIXED in root source, uncommitted**: supervisor now falls back to its exact `electron.json`/`backend.json` PID with marker validation when Windows listener PID scans are empty; stop→start recovery returned all providers idle and watchdog healthy. |

The repeated DevTools `:65355` bind warnings and ChatGPT session-inspection
rejections in `electron.stderr.log` are historical/upstream evidence from the
restart/challenge period. They are not evidence that shared bridge-settings
read/write is broken; the current settings round-trip and provider health are
separate verified cells.

### 11.3 Current Gemini/DeepSeek live CDP audit (2026-11-01)

The current profile was replayed from `start_backend.bat` and audited through
the internal Electron CDP boundary. DeepSeek passed real streaming, non-stream
and cancellation cells. Gemini passed routing/send, quota-text transport,
non-stream assembly and active cancellation, but a normal successful answer is
currently blocked by the provider quota; an earlier real task in the same audit
did terminalize as `provider_empty` after the UI was visibly generating.

This means the Gemini success gate remains open: the quota response proves that
the current `batchexecute` adapter can emit `FINAL_TEXT` for at least one payload
shape, but it does not prove that every successful-generation payload shape is
covered. No new parser fallback was added without a successful post-quota body
to reproduce the defect.

The same audit also corrected the model-discovery claim: Gemini currently mixes
model entries with thinking-effort menu labels, and DeepSeek currently returns
an empty list. Full commands, task IDs, event counts and acceptance accounting
are recorded in
`docs/ELECTRON_LIVE_CDP_GEMINI_DEEPSEEK_AUDIT_2026-11-01.md`.
