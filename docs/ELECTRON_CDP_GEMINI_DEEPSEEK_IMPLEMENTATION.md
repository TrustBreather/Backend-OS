# BackendOS Electron/CDP Provider Host — Gemini và DeepSeek

**Trạng thái tài liệu:** implementation history/baseline; HostDriver boundary supersedes routing details as of 2026-10-31
**Workspace:** `backend-os-kernel-integrated`
**Branch:** `codex/electron-cdp-browser-host-g0-g2`
**Phạm vi:** Electron + CDP provider host cho Gemini Web và DeepSeek Web, giữ BackendOS làm control plane và giữ Chrome Extension làm fallback/behavioral baseline.

Tài liệu này là bản thực thi cụ thể hóa cho mục tiêu Electron/CDP hai provider và được giữ làm lịch sử/evidence. Ranh giới routing/lifecycle hiện hành nằm ở [HOST_DRIVER_ARCHITECTURE.md](HOST_DRIVER_ARCHITECTURE.md). Khi chi tiết route ownership trong tài liệu này khác HostDriver source hiện tại, tài liệu HostDriver + current source có precedence. [ELECTRON_CDP_MULTI_PROVIDER_BROWSER_HOST_PLAN.md](ELECTRON_CDP_MULTI_PROVIDER_BROWSER_HOST_PLAN.md) vẫn được giữ nguyên như lịch sử kiến trúc và các gate tổng quát.

As of 2026-11-01, ordinary Electron ChatGPT is also a managed provider and defaults to the Electron-owned `electron_dom` surface. The self-contained vendored `external_electron/third_party/codex-chatgpt-web/6.1.17/full` tree remains pinned for the optional `codex_runtime`/Hub lane, but is no longer required for basic ChatGPT inject/send/stream. See [ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md](ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md). No separate upstream checkout is required.

## 1. Kết luận kiến trúc

BackendOS hiện tại đã là control plane chính. Electron không được trở thành một BackendOS thứ hai và không được tự thực thi tool/file/shell. Electron chỉ sở hữu browser process, browser profile, CDP target, provider DOM/network adapter và vòng đời của provider surface.

Đường đi mới:

```text
OpenAI-compatible client
  → BackendOS /v1/chat/completions
  → GatewayPipeline / PromptBuilder
  → HostDriver route resolution
  → KernelDispatcher
  → persisted Swarm task (submit_enabled=false)
  → Electron provider worker (registered in BackendOS)
  → Electron BrowserWindow + CDP/debugger
  → Gemini Web hoặc DeepSeek Web
  → provider stream adapter
  → /v1/swarm/streams/append
  → BackendOS canonical parser/stream/persistence/terminal fence
  → OpenAI-compatible SSE hoặc JSON
```

Các invariant bắt buộc:

1. BackendOS là owner duy nhất của public request, prompt policy, task ID, parser, stream persistence, terminal fence, approval, Hub và MCP.
2. Electron là một worker transport có lease rõ ràng; Electron không tạo Hub, scheduler, parser hay tool executor mới.
3. Mỗi provider có profile và surface riêng. Gemini và DeepSeek không dùng chung page, cookie jar, CDP target hoặc active-turn state.
4. Một task chỉ được submit một lần trong lease hiện hành. Timeout sau submit là trạng thái ambiguous; không tự động gửi lại.
5. Extension cũ vẫn tồn tại và mặc định vẫn là transport đang hoạt động. Electron provider route chỉ hoạt động khi feature flag và provider mode được bật rõ ràng.
6. Không fallback ngầm giữa Gemini và DeepSeek. Nếu provider được chọn không sẵn sàng, trả lỗi có cấu trúc.
7. Normal completion không gọi `/v1/swarm/external/harvest`; host ghi stream bằng `/v1/swarm/streams/append` và kết thúc bằng `/v1/swarm/streams/complete`.
8. MCP, native Codex, Cline và secure MCP tunnel không phải dependency để text completion qua Gemini/DeepSeek hoạt động.

## 2. Evidence hiện hành và giới hạn

### 2.1 Evidence đã xác nhận từ BackendOS

Các source anchor sau đã được đọc trong workspace hiện hành:

| Boundary | Source anchor | Ý nghĩa đã xác nhận |
|---|---|---|
| Public API | `openai_bridge.py:chat_completions` | Request đi qua authenticate, tool/plugin resolution, message normalization, PromptBuilder, KernelDispatcher và StreamOrchestrator |
| Task creation | `bridge_core/pipeline/kernel_dispatcher.py` | Normal chat enqueue là task `submit_enabled=false`, idempotent theo `client_job_id` |
| Target selection | `bridge_core/hosts/__init__.py`, `extension_driver.py`, `electron_driver.py` | New work dùng settings; existing tab dùng persisted `registration_kind`. Extension giữ manual Client/auto-provision baseline; Electron chỉ chọn worker Electron đúng provider |
| Compatibility seam | `openai_bridge.py:get_target_tab_id` | Wrapper/orchestration seam cho caller cũ; không phải owner mới của Electron-vs-Extension policy |
| Prompt ownership | `bridge_core/pipeline/prompt_builder.py` | Prompt/backend policy được xây trước khi enqueue; Electron không tự tạo system/tool prompt |
| Stream persistence | `swarm/endpoints.py` + `jobs/manager.py` | Task stream phải được ghi authoritative trước; terminal fence chặn event late |
| Client-visible stream | `bridge_core/pipeline/stream_orchestrator.py` | SSE/non-stream đều đọc cùng task stream và giữ terminal semantics hiện tại |
| Worker registration | `swarm/endpoints.py:/v1/swarm/register` | Worker có `tab_id`, `role`, `provider`, `stream_external_enabled`, `registration_kind` và heartbeat/pending-task contract |
| Task polling | `swarm/endpoints.py:/v1/swarm/pending_tasks` | Worker có thể claim FIFO task theo numeric `tab_id` |
| Stream write | `swarm/endpoints.py:/v1/swarm/streams/append` | Host có thể ghi `snapshot`, `delta`, `retrying`, `continuation_failed`, `done` cho task đã claim |
| Task release | `swarm/endpoints.py:/v1/swarm/streams/complete` | Host phải ACK đúng `task_id` và owner tab; không release task khác |

### 2.2 Evidence đã xác nhận từ Chrome Extension

Extension hiện là behavioral baseline, không phải code để copy nguyên xi vào Electron:

| Provider | Source | Behavior được reuse |
|---|---|---|
| Gemini | `providers/gemini.provider.js` | URL `https://gemini.google.com`, capability stream sync, page-world bridge |
| Gemini | `gemini-dom-module.js` | Composer discovery, rich-text injection, live send-button refresh, one canonical click, bounded readiness |
| Gemini | `sniffer-injected.js` | Hook fetch response `StreamGenerate`, parse framed response, cumulative candidate, `REQUEST_START`/`FINAL_TEXT`/`RESPONSE_END` |
| Gemini | `providers/gemini/gemini-sniffer-bridge.js` | Interim title/placeholder filtering, snapshot/done/continuation_failed decision |
| DeepSeek | `providers/deepseek.provider.js` | URL `https://chat.deepseek.com`, DOM + page-world monitor capability |
| DeepSeek | `deepseek_prompt_injector.js` | Textarea discovery, React-compatible text injection, send button discovery, optional image path, bounded submit |
| DeepSeek | `deepseek_stream_monitor.js` | XHR/fetch response capture, typed THINK/RESPONSE accumulation, terminal UI barrier, failure and continuation transport |
| DeepSeek | `providers/deepseek/deepseek-monitor-bridge.js` | Snapshot output, Continue policy, task-bound terminal and retry semantics |

Đây là source evidence. Nó chưa phải live Electron proof. Live proof vẫn cần chạy trên profile cô lập, authenticated bởi user và có log provenance.

### 2.3 Evidence chưa đủ

Các claim sau vẫn phải giữ `NOT VERIFIED` cho tới khi runtime test thực tế:

- Electron có thể load authenticated Gemini/DeepSeek profile trên máy sạch.
- CDP target không bị thay đổi hoặc bị provider redirect trong lúc task active.
- Gemini `REQUEST_START → FINAL_TEXT → RESPONSE_END` và DeepSeek `STREAM_PARTIAL → STREAM_CAPTURED` tương ứng đúng với task BackendOS.
- Cancellation/restart/timeout không để lại task stuck hoặc stream late.
- Provider UI selectors vẫn đúng sau reload/locale/account variation.
- Built Electron artifact, license notices, source digest và clean install đã được chứng minh.

Không được biến source presence, unit test hoặc process health thành live integration proof.

## 3. Ownership và topology triển khai

### 3.1 Các process

```text
BackendOS Python process :3210
  ├─ public OpenAI-compatible API
  ├─ SwarmEngine + persisted state
  ├─ canonical stream/parser/terminal owner
  └─ optional Electron host client/route policy

Electron Browser Host :3220 (loopback only)
  ├─ main process / host API
  ├─ Gemini BrowserWindow + persistent partition
  ├─ DeepSeek BrowserWindow + persistent partition
  ├─ CDP debugger attach per window
  └─ provider adapters and bounded event buffers
```

V1 không yêu cầu một Electron process duy nhất cho mọi provider. Một host có thể quản lý hai BrowserWindow, nhưng mỗi provider phải có `partition`, `surface_id`, `epoch` và active-turn lock riêng. Nếu một provider bị crash, chỉ provider đó bị quarantine/restart.

### 3.2 Electron worker identity

Electron host đăng ký một worker số cho mỗi provider. Các ID mặc định chỉ là namespace local và phải configurable:

```json
{
  "gemini": 910001,
  "deepseek": 910002
}
```

Registration contract:

```json
{
  "tab_id": 910001,
  "role": "electron_gemini",
  "provider": "gemini",
  "registration_kind": "electron",
  "stream_external_enabled": true,
  "include_system_prompt": true,
  "registration_id": "host-instance-uuid:gemini:epoch"
}
```

`tab_id` không phải browser tab ID và không được dùng để giả lập Chrome Extension tab. Nó là worker identity để tái sử dụng queue/stream contract hiện có. Electron host phải giữ `registration_id` để stale process không được ghi event sau restart.

### 3.3 BackendOS route policy

Thêm policy có default fail-safe:

```text
electron_browser_host_enabled = false
electron_provider_mode = "extension"
```

Các mode hợp lệ:

- `extension`: route hiện tại, không gọi Electron.
- `electron`: route provider đã chọn vào Electron worker; nếu worker không sẵn sàng thì trả lỗi, không fallback ngầm.
- `dual_shadow`: reserved, hiện chưa implement và phải bị reject có cấu trúc; không được âm thầm rơi về `extension`.

`preferred_provider` vẫn giữ vai trò provider selection hiện tại. Khi `electron_provider_mode=electron`, provider được hỗ trợ là `gemini`, `deepseek` hoặc `chatgpt`; giá trị khác bị reject có cấu trúc. `chatgpt` chỉ được chọn khi host đã khởi động và kiểm tra được bundled `codex-chatgpt-web` runtime cùng embedded BrowserHost.

## 4. Local host control contract

Electron host mở HTTP loopback authenticated bằng bearer token. Không bind `0.0.0.0`, không expose token vào page, console hoặc task prompt.

### 4.1 Health

`GET /healthz`

Response chỉ mô tả process/host lifecycle, không claim provider login:

```json
{
  "status": "ok",
  "host_instance_id": "...",
  "protocol_version": 1,
  "providers": {
    "gemini": {"state": "ready|starting|busy|quarantined|unavailable"},
    "deepseek": {"state": "ready|starting|busy|quarantined|unavailable"}
  }
}
```

`ready` chỉ được trả cho provider khi page URL đúng, CDP attach thành công, adapter installed và composer probe thành công. Process sống một mình chỉ là `starting` hoặc `unavailable`.

### 4.2 Provider status

`GET /v1/providers`

Response không chứa cookie, token, prompt, response text hoặc localStorage:

```json
{
  "providers": [
    {
      "id": "gemini",
      "worker_tab_id": 910001,
      "surface_id": "gemini:main",
      "epoch": 3,
      "registered": true,
      "authenticated": "unknown|yes|no",
      "composer_ready": true,
      "active_task_id": null
    }
  ]
}
```

### 4.3 Turn lifecycle

BackendOS normal path dùng queue/stream contract. Host không cần public `POST /turn` cho client; host poll task từ BackendOS:

```text
register
  → heartbeat
  → GET /v1/swarm/pending_tasks?tab_id=<worker_tab_id>
  → claim task
  → adapter.prepare
  → adapter.submit_once
  → provider events
  → POST /v1/swarm/streams/append
  → POST /v1/swarm/streams/complete
```

Task payload bắt buộc giữ nguyên:

```json
{
  "task_id": "req-xxxxxxxx",
  "prompt": "BackendOS-built prompt",
  "mission_id": "ext:...",
  "submit_enabled": false,
  "pressEnter": true
}
```

Host không được thay prompt, thêm tool instruction, tự chạy tool hoặc chuyển `submit_enabled=false` thành harvest.

### 4.4 Provider event envelope

Event nội bộ của host:

```json
{
  "protocol_version": 1,
  "host_instance_id": "...",
  "provider": "gemini",
  "worker_tab_id": 910001,
  "surface_id": "gemini:main",
  "epoch": 3,
  "lease_id": "...",
  "task_id": "req-xxxxxxxx",
  "provider_stream_id": "gemini-generation-...",
  "phase": "prepared|send_activated|accepted|streaming|terminal|failed|cancelled",
  "kind": "snapshot|delta|retrying|continuation_failed|done",
  "text": "...",
  "ts": 0
}
```

BackendOS chỉ nhận `kind` được schema cho phép. `timeout` là local terminal state của BackendOS, không được gửi như public append kind nếu schema không chấp nhận.

`send_activated` chỉ có nghĩa adapter đã gọi hành động gửi. `accepted` chỉ được phát khi provider evidence xác nhận request đã bắt đầu/được UI/network chấp nhận. Hai phase không được gộp.

## 5. CDP host implementation

### 5.1 Electron main boundary

Electron main chịu trách nhiệm:

- tạo `BrowserWindow` với `contextIsolation=true`, `nodeIntegration=false`, sandbox phù hợp;
- dùng `partition= persist:backendos-gemini` và `persist:backendos-deepseek` riêng;
- load đúng provider URL;
- attach `webContents.debugger` cho target của chính BrowserWindow;
- inject adapter script sau `did-finish-load` và sau navigation;
- serialize command theo provider;
- phát hiện renderer crash/navigation/target loss;
- quarantine lease và báo lỗi nếu target đổi epoch;
- đóng/restart chỉ child window của host.

Electron main không đọc cookie, không chạy shell từ page, không cấp Node API vào renderer và không cho adapter arbitrary CDP target.

### 5.2 Adapter API

```ts
interface ProviderAdapter {
  readonly providerId: "gemini" | "deepseek";
  readonly contractVersion: 1;

  install(surface: Surface): Promise<InstallResult>;
  probe(surface: Surface): Promise<ProbeResult>;
  submit(surface: Surface, task: ProviderTask): Promise<SubmitEvidence>;
  cancel(surface: Surface, task: ActiveTask): Promise<CancelEvidence>;
  onEvent(handler: (event: ProviderEvent) => void): () => void;
  dispose(): Promise<void>;
}
```

Adapter không được trả `success=true` chỉ vì `evaluateJavaScript` chạy xong. `submit` phải trả evidence `send_activated`; `accepted` chỉ sau marker UI/network phù hợp.

### 5.3 Gemini adapter

Gemini adapter phải reuse behavior đã có, với ba lớp:

1. Composer layer: selectors và text commit từ `gemini-dom-module.js`; chỉ một canonical `button.click()` và bounded fallback nếu contract cho phép.
2. Page-world network layer: parser từ `sniffer-injected.js` cho endpoint `StreamGenerate`, giữ cumulative snapshots và generation ID.
3. Host bridge layer: thay `window.postMessage`/Chrome runtime bằng event buffer có `task_id`, `lease_id`, `epoch` do host cấp.

Gemini terminal rules:

- `REQUEST_START` bind generation với current task;
- `FINAL_TEXT` chỉ được emit khi generation còn active và text candidate không phải interim title/placeholder;
- `RESPONSE_END` kết thúc generation; nếu task-bound nhưng không có candidate, gửi `continuation_failed`/typed error, không silently drop;
- không dùng DeepSeek retry policy cho Gemini;
- không gửi harvest cho normal completion.

### 5.4 DeepSeek adapter

DeepSeek adapter phải reuse:

1. Composer/injection behavior từ `deepseek_prompt_injector.js`;
2. XHR/fetch stream capture và typed THINK/RESPONSE từ `deepseek_stream_monitor.js`;
3. task-bound Continue gate từ `providers/deepseek/deepseek-monitor-bridge.js` chỉ khi provider UI thực sự hiển thị Continue và policy của task cho phép.

DeepSeek rules:

- prompt text không được ghi trực tiếp vào network request từ Electron; phải đi qua page composer như Extension baseline;
- `responseText` và `thinkingText` phải giữ distinction; không lấy `fullText` hai lần;
- partial thường là cumulative `snapshot`, không chuyển tùy tiện thành delta;
- Continue là provider-specific recovery, không áp dụng cho Gemini;
- sau `submit_activated` nhưng trước khi biết request accepted, không retry tự động;
- terminal failure phải ghi rõ `terminalReason`/HTTP status nếu có, không biến failure thành assistant text.

Electron parity detail for the current implementation:

- Electron cũng load `deepseek_main_world_inject.js` từ Extension baseline. Khi
  `continueVisibleAtTerminal=true` trên đúng active task và chưa có
  `responseText` authoritative, `ProviderWorker` ghi một event `retrying`,
  giữ nguyên lease/task, chờ policy bounded (`attempt`, `retry_after_ms`,
  `retry_window_ms`, `retry_mode`) rồi gọi MAIN-world `REGENERATE` trên đúng
  warning control.
- `ProviderSurface.retryDeepSeek()` chỉ nhận visible/enabled warning path hoặc
  retry label, gắn `data-swarm-deepseek-regenerate-action-id`, rồi chạy lại
  plaintext main-world handler. Nó không click retry stale ngoài task scope.
- Nếu action không dispatch được, task terminalizes thành
  `continuation_failed/interaction_failed`; nếu stream mới xuất hiện, worker
  rebinds `providerStreamId` trong cùng lease và tiếp tục normal
  `PARTIAL → CAPTURED → done`. Gemini không dùng nhánh này.
- Controlled live evidence: `tests/live-deepseek-retry-case.js` đã bắt real
  stream id, thấy `retrying(attempt=1)`, xác nhận một regenerate click, rồi
  cancel exact task về `cancelled/499` và worker `idle`. Natural provider
  rendering của retry button sau đó cũng được replay bằng
  `tests/live-deepseek-natural-retry-case.js`: CDP chỉ block hai transport
  paths, real warning control xuất hiện (`max_retry_control_count=1`), có hai
  request completion và task kết thúc `done`/SSE `[DONE]`, không tạo DOM giả
  hoặc synthetic stream event.

## 6. Lease, state machine và recovery

### 6.1 State

```text
UNREGISTERED
  → STARTING
  → PAGE_READY
  → AUTH_UNKNOWN / AUTHENTICATED / AUTH_REQUIRED
  → IDLE
  → CLAIMED
  → PREPARED
  → SEND_ACTIVATED
  → ACCEPTED
  → STREAMING
  → TERMINAL
  → IDLE
```

Failure states: `BUSY`, `AUTH_REQUIRED`, `TARGET_LOST`, `PROVIDER_BLOCKED`, `QUARANTINED`, `FAILED`.

### 6.2 Lease invariants

- Mỗi provider có tối đa một active task.
- Event phải match `host_instance_id + worker_tab_id + surface_id + epoch + lease_id + task_id`.
- Event từ epoch cũ bị bỏ qua trước khi chạm BackendOS.
- Nếu task đã có terminal fence, late event không được append.
- Nếu cancel xảy ra trước submit, host không click.
- Nếu cancel xảy ra sau submit nhưng trước accepted, host dừng quan sát và báo ambiguous; không retry.
- Nếu renderer crash trong stream, host gửi terminal failure nếu còn owner; sau đó quarantine provider surface và restart có bounded backoff.
- Restart host không được claim lại task cũ mà không có reconciliation với `/v1/swarm/jobs/status` và stream terminal.

### 6.3 Cancellation

Cancellation flow:

```text
BackendOS cancel/request disconnect
  → mark local task cancellation intent
  → host receives cancel/reconciles task
  → adapter aborts observer / provider UI stop where safe
  → one terminal event
  → /v1/swarm/streams/complete exact owner
```

CDP `Page.stopLoading` hoặc browser close không được gọi như generic cancel nếu có thể làm mất evidence. Provider-specific stop control chỉ được dùng khi selector và ownership còn hợp lệ.

### 6.4 BackendOS owner reconciliation

Trong khi một provider task đang active, Electron host poll `GET /v1/swarm/jobs/status`. Nếu BackendOS còn trả `assigned`, `assigned_stuck` hoặc trạng thái tương đương thì host giữ nguyên lease. Nếu request trả `404`/missing, BackendOS đã mất task owner hoặc đã dựng terminal fence; host gọi provider stop control best-effort, giải phóng local lease và không gửi thêm `snapshot`, `done`, `continuation_failed` hoặc retry cho task đó. Lỗi mạng không được diễn giải thành missing task.

## 7. BackendOS integration work orders

### BO-01 — Settings and route policy

Thêm settings normalized, default OFF:

```json
{
  "electron_browser_host_enabled": false,
  "electron_provider_mode": "extension",
  "electron_browser_host_url": "http://127.0.0.1:3220",
  "electron_provider_worker_ids": {
    "gemini": 910001,
    "deepseek": 910002
  }
}
```

Host bearer token chỉ nằm trong env của Electron launcher (`BACKENDOS_ELECTRON_HOST_TOKEN`); không persist vào `bridge_settings.json`, docs hoặc logs. BackendOS route chọn worker dựa trên registration/heartbeat contract; nếu không có worker hợp lệ thì fail closed với `electron_provider_unavailable`.

### BO-02 — Worker selection

Current implementation đóng selection policy trong HostDriver boundary, không
rải `if electron` vào parser, `PromptBuilder`, `KernelDispatcher` hoặc
`SwarmEngine`:

- `extension`: giữ nguyên manual Client → bridge worker → auto-provision.
- `electron`: chọn registered `registration_kind=electron` với provider đúng `preferred_provider`; nếu không có thì HTTP 503 `electron_provider_unavailable`.
- explicit `backend-os-tab-N`: giữ nguyên explicit route và quarantine check; không override bằng Electron.
- `electron` không được tự động thay manual Client khi mode là `extension`.
- Với tab đã register, persisted `registration_kind` thắng settings hiện hành;
  đổi feature flag không được migrate work đang chạy sang host khác.

### BO-03 — Electron worker registration

Không cần tạo scheduler mới. Host đăng ký qua `/v1/swarm/register`, heartbeat, poll `/v1/swarm/pending_tasks`, append stream và complete exact task. BackendOS chỉ cần nhận diện registration kind và provider khi chọn route.

### BO-04 — Stream compatibility

Host phải gửi event qua existing schema. BackendOS là nơi normalize `snapshot`, `done`, `continuation_failed`, timeout và OpenAI projection. Không thêm parser thứ hai trong Electron.

### BO-05 — Error contract

Các lỗi tối thiểu:

| Code | Khi nào |
|---|---|
| `electron_host_unavailable` | Host không health/loopback auth fail |
| `electron_provider_unavailable` | Provider worker chưa register/đã quarantine |
| `electron_auth_required` | Page cần login/MFA/consent |
| `electron_target_lost` | CDP target/window/epoch mất |
| `electron_submit_ambiguous` | Đã gọi submit nhưng chưa chứng minh accepted |
| `electron_provider_rejected` | Provider trả lỗi/blocked/invalid state |
| `electron_stream_terminal_missing` | Provider kết thúc nhưng không có terminal evidence |
| `electron_task_ownership_conflict` | Event/task/lease owner mismatch |

Không đổi các lỗi này thành silent fallback hoặc generic success.

## 8. Test strategy

### 8.1 Unit/contract

- Provider registry và settings normalization.
- Host token/loopback validation.
- Worker registration payload và provider ID validation.
- Lease/epoch/task correlation.
- Gemini frame parser fixtures từ sanitized provider events.
- DeepSeek typed THINK/RESPONSE fixtures và dedup.
- Snapshot/done/continuation_failed mapping.
- Late event after terminal fence.
- Duplicate submit and concurrent provider task rejection.

### 8.2 Cross-layer simulated

Fixture bắt buộc:

```text
pending task
  → host adapter event sequence
  → POST /v1/swarm/streams/append fixture/server
  → durable stream NDJSON
  → StreamOrchestrator parser
  → client-visible OpenAI output
```

Test chỉ kiểm tra host trả `200` hoặc page DOM có text là chưa đủ.

### 8.3 Controlled live

Mỗi provider cần một run riêng trên profile Electron riêng:

1. Start BackendOS source từ commit đang test.
2. Start Electron host từ cùng source/digest.
3. Authenticate manually trong profile cô lập; không ghi cookie/token.
4. Probe URL, composer, CDP target và registration.
5. Gửi một text turn.
6. Ghi `send_activated`, `accepted`, provider stream ID, task ID, terminal và client response.
7. Test cancel trước send và trong stream.
8. Test renderer restart/recovery với task không terminal.
9. Kiểm tra process/port/temp cleanup.

Kết quả phải ghi command, exit code, commit/digest, config/profile ID, assertion marker và log path. Nếu không có profile/auth phù hợp, trạng thái là `BLOCKED`, không phải PASS.

### 8.4 Isolated CDP provider fixture — evidence đã chạy

`npm run test:provider-fixture` trong sibling module `external_electron` chạy Electron thật với:

- hai local provider pages giả lập Gemini và DeepSeek;
- hai profile partition riêng trong temporary user-data;
- fake BackendOS HTTP contract cho register, pending task, stream append và complete;
- Extension-derived `gemini-dom-module.js`, `sniffer-injected.js`, `deepseek_prompt_injector.js` và `deepseek_stream_monitor.js`;
- process/profile cleanup assertion.

Kết quả hiện tại:

```text
status: pass
gemini: snapshot → done
deepseek: snapshot → done
temporary profile/process cleanup: pass
```

Fixture này chứng minh Electron/CDP injection, provider event bridge, lease task handling và BackendOS stream HTTP shape ở mức controlled simulation. Nó **không** chứng minh login thật, provider acceptance thật, UI drift ngoài fixture, production BackendOS parser output hoặc account policy. Các claim đó vẫn cần controlled authenticated canary riêng.

### 8.5 Real BackendOS Swarm-router fixture — evidence đã chạy

`npm run test:backend-endpoint-fixture` chạy một HTTP process riêng dùng trực tiếp:

- `swarm/endpoints.py`;
- `SwarmRegisterRequest`/`SwarmStreamAppendRequest`/`SwarmStreamCompleteRequest`;
- fresh `SwarmEngine` với persistence directory tạm;
- `jobs.manager.append_stream_log` và NDJSON stream directory tạm;
- Electron host thật và hai local provider pages.

Kết quả:

```text
status: pass
gemini: snapshot(delta_length=84) → done(text_length=84) → complete
deepseek: snapshot(delta_length=86) → done(text_length=86) → complete
temporary BackendOS state/stream directory cleanup: pass
```

BackendOS cố ý persist non-terminal cumulative snapshots dưới dạng `text=""` + `delta=<new content>`; fixture assert cả hai representation đúng cách. Đây là evidence thật cho Swarm registration/task/stream/terminal owner, nhưng chưa phải full `/v1/chat/completions` parser/SSE run và chưa phải authenticated provider canary.

### 8.6 Public completion fixture — evidence đã chạy

`npm run test:public-chat-fixture` chạy cùng loại isolated real-router fixture nhưng include thêm `openai_bridge.router`, nên exercise đầy đủ hơn:

```text
POST /v1/chat/completions
  → GatewayPipeline authentication/request parsing
  → MessageNormalizer / PromptBuilder
  → HostDriver route resolution (`get_target_tab_id` compatibility seam)
  → KernelDispatcher enqueue
  → real Swarm pending task
  → Electron/CDP provider adapter
  → real Swarm stream append/complete
  → StreamOrchestrator
  → client-visible JSON hoặc SSE
```

Kết quả hiện tại:

```text
status: pass
Gemini: model=backend-os-browser, stream=false, OpenAI JSON choices=1
DeepSeek: model=backend-os-tab-910002, stream=true, SSE [DONE]=present
```

Fixture dùng local provider pages và temporary BackendOS state/settings; không chứng minh authenticated provider account, nhưng đã exercise public completion route, non-stream projection và SSE projection cùng với Electron transport.

### 8.7 Source provenance manifest — evidence đã chạy

Host package pins Electron exactly at `38.8.6`. Command:

```powershell
npm run provenance trong `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`
```

The manifest hashes `package.json`, `package-lock.json`, every host `src/**/*.js` file and the exact pinned provider assets consumed by the adapters. Electron runtime no longer resolves `Chrome_Extension/dist` or the Extension source checkout. The production Extension bundle is only an explicit sync source used to create a new versioned snapshot under `external_electron/runtime_assets/providers/`; normal runtime and provenance operate solely on that local snapshot:

```text
gemini-dom-module.js
sniffer-injected.js
deepseek_prompt_injector.js
deepseek_stream_monitor.js
```

Current reused-Extension SHA-256 values:

| Input | SHA-256 |
|---|---|
| `dist/gemini-dom-module.js` | `167fab5907520ff10f9e6f29006ff765978a7cefda17ddcf00f0c7a3cb054d59` |
| `dist/sniffer-injected.js` | `6e96c96a3d5c5209cc720f4152e0ed0dbcd0fb2530879250045c24cfdb437088` |
| `dist/deepseek_prompt_injector.js` | `3467843bd6eda838af2a65d4d953e0d65cbef63f1cde716d0fe23a552aecaae3` |
| `dist/deepseek_stream_monitor.js` | `c266b9f68af4e0760888b39bdf0969c7bc4ddabe39bcf16e0b03194970e60cf0` |

This proves source-input provenance for the current workspace. It does not by itself prove a signed production installer or clean-machine rollback.

### 8.8 Authenticated live provider canary — evidence đã chạy

Sau khi user login thủ công trong hai Electron persistent profiles, operator canary đã chạy trên BackendOS đang lắng nghe `127.0.0.1:3210` và Electron host `127.0.0.1:3220`, dùng explicit worker model để tránh đổi default routing:

```text
Gemini:
  worker 910001
  task req-86a02782
  snapshot(delta_length=61) → done(text_length=61)
  SSE chunks=2, [DONE]=present
  worker state after run: idle

DeepSeek:
  worker 910002
  task req-23ba393e
  10 snapshots → done(text_length=461)
  SSE chunks=7, [DONE]=present
  worker state after run: idle
```

Không có raw prompt/response được ghi vào report. Stream artifacts chỉ dùng request ID, kind và độ dài.

Trong quá trình live test, Gemini failure đầu tiên được phân loại đúng là `provider_continuation_failed`, không phải PASS giả từ marker `[DONE]`. CDP diagnostics xác định Gemini Web hiện dùng `/_/BardChatUi/data/batchexecute`, trong khi Extension sniffer cũ chỉ match `StreamGenerate`. Host đã thêm one-shot compatibility transport dùng lại `GeminiStreamProcessor`, giữ nguyên Extension parser và restore fetch wrapper sau response. Host cũng thêm fallback UI postcondition bounded khi `GeminiDOM.injectAndSend()` trả false nhưng DOM đã chứng minh generation bắt đầu.

## 9. Rollout và rollback

Rollout theo provider, không bật cả hai cùng lúc:

```text
settings OFF
  → host health/probe only
  → Gemini canary với explicit electron mode
  → Gemini rollback/compare
  → DeepSeek canary với explicit electron mode
  → DeepSeek rollback/compare
  → optional default sau live evidence
```

Rollback an toàn:

1. Đặt `electron_provider_mode=extension`.
2. Đặt `electron_browser_host_enabled=false`.
3. Giữ Extension và worker registrations; không xóa profile.
4. Dừng Electron child process theo PID/run ID của host.
5. Nếu task đang ambiguous, quarantine task/provider và báo operator; không tự gửi lại.

Không migration wire/persistence cũ nếu chưa có schema migration. Không xóa Extension trong phase này.

## 10. Definition of Done

### Documentation

- [x] Ownership, source anchors, provider behavior và route policy được ghi rõ.
- [x] Gemini/DeepSeek CDP contract và rollback được định nghĩa.
- [x] Exact source digest manifest cho host và pinned Gemini/DeepSeek provider assets.
- [ ] Signed production artifact digest/build provenance.

### Implementation

- [x] Electron host package có main process, profiles, loopback auth và provider workers — source/contract evidence.
- [x] Gemini adapter dùng behavior/parser từ Extension và chạy qua narrow Electron shim, không cần `chrome.runtime` của Extension — source/contract evidence.
- [x] DeepSeek adapter dùng behavior/monitor từ Extension và chạy qua narrow Electron shim, không cần `chrome.runtime` của Extension — source/contract evidence.
- [x] BackendOS route/registration hỗ trợ Electron mode, default OFF — focused Python evidence.
- [x] Stream/cancel/terminal path được viết để đi qua BackendOS canonical owner — source/contract evidence; live proof còn mở.
- [x] Active-task reconciliation dừng provider khi BackendOS owner mất — source/fixture evidence; real client-disconnect canary còn mở.

### Verification

- [x] Unit/contract tests pass với relevant assertions.
- [x] Isolated Electron/CDP provider fixture replay pass cho cả Gemini và DeepSeek; fixture backend là simulated contract.
- [x] Real BackendOS Swarm router/Engine/NDJSON fixture pass cho cả Gemini và DeepSeek.
- [x] Isolated public `/v1/chat/completions` fixture pass: Gemini non-stream JSON và DeepSeek SSE.
- [x] Gemini live isolated text turn pass sau login/profile thật.
- [x] DeepSeek live isolated text turn pass sau login/profile thật.
- [ ] Cancel/restart/late-event behavior pass.
- [ ] Existing Extension/Gemini/DeepSeek baseline không regression.
- [ ] Clean packaging/install/rollback proof.

Mọi mục `[ ]` chỉ được đổi thành `[x]` khi có evidence trực tiếp. Code presence hoặc test compile không đủ.

## 11. Thứ tự triển khai bắt buộc

```text
T0  — preserve workspace + settings contract + document evidence
T1  — Electron host skeleton + loopback auth + provider worker registration
T2  — BackendOS Electron route selection, OFF by default
T3  — CDP shared surface/lease/event buffer
T4  — Gemini adapter + sanitized parser fixtures
T5  — DeepSeek adapter + sanitized parser fixtures
T6  — cross-layer stream/cancel/terminal integration
T7  — controlled live Gemini canary
T8  — controlled live DeepSeek canary
T9  — packaging, rollback, optional default decision
```

Không đảo `T7/T8` lên trước T6. Không bật production default trước T7/T8. Baseline T0–T9 này không đưa ChatGPT/native Codex/MCP delegation vào critical path của Gemini/DeepSeek; phần correction reuse ChatGPT ở mục 12 là một transport riêng, không thay thế hoặc trở thành dependency của hai provider đó.

## 12. Correction — reuse `codex-chatgpt-web` UI/runtime thay vì mở provider UI mới

### 12.1 Boundary đã kiểm chứng

The sibling `external_electron` module carries an independent full vendored copy at
`C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full\`. Runtime and development code resolve this self-contained tree directly; no sibling/upstream checkout is required. The vendor contains committed upstream source, launcher UI/Electron files, production `dist/runtime` bundle, runtime dependencies, licenses, tests and provenance manifest. Historical comparisons against external checkouts are superseded by the 2026-10-31 sync audit.

The reused upstream lifecycle is:

```text
Codex Web GPT UI
  → launcher BrowserHost / WebContentsView
  → persistent profile + login session
  → launcher helper + turn lease
  → ChatGPT Web
  → codex-chatgpt-web /v1/responses
```

Electron provider host does not reimplement ChatGPT DOM or response parsing. When `BACKENDOS_ELECTRON_PROVIDERS=chatgpt`, it embeds the upstream launcher UI, creates the upstream BrowserHost/BrowserControlServer from the vendored tree, and invokes the vendored upstream `launcher/electron/runtime-supervisor.cjs` to start, monitor, drain, restart and stop the bundled Responses runtime. It checks `/healthz` and `/v1/session/inspect`, then sends tasks through `/v1/responses`. Login, profile, DOM, browser lease, response parser and UI remain upstream-owned code, but the executable/source ownership is now inside BackendOS.

Gemini/DeepSeek CDP windows vẫn là provider-specific optional mode. Chọn provider bằng:

```text
BACKENDOS_ELECTRON_PROVIDERS=chatgpt
```

để không mở thêm Gemini/DeepSeek UI trong phiên ChatGPT. `BACKENDOS_ELECTRON_PROVIDERS=gemini,deepseek` giữ behavior CDP cũ.

### 12.2 Lifecycle contract của ChatGPT reuse adapter

Adapter ChatGPT phải giữ các invariant sau:

1. Không nhận raw cookie, localStorage hoặc CDP target mới; chỉ dùng launcher descriptor/control contract và local Responses service của runtime gốc.
2. Mỗi Swarm task tạo `thread_id`/`turn_id` bounded, kèm environment context tối thiểu mà `codex-chatgpt-web` yêu cầu để xác minh native turn ownership.
3. `response.created`/HTTP stream acceptance tạo `REQUEST_START`; `response.output_text.delta` tạo cumulative `FINAL_TEXT`; `response.completed` mới tạo `RESPONSE_END`.
4. `response.failed`/`response.incomplete` đi vào `continuation_failed`, không biến partial text thành success.
5. Cancel abort local stream và best-effort gọi `/admin/cancel-turn` bằng control token của runtime gốc; không tự mở request thứ hai.
6. Runtime không authenticated/không accepting turns thì worker ở `auth_required` hoặc fail closed; không fallback ngầm sang Gemini/DeepSeek.

### 12.3 Historical live evidence sau correction

The following block preserves the live evidence captured against the then-current
6.1.13 runtime. It is historical evidence only; current source/runtime authority
is the vendored 6.1.17 tree identified at the top of this document.

```text
codex-chatgpt-web v6.1.13
service: 127.0.0.1:<configured host-managed port>
launcher CDP: 127.0.0.1:65345
launcher BrowserHost control: 127.0.0.1:65346
authenticated: true
active_browser_turns before/after: 0 / 0
```

Một request baseline có native `thread_id`/`turn_id` trả `status=completed` từ runtime gốc. Sau đó đường đầy đủ BackendOS được chạy qua cùng UI/profile/runtime:

```text
worker: 910003
provider: chatgpt
registration_kind: electron
task: req-8053946d
stream: snapshot → done
done text length: 36
SSE: content chunks=2, [DONE]=present
host after run: idle, active_task_id=null
BackendOS worker after run: idle, current_task_payload=null
codex-chatgpt-web after run: active_http_turns=0, active_browser_turns=0
```

Hai lượt trước trên cùng host/profile cũng pass (`req-f0d728ba`, `req-98d553b2`), chứng minh adapter không chỉ hoạt động một lần như Gemini transport wrapper trước đây. Contract test hiện có `9 passed`; route/settings focused test có `7 passed`.

### 12.4 Acceptance boundary còn mở

Correction này chứng minh reuse path và normal text turn live. Nó chưa chứng minh cancel giữa generation, host restart khi task đang active, clean packaging/install hoặc rollback artifact. Các gate đó vẫn giữ `NOT VERIFIED`; không được đổi thành release-ready chỉ vì ChatGPT canary pass.

## 13. Unified one-window Electron control center và background provider surfaces

### 13.1 User-facing window

Electron host hiện có một UI shell duy nhất tại `external_electron/src/ui/`:

```text
BackendOS Electron BrowserWindow
  ├─ BackendOS :3210 / settings + Swarm status
  ├─ ChatGPT Web card
  ├─ Gemini Web card
  ├─ DeepSeek Web card
  └─ route policy controls
```

UI renderer không nhận host bearer token hoặc raw prompt/response. Electron main process giữ token và gọi BackendOS/host API rồi chỉ expose snapshot đã sanitize qua preload IPC.

UI tab strip hiện có `Control Center`, `ChatGPT 1`, `Gemini` và `DeepSeek`. `Gemini`/`DeepSeek` tab hiển thị WebContentsView provider surface trong cùng main window khi task/provider được chọn. `ChatGPT 1` hiển thị managed-runtime surface và nút focus/mở UI upstream `codex-chatgpt-web`; nó không giả lập một ChatGPT DOM mới và không tạo duplicate ChatGPT browser runtime.

Settings user-facing đi qua BackendOS `/v1/bridge_settings`; UI không tạo một settings store thứ hai. Runtime state đi qua host worker status và BackendOS registered workers.

### 13.2 Background lifecycle

Khi `BACKENDOS_ELECTRON_SHOW_PROVIDER_WINDOWS=0`, Gemini/DeepSeek không dùng tab browser hoặc Chrome Extension active tab. Host tạo native Electron surface, bật `setBackgroundThrottling(false)`, giữ viewport/focus emulation, show surface một lần để Chromium/provider UI hoàn tất activation, sau đó đưa surface ra ngoài màn hình. Main control-center window được focus lại.

Đây là native-surface lifecycle, không phải `hide()` renderer rồi hy vọng provider vẫn hoạt động. `requestSingleInstanceLock()` được lấy sau khi áp dụng `BACKENDOS_ELECTRON_USER_DATA_DIR`, nên isolated fixtures và production profile có lock riêng; một profile không thể tạo duplicate host.

Khi người dùng đóng control-center window, Electron chỉ hide window; process/port/worker lease vẫn sống. Chỉ quit app mới dừng worker/provider surfaces. Một instance thứ hai chỉ focus instance hiện tại.

### 13.3 Three-provider live evidence

Trên cùng một host instance với:

```text
BACKENDOS_ELECTRON_PROVIDERS=chatgpt,gemini,deepseek
BACKENDOS_ELECTRON_SHOW_UI=1
BACKENDOS_ELECTRON_SHOW_PROVIDER_WINDOWS=0
```

đã xác nhận:

```text
ChatGPT  worker 910003: live SSE PASS, idle after run
Gemini   worker 910001: live SSE PASS, idle after run
DeepSeek worker 910002: live SSE PASS, idle after run
```

Gemini live pass sau khi provider native surface được show một lần rồi chuyển offscreen, với `snapshot → done`, SSE content và `[DONE]`. Transparent/fully hidden/offscreen-before-activation variants đã fail và được giữ là forensic evidence; không dùng chúng làm implementation hiện hành.

Runtime postcondition cuối:

```text
host root process: 1
visible BackendOS Electron control window: 1
provider worker states: chatgpt=idle, gemini=idle, deepseek=idle
active_task_id: null for all workers
```

### 13.4 Remaining gates

One-window/background normal text is now live-verified. Cancel giữa generation, renderer/provider restart recovery, late-event replay, clean package/install, signed artifact và rollback vẫn chưa được chứng minh. Không gọi unified UI là release-ready cho tới khi các gate đó có evidence riêng.

## 14. Embedded upstream Codex Web GPT UI — implementation correction

### 14.1 Quyết định UI

`ChatGPT 1` không còn là card mô tả runtime và không mở một cửa sổ Codex Web GPT bên ngoài. BackendOS Electron load trực tiếp bundle UI đã build của upstream:

```text
codex-chatgpt-web/launcher/dist/index.html
  + codex-chatgpt-web/launcher/electron/preload.cjs
  → WebContentsView nội bộ trong BackendOS Electron
```

BackendOS giữ provider adapter, worker lease, `/v1/chat/completions` và control plane ở main process. Upstream React launcher vẫn là owner của giao diện Codex Web GPT: sidebar, browser tabs, toolbar, settings surface, onboarding state shape và browser viewport slot. Không sao chép lại các component đó thành một UI giả trong `external_electron/src/ui/`.

### 14.2 Browser viewport bridge

Upstream launcher vốn render browser surface bằng `BrowserHost`/`WebContentsView` qua preload IPC. Khi nhúng bundle vào BackendOS, main process giữ nguyên IPC vocabulary cần cho UI nhưng chuyển ownership như sau:

| Upstream surface | Embedded owner |
|---|---|
| `launcher:snapshot`, `launcher:browser-state` | BackendOS Electron main, sanitized state |
| `launcher:browser-bounds` | BackendOS main, chuyển bounds tương đối của upstream `browser-viewport` sang content bounds của main window |
| `launcher:browser-show/hide` | BackendOS main, bật/tắt embedded ChatGPT `WebContentsView` |
| `launcher:browser-navigate/zoom` | Embedded ChatGPT view, chỉ thao tác URL/profile của provider |
| provider completion/stream/persistence | BackendOS worker + existing BackendOS pipeline |

Browser navigation không được block host startup. UI shell và `:3220` phải sẵn sàng ngay cả khi `chatgpt.com` đang chậm, offline hoặc cần login; navigation failure chỉ cập nhật browser state có cấu trúc.

### 14.3 Profile và authentication boundary

Embedded browser view dùng partition riêng được cấu hình bởi `BACKENDOS_CODEX_CHATGPT_UI_PARTITION` (mặc định `persist:backendos-codex-chatgpt-ui`). Partition này chưa được coi là cùng session với launcher process hiện hữu. Vì vậy trạng thái login của embedded browser và trạng thái authenticated của managed `codex-chatgpt-web` runtime phải được hiển thị/kiểm chứng riêng cho tới khi có một migration profile được thiết kế và test.

Không copy cookie/localStorage/CDP token giữa hai process. Không gọi embedded UI visibility hoặc source bundle load là bằng chứng ChatGPT provider live completion.

### 14.4 Evidence và giới hạn

Đã kiểm tra source/bundle contract và chạy host thật với:

```text
host: 127.0.0.1:3220
healthz: 200
providers: chatgpt=idle, gemini=idle, deepseek=idle
embedded upstream UI view: loaded by local dist index + upstream preload contract
provider windows: 0 in production UI mode
```

Đây là evidence cho embedded UI/lifecycle boundary, không phải bằng chứng profile parity hay embedded ChatGPT page login. Cần một controlled follow-up để login trong embedded profile và xác nhận browser viewport/managed runtime dùng đúng profile boundary; không được quay lại dependency vào runtime của repo nguồn bên ngoài.

### 14.5 Upstream BrowserHost convergence milestone

Đã thêm `external_electron/src/codex-browser-host.js`, một wrapper hẹp quanh upstream `BrowserHost` và `BrowserControlServer`. Khi `BACKENDOS_ELECTRON_UPSTREAM_BROWSER_HOST` không bị tắt (mặc định bật), ChatGPT tab dùng chính lifecycle upstream:

```text
BackendOS Electron main
  → upstream BrowserControlServer (loopback, tokenized)
  → upstream BrowserHost
  → persistent WebContentsView / idle surface / offscreen bounds
  → upstream auth/session/turn lease primitives
```

Host đã chuyển sang Electron `41.10.7`, cùng version với `codex-chatgpt-web/launcher`, vì upstream BrowserHost yêu cầu `webContents.getOrCreateDevToolsTargetId()`. Electron `38.8.6` trước đó không có API này; việc giữ version cũ sẽ làm BrowserHost fail trước `healthz`.

Evidence mới:

```text
codex-browser-host-fixture: PASS
  host_window_count=1
  upstream_ui=Codex Web GPT
  upstream_browser_host=true
startup smoke: PASS
Gemini/DeepSeek provider fixture: PASS
public /v1/chat/completions fixture: PASS
live Gemini: PASS
live DeepSeek: PASS
live ChatGPT replay after one transient continuation failure: PASS
```

Profile boundary vẫn có chủ ý: embedded BrowserHost dùng `persist:codex-web-gpt-chatgpt` trong BackendOS user-data, và bundled Responses runtime đọc chính descriptor do BrowserHost tạo. `CodexChatGPTSurface` gọi runtime host-managed trên port được cấu hình; không còn phụ thuộc daemon/profile owner của repo nguồn bên ngoài. Không copy cookie giữa profile. Cancellation, restart, authenticated turn và rollback vẫn cần live account evidence riêng.

## 15. Vendored source migration milestone

### 15.1 Pinned source snapshot

The sibling `external_electron` module vendors a full independent source/runtime snapshot at:

```text
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full\
```

It contains the upstream TypeScript runtime source, launcher React source, Electron BrowserHost/control/runtime source, launcher metadata, MIT license files, the generated launcher UI, the production `dist/runtime` bundle, its runtime dependency tree and the generated browser-helper bundle. `provenance.json` records SHA-256 hashes for the copied source/artifact files; deployment dependencies are retained in the bundle but excluded from source-hash enumeration. Browser profiles, cookies, localStorage and tokens are excluded.

The BackendOS BrowserHost wrapper resolves only this vendored tree. There is no sibling-repository fallback or external source path in the normal runtime.

### 15.2 Migration boundary

The full vendored runtime is now launched by the Electron host. Current normal completion is:

```text
BackendOS /v1/chat/completions
  → Electron ChatGPT adapter
  → BackendOS-owned bundled codex-chatgpt-web Responses runtime
  → embedded BrowserHost descriptor/profile
```

The bundle/runtime and managed slot are now reproducible and covered by the isolated runtime and Electron managed-runtime fixtures. Credential migration remains manual/profile-scoped; raw cookie or localStorage copying is prohibited. Live authenticated turn, cancellation during generation, renderer/runtime restart and packaged clean-install gates remain separate.

### 15.3 Native Codex route lifecycle — UX invariant bắt buộc giữ

Khi một integration local dùng `codex-chatgpt-web` để cung cấp ChatGPT cho native Codex, route native không được bị thay đổi vĩnh viễn chỉ vì người dùng bật launcher. UX đúng phải là route ownership theo lifecycle của server:

```text
native Codex mặc định
  → production server/launcher ready
  → connect managed route (host-managed runtime port, for example http://127.0.0.1:17842/v1)
  → native Codex ưu tiên bridge local khi server đang sống
  → stop/quit server
  → stop runtime trước
  → disconnect managed route + bỏ managed hook
  → native Codex trở về route mặc định
```

Các invariant cần giữ khi sửa BackendOS, Electron host hoặc launcher wrapper:

1. **Server bật thì mới ưu tiên bridge.** Chỉ gọi `route connect` sau khi Responses runtime đã bind và health/readiness đã được chứng minh. Không ghi `openai_base_url` vào config rồi mới khởi động server; khoảng thời gian đó sẽ làm native Codex trỏ vào một cổng chưa tồn tại.
2. **Server tắt thì phải trả route native.** Trình tự bình thường là drain/cancel task cần thiết → stop daemon/tunnel → `route disconnect` → đóng UI/process. `disconnect` phải khôi phục đúng assignment trước đó và xóa managed Interrupt hook/state fragment của integration.
3. **Ẩn cửa sổ không đồng nghĩa tắt server.** Với `keepRunningOnClose` hoặc hide-to-background, runtime vẫn sống nên route được giữ active. Chỉ quit thật sự, tray Quit, `SIGINT`/`SIGTERM`, hoặc shutdown đã xác nhận mới restore route.
4. **Không để native Codex phụ thuộc vào port chết.** Nếu startup, readiness, crash cleanup hoặc forced shutdown thất bại, phải fail closed và cố gắng restore route. Lỗi restore phải hiển thị/log rõ ràng; không coi việc process đã exit là bằng chứng route đã được khôi phục.
5. **DEV profile không chạm native Codex.** DEV dùng `CODEX_WEB_GPT_DEV_HOME`/Codex home cô lập và không được connect hoặc disconnect production route.
6. **Không hard-code port ở consumer.** `17842` chỉ là default hiện tại của Electron-managed runtime; route URL phải lấy từ runtime config/diagnostics. Nếu port thay đổi, UX contract không đổi.
7. **Không sửa tay journal để che trạng thái.** Route state phải đi qua command/API có ownership và verification (`status → connect/disconnect → status`). Journal inactive nhưng vẫn còn để rollback/reconnect hợp lệ; đó không phải bằng chứng server đang sở hữu route.

Acceptance matrix tối thiểu cho mọi thay đổi lifecycle:

| Tình huống | Expected observable outcome |
|---|---|
| Native Codex chạy khi server chưa bật | Config không trỏ vào loopback bridge; native route hoạt động độc lập |
| Server start nhưng runtime chưa ready | Chưa connect route; native Codex không bị trỏ vào cổng chết |
| Runtime ready | Route active, URL đúng runtime config, health/readiness pass |
| Đóng cửa sổ nhưng giữ background runtime | Route vẫn active; worker/daemon vẫn thuộc launcher |
| Quit server bình thường | Runtime dừng trước, sau đó route inactive và config native được phục hồi |
| Startup/crash/forced-stop failure | Route recovery được thử; failure giữ visible với reason/provenance |
| DEV start/stop | Production Codex config không đổi |

Đây là UX/ownership contract. BackendOS hiện đã sở hữu bundled Responses runtime trong Electron child-process slot; nếu native Codex route được nối vào slot này ở phase sau, phải giữ nguyên state machine trên và bổ sung test cross-process cho start, readiness, quit, crash recovery và rollback.

## 16. Live Gemini/DeepSeek CDP re-audit — 2026-11-01

Current live evidence supersedes one important operational assumption in older
sections: Gemini and DeepSeek do not require a public DevTools inventory on
`:65355`. Their production surfaces attach directly to Electron
`webContents.debugger` and use the `Runtime`, `Page`, `Emulation` and `Input`
domains from inside the host process. `:65355` belongs to optional upstream
ChatGPT BrowserHost/devtools exposure and must not become a dependency of the
Gemini/DeepSeek request path.

The real-profile matrix started from `start_backend.bat` produced:

| Provider / cell | Current result |
|---|---|
| DeepSeek streaming | **VERIFIED** — 5 SSE chunks / 171 chars / `[DONE]` / worker idle |
| DeepSeek non-stream | **VERIFIED** — HTTP 200 JSON / one choice / 141 chars / worker idle |
| DeepSeek cancellation | **VERIFIED** — provider stop-square clicked; `continuation_failed(cancelled,499)`; worker idle |
| Gemini public streaming | **VERIFIED only for transport/lifecycle** — current provider returns its 82-character quota-limit message; normal successful content is **BLOCKED** |
| Gemini non-stream | **VERIFIED only for assembly/lifecycle** — HTTP 200 / one choice / 82 quota-message chars / worker idle |
| Gemini cancellation | **VERIFIED** — provider stop control clicked; `continuation_failed(cancelled,499)`; worker idle |
| Gemini normal successful answer | **BLOCKED** by current provider quota |

Earlier in the same audit session Gemini also reproduced a real
`provider_empty` terminal after the page had accepted the task and was visibly
generating. That localizes the unresolved risk to current-transport parsing or
correlation. Later quota-limited responses did emit `FINAL_TEXT`, so the correct
next step is **not** a generic DOM fallback or a larger timeout. After quota
reset, capture and replay the actual successful `batchexecute` representation
and require repeated `REQUEST_START → FINAL_TEXT → RESPONSE_END → snapshot/done`
success before closing the issue.

Model discovery is also only partial. The Gemini lifecycle endpoint currently
returns real model labels together with thinking-effort labels, while DeepSeek
returns an empty model list because `getProviderModels()` has no DeepSeek branch.
Treat the endpoint as provider-specific diagnostics until a normalized typed
model/effort descriptor exists.

The evidence, task IDs, page-bridge event counts, transport RPC IDs, cleanup
semantics and acceptance accounting are documented in:

```text
docs/ELECTRON_LIVE_CDP_GEMINI_DEEPSEEK_AUDIT_2026-11-01.md
```
