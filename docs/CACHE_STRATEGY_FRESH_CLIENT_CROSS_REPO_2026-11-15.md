# Cross-repo cache strategy cho fresh client — BackendOS / Electron / Chrome Extension

**Ngày audit:** 2026-11-15 (ICT)
**Phạm vi:**

- BackendOS kernel/control plane: `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`
- Electron provider host: `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`
- Chrome Extension: `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension`

**Trạng thái:** audit + implementation phase an toàn đã triển khai; model-list cache đã được gỡ sau freshness review. Live cold/warm performance và provider canary vẫn chưa được chạy trong task này.

**Mục tiêu:** xác định phần nào có thể cache để client mới/cold client phản hồi nhanh hơn mà vẫn giữ nguyên routing, task ownership, stream persistence, provider lifecycle, auth và recovery. Chỉ chấp nhận thay đổi có khả năng làm tốt hơn; cache không được trở thành nguồn sự thật thay cho state authoritative.

> Kết luận ngắn: nên cache read-only/static metadata và cache hint có kiểm tra lại. Không cache queue, task payload, stream, lease/heartbeat, credential, prompt/response hoặc DOM control sống. Các cache đang có ở route, diagnostic last-known, Scanner status, Extension token/update-check và provider snapshot đều có ownership riêng; không được gộp thành một cache chung giữa Extension và Electron.

## 1. Acceptance criteria trước khi implementation

Các tiêu chí dưới đây là contract của một patch cache tương lai. Việc tài liệu này đề xuất một cache không đồng nghĩa cache đó đã được triển khai hoặc đã làm giảm latency.

| ID | Tiêu chí quan sát được | Boundary/consumer | Evidence cần có |
|---|---|---|---|
| C1 | First useful paint của Electron không phải chờ MCP Scanner, model discovery hoặc ChatGPT navigation | Electron UI → `buildUiSnapshot()` → renderer | cold-start trace trên user-data directory mới; shell dùng được trước optional probe |
| C2 | Settings hiển thị từ cache chỉ được coi là stale khi không lấy được `/v1/bridge_settings`; save bị chặn khi settings authoritative chưa xác nhận | BackendOS settings → Electron/Extension dashboard | test external file edit, save invalidation, unavailable backend, stale marker |
| C3 | Route cache chỉ là hint; worker ownership, provider, registration incarnation, idle/busy và retiring state vẫn được kiểm tra | BackendOS HostDriver → SwarmEngine registry | cache-hit/cold-miss/stale-route regression matrix cho cả Extension và Electron |
| C4 | Model list/cache không làm model đã bị provider loại bỏ được coi là hợp lệ | Electron provider surface → model selector / `prepareTask()` | provider/session revision test, explicit refresh, live selection verification |
| C5 | Provider asset cache không thể bỏ qua provenance/hash validation hoặc làm Electron đọc live Extension checkout | Chrome Extension build → Electron pinned snapshot | snapshot hash/provenance test, changed-file rejection, clean packaged startup |
| C6 | Không có cache hit nào làm mất, đổi kiểu, đổi thứ tự hoặc thay thế field ở chuỗi `input → relay → persistence → parser → consumer` | BackendOS stream + provider workers | cross-layer replay với `snapshot → done`, tool/continuation và restart boundary |
| C7 | 401, logout, provider navigation, worker unregister/re-register, settings save, build/version change và process restart đều invalidates đúng cache | mọi cache có state | targeted invalidation tests + live cold/warm comparison |
| C8 | Prompt, response, tool result, cookie, token, webhook secret và raw browser profile không bị copy sang cache mới hoặc log hit/miss | trust/security boundary | source review, secret scan, artifact inspection |
| C9 | Cache hit/miss/age/stale/revalidation có marker đo được; không claim performance từ unit test | runtime metrics | same binary/config/commit cold-vs-warm trace; exit code và cleanup rõ ràng |

Hiện tại C1–C9 là **acceptance target cho implementation tương lai**, không phải kết quả đã đạt. Phần verification ở cuối tài liệu phân biệt audit source với runtime evidence.

## 2. Fresh client nghĩa là gì?

Không nên dùng một từ “fresh” cho ba trường hợp khác nhau:

1. **Fresh install:** user-data directory, Electron profile và Extension storage chưa có dữ liệu. Disk cache user-owned gần như không có tác dụng; lợi ích phải đến từ packaged static assets, ít probe blocking và lazy/progressive hydration.
2. **Cold process, warm profile:** process mới nhưng browser partition, auth session và profile đã tồn tại. Persistent browser partition giúp bỏ qua login; đây là session persistence, không phải lý do để tạo thêm app-level cookie cache.
3. **Warm process:** module registry, verified asset bundle, route hint, last-known diagnostics và model configuration còn trong memory. Đây là nơi in-memory cache có hiệu quả rõ nhất.

Vì vậy, một cache có hit rate tốt trên warm process không được gọi là “tối ưu fresh client” nếu clean install vẫn phải chờ cùng một network/DOM probe. Với fresh install, ưu tiên theo thứ tự:

```text
packaged/static work
  → shell và control surface dùng được ngay
  → authoritative settings/worker state
  → optional diagnostics/model discovery
  → provider action chỉ sau khi live precondition đã pass
```

## 3. Hiện trạng đã quan sát được

### 3.1. BackendOS

- `openai_bridge.py` đã có HTTP client pool theo `base_url` (`_bridge_http_clients`) và đóng pool qua `close_bridge_http_clients()`. Đây là connection reuse, không phải response cache; nên giữ ownership/lifecycle hiện tại.
- Route cache đã được tách theo host: Extension dùng `openai_bridge.cached_tab_id`; Electron dùng `_ELECTRON_ROUTE_CACHE[provider]` trong `bridge_core/hosts/electron_driver.py`. `CONSOLE_EXTENSION_VS_ELECTRON_BEHAVIOR.md` quy định cache chỉ là hint và registry ownership là authoritative.
- `bridge_core/mcp_scanner/status.py` hiện có TTL 5 giây, single-flight lock cho cold/expired probe và không cache khi caller truyền test/runtime client vào. Cache chỉ áp dụng status read-only; discovery/call path không dùng cache này.
- `mcp_core/mcp_ingress.py` có `cached_status()` chỉ trả last-known status mà không spawn process; các thao tác `start/status/stop` vẫn đi qua operation lock và authoritative process operation.
- `get_bridge_settings()` trong `bridge_core/settings_manager.py` hiện đọc và normalize `bridge_settings.json` mỗi lần gọi; `save_bridge_settings()` merge/normalize rồi ghi file. Đây là ứng viên giảm I/O/normalize lặp, nhưng phải tính tới external file edits và secret fields.
- Native grammar profile registry là static trong process. Endpoint `/v1/native_grammar/profiles` tạo metadata list read-only; metadata nhỏ, nên lợi ích cache thấp hơn settings/model/diagnostic path.
- `SwarmEngine` persist `pending_injections`, registered tabs và `current_task_payload`; startup sweep cố ý xoá orphan in-flight task/pending stream không còn liên hệ hợp lệ. Đây là recovery/authoritative state, không phải cache.

### 3.2. Electron provider host

- `main.js::buildUiSnapshot()` fan-out `health`, `bridge_settings`, `workers`, grammar profiles, MCP ingress, MCP Scanner và listener probe bằng `Promise.allSettled()`.
- Electron đã giữ `lastKnownBridgeSettings`, `lastKnownRegisteredWorkers`, `lastKnownIngressStatus`, `lastKnownScannerStatus` trong memory; snapshot gắn `stale`/`available` state riêng. Đây là nền tảng đúng cho degraded diagnostics nhưng không được gọi là live state.
- `src/backend-client.js` đặt timeout riêng cho diagnostic endpoints. `pending()` là long-poll/task claim path và không được response-cache.
- `src/provider-assets.js` hash-verify toàn bộ năm provider assets theo `snapshot.json`; `config.js::providerAssetDir()` gọi verification trước khi runtime dùng asset. Đây là trust boundary, không được bỏ qua chỉ để startup nhanh.
- `src/provider-surface.js` và `src/providers/chatgpt-surface.js` đã có một số cache session-scoped như Gemini model-selection cache và ChatGPT `lastModelConfiguration`; các cache này được reset khi navigation/reset/epoch thay đổi.
- Electron layout geometry có cache bounded theo kích thước và provider layout key; đây là cache thuần render, không liên quan task correctness.
- `src/profile-store.js` hiện persist profile metadata và provider-specific partitions. Persistent partition là nơi giữ browser session/auth theo thiết kế; không nên nhân bản cookie/localStorage sang một cache khác.
- UI model discovery gọi `window.backendos.getModels(provider)` theo lượt khi user yêu cầu refresh; mỗi call phải đọc provider DOM live. Model-list result không được reuse như cache authority.

### 3.3. Chrome Extension

- `providers/provider-bootstrap.js` dùng `importScripts()` để load provider contract/adapters/registry một lần trong service-worker context; `provider-registry.js` giữ static provider descriptors trong memory.
- `background.js` đã có in-memory `GLOBAL_TOKEN`, fallback qua `chrome.storage.local`, và refresh khi 401. Backend update check có in-memory single-flight + TTL 60 giây.
- `swarmTabStates`, `swarmRegistry`, `pendingProvisionTabs` và `pendingUnregisterTabIds` được persist để survive MV3 worker suspension, tab close và provision/unregister race. Đây là lifecycle recovery data, không được xem như cache disposable.
- `restoreState()` reset `busy`/active task local state, flush pending unregister, kiểm tra live tab/provider runtime bằng `PING`, re-inject khi runtime stale và chỉ sau đó resume polling. Bỏ qua các bước này để “load nhanh” có thể tái tạo zombie hoặc stale worker.
- ChatGPT injector có `_domCache`, nhưng mỗi hit vẫn kiểm tra node còn connected và còn thỏa predicate; đây là pattern an toàn hơn việc giữ DOM node mù.
- Extension provider runtime có version/ping identity; các runtime stale được reload/reinject. Tài liệu `docs/architecture_image_injection.md` cũng ghi nhận browser cache có thể giữ asset JS cũ sau khi extension thay đổi.

### 3.4. Cross-repo boundary

Electron không đọc live Chrome Extension checkout. Nó dùng pinned snapshot trong `external_electron/runtime_assets/providers/` với source/build provenance và SHA-256. Đây là boundary đúng để tránh Electron và Extension chạy hai bytecode khác nhau chỉ vì một repo vừa được sửa.

Không được tạo cache runtime dùng chung bằng cách:

- trỏ Electron vào `Chrome_Extension/dist` hoặc worktree live;
- copy prompt/response/DOM artifact giữa hai host;
- dùng một route cache chung chứa cả `registration_kind=electron` và Extension;
- cache provider script mà không gắn snapshot identity/version/hash;
- dùng service-worker `CacheStorage` để giữ bản JS cũ ngoài lifecycle của extension package.

## 4. Phân loại cache: nên giữ, nên làm, không nên làm

### 4.1. Nhóm A — đã có và nên giữ nguyên

| Cache/state | Owner | Vì sao an toàn | Không được làm |
|---|---|---|---|
| Extension route hint `cached_tab_id` | Extension HostDriver / BackendOS | Chỉ là optimistic route; code vẫn tìm manual client, ownership, quarantine, idle/stream-sync và auto-provision theo contract | Persist mù qua restart hoặc dùng để bypass `/swarm/workers`/quarantine |
| Electron route hint theo provider | `ElectronHostDriver` | Tách provider/lane; kiểm tra `registration_kind=electron`, provider exact-match, idle, không task, không retiring | Gộp với Extension cache hoặc fallback chéo host/provider |
| Electron last-known diagnostic snapshot | Electron `main.js` | Có `available/stale`; optional diagnostics không biến BackendOS reachable thành offline | Hiển thị stale như live hoặc cho phép save dựa trên stale settings |
| MCP Scanner status TTL 5s + single-flight | BackendOS `mcp_scanner/status.py` | Read-only health, giảm probe storm; tool discovery/call vẫn fresh; injected client không bị cache | Mở rộng cache sang tool list/schema/call hoặc dùng status cache để authorize action |
| Backend HTTP client pool | `openai_bridge.py` | Reuse connection, giữ API response authoritative | Cache POST/SSE/long-poll body |
| Extension token read-through + 401 invalidation | Extension `background.js` | Giảm auth bootstrap; 401 xoá token cache và fetch lại | Ghi token vào log, dùng token cache sau 401, tạo thêm bản copy ở Electron/BackendOS |
| Extension update-check TTL 60s + single-flight | Extension `background.js` | Read-only check, apply update clear cache | Persist kết quả update quá lâu hoặc xem check cache là update đã apply |
| Provider static registry trong memory | Extension `provider-registry.js` | Immutable descriptor từ packaged code | Cache lại JS source bằng CacheStorage hoặc bỏ version/ping check |
| Browser persistent partitions | Electron/Chromium | Auth/session persistence là capability ownership chính của browser | Trích cookie/localStorage thành app cache riêng |
| DOM node cache có liveness predicate | Extension ChatGPT injector | Hit phải kiểm tra connected/live semantic trước khi dùng | Giữ cached Send/Stop/Gemini node qua navigation hoặc state transition |

### 4.2. Nhóm B — nên implement theo phase, blast radius thấp nếu giữ contract

#### B1. BackendOS process-local settings snapshot — ưu tiên P1

**Hiện trạng:** `get_bridge_settings()` mở và parse `bridge_settings.json` mỗi lần; `save_bridge_settings()` ghi file sau merge/normalize.

**Thiết kế đề xuất:**

- Cache process-local một normalized settings snapshot.
- Cache key phải bao gồm absolute path và fingerprint tối thiểu `st_dev/inode` (nếu có), `mtime_ns`, `size`; không dùng TTL đơn độc.
- `save_bridge_settings()` phải invalidate/update snapshot sau khi ghi thành công.
- Khi file bị sửa bởi process khác, lần đọc tiếp theo phát hiện fingerprint đổi và reload; không cần watcher làm nguồn duy nhất.
- Trả copy immutable/deep copy cho caller để một pipeline không mutate cache dùng chung.
- Giữ normalization và validation ở mọi reload; cache không được biến unknown setting thành accepted setting.
- Không ghi snapshot ra file cache mới. Settings có thể chứa prompt/API configuration và các field nhạy cảm; memory-only là đủ.

**Fresh-client benefit:** giảm I/O và normalize lặp khi Electron dashboard fan-out, Extension dashboard, request pipeline và settings capability cùng khởi động gần nhau. Nó không làm lần đọc disk đầu tiên nhanh hơn đáng kể, nên phải đi cùng progressive first paint.

**Invalidation bắt buộc:** `save_bridge_settings()`, file fingerprint change, process restart, parse error, settings schema/default version change.

**Không cache:** effective prompt/prompt-builder output; chúng phụ thuộc request, provider, turn, tool set và current settings.

#### B2. Static/immutable capability metadata — ưu tiên P2

Có thể memoize metadata của native grammar profile hoặc provider capability catalog sau khi registry được import. Cache phải trả defensive copy và chỉ dùng cho selector/UI. Profile resolution và write-path validation vẫn gọi registry authoritative; metadata cache không quyết định parser branch.

Lợi ích nhỏ vì metadata hiện nhỏ và static. Chỉ làm sau khi đo thấy startup/profile endpoint đáng kể; không đưa vào cùng patch với task/stream changes.

#### B3. Electron provider model discovery — không cache list

Model availability là provider-owned live state. Model picker có thể thay đổi theo
account, rollout, quota, region, UI navigation hoặc provider session mà không đổi
Electron worker ID. Vì vậy model-list result không được cache trong UI discovery path.

Quy tắc hiện tại:

- Mỗi `window.backendos.getModels(provider)` gọi live provider surface discovery.
- Explicit refresh và auto-probe cùng dùng live path; không có `{ force }` giả tạo vì không còn cache để bypass.
- `prepareTask()`/model selection tiếp tục live-verify model pinned trước khi submit.
- Các cache configuration nội bộ như ChatGPT `lastModelConfiguration` hoặc Gemini
  selection cache chỉ chứng minh một selection đã được kiểm tra trong đúng epoch;
  chúng không phải model availability cache và không được dùng để render danh sách
  live model thay thế discovery.
- Nếu cần giảm latency, chỉ tối ưu provider DOM probe/first paint hoặc single-flight
  trong cùng một request boundary sau khi có evidence; không reuse list qua các lần
  discovery khác nhau.

#### B4. Electron verified provider script bundle — ưu tiên P2

`buildProviderScripts()` hiện đọc asset files khi tạo worker. Có thể giữ source strings đã hash-verify trong process memory, key bởi:

```text
absolute asset root + snapshot name + snapshot schema + manifest runtime hashes
```

Điều kiện:

1. `verifyProviderAssetSnapshot()` chạy thành công trước khi đưa bundle vào cache.
2. Cache process-lifetime; không có “last verified” disk marker.
3. Electron restart hoặc snapshot identity change sẽ load/verify lại.
4. Nếu cần hot reload trong dev, fingerprint thay đổi phải xóa cache và fail closed cho asset thiếu/hash sai.
5. Cache chỉ giảm đọc file/UTF-8 decode khi spawn nhiều worker; không được làm Electron đọc live Extension source.

**Fresh-client benefit:** clean install vẫn cần verification một lần; lợi ích chính là multi-provider/multi-worker warm startup. Đây không phải lý do để giảm trust check.

#### B5. Electron diagnostic probe scheduling/TTL — ưu tiên P1, gắn với UI progressive hydration

Đây là cache of freshness, không phải cache authoritative:

| Probe | Chính sách đề xuất | Stale được dùng cho | Không được dùng cho |
|---|---|---|---|
| `/health` | revalidate nhanh khi visible; backoff khi hidden/error | shell status và banner neutral | kết luận provider auth/task success |
| `/v1/bridge_settings` | giữ last-known + reload khi save/explicit retry; nếu dùng TTL phải ngắn và có fingerprint/version | render controls read-only với `stale` | cho phép save khi endpoint chưa xác nhận |
| `/v1/swarm/workers` | active task: fresh; idle/hidden: backoff | card summary có timestamp | route selection hoặc worker lease |
| `/v1/native_grammar/profiles` | static-ish, cache theo backend build/profile registry version | selector options | parser/validation |
| `/v1/system/mcp-ingress` | last-known read-only status; revalidate theo lifecycle/start/stop | diagnostic card | quyết định task có thể submit nếu contract yêu cầu ready |
| `/v1/mcp_scanner/status` | giữ backend TTL 5s hiện có | diagnostic/status display | tool discovery/call/authorization |

UI nên hydrate shell → authoritative settings/state → optional diagnostics. Không chờ model discovery hoặc ChatGPT navigation để render thao tác cơ bản. Cache hit phải gắn `updated_at`/`stale` và không dùng màu “offline” khi chỉ probe optional bị chậm.

### 4.3. Nhóm C — không nên làm trong task tối ưu cache này

| Vùng | Lý do cấm cache mới |
|---|---|
| `SwarmEngine.pending_injections`, `current_task_payload`, queue FIFO | Đây là task ownership/atomic claim/persistence; cache phụ tạo duplicate, zombie hoặc mất task |
| stream snapshots/deltas/done, `external_results`, terminal status | Consumer output và terminal fence là authoritative; response cache có thể replay stale text hoặc làm mất event/metadata |
| worker heartbeat, lease, registration incarnation, busy/retiring/quarantine | Freshness là correctness; TTL cứng có thể route vào worker chết hoặc ghi đè incarnation mới |
| pending provision/unregister và durable RETIRE | Được persist để recover qua MV3 suspension/process restart; không được expire như cache thường |
| raw prompt, response, tool result, attachment, tool schema theo request | Privacy, memory bound, request-scoped semantics và field preservation; không có user requirement cho transcript cache |
| bearer token, webhook secret, cookies, localStorage, browser profile | Security/trust boundary; không copy sang app cache hoặc log cache key chứa secret |
| DOM node/selector của provider qua navigation hoặc turn transition | TOCTOU: Send có thể thành Stop; node connected không đồng nghĩa action còn đúng |
| provider script trong Chrome `CacheStorage` | Có thể chạy JS cũ sau extension update; phá provider runtime identity/version guard |
| HTTP body của POST, SSE, pending long-poll, stream artifact | Không idempotent theo kiểu response-cache; có side effect hoặc terminal ordering |
| model list persisted làm authority | Model provider thay đổi; model selection vẫn phải live verify |
| một global cache chia Extension/Electron | Hai physical host có registration kind, lifecycle, provider ownership và failure semantics khác nhau |

## 5. Invalidation contract dùng chung

Mọi cache mới phải khai báo đủ sáu thuộc tính trước khi code:

```text
owner
key
value
freshness / TTL
stale-allowed consumers
invalidation triggers
```

Key tối thiểu theo loại:

| Loại | Key bắt buộc |
|---|---|
| Settings | absolute settings path + file fingerprint + normalized schema/default version |
| Diagnostic | endpoint + config/base URL + probe kind |
| Route hint | lane + provider + tab ID + registration incarnation/ownership |
| Provider model | provider + profile/partition + navigation/session epoch + surface identity |
| Provider assets | asset root + snapshot name/schema + manifest hash inventory |
| Static registry | package/build version hoặc module identity |

Các event invalidation chung:

- process/service-worker restart;
- provider navigation/reload/did-finish-load hoặc content runtime ping mismatch;
- worker unregister, retire, quarantine, registration ID change, provider mismatch, busy transition;
- settings save success, external settings file fingerprint change, parse/schema error;
- profile/partition change, logout/auth transition;
- Extension/Electron build hoặc provider snapshot identity change;
- explicit user refresh/retry;
- cache age vượt TTL hoặc backend endpoint đổi.

Quy tắc fail-closed:

1. Cache miss → authoritative path.
2. Cache stale → chỉ render/diagnose nếu consumer cho phép stale; action cần live state phải revalidate.
3. Cache key mismatch/parse/hash mismatch → bỏ cache, log reason không chứa secret, dùng authoritative reload hoặc báo lỗi.
4. Invalidation failure không được âm thầm coi cache là live; gắn `stale` và giữ error visible.
5. Không dùng content heuristic để suy ra cache version khi đã có registration ID, snapshot ID, epoch hoặc fingerprint ổn định.

## 6. Cross-repo rollout order có blast radius thấp

Đây là thứ tự rollout/audit đã được rà soát; model-list cache không còn nằm trong implementation.

### Phase 0 — Instrumentation và baseline

- đo clean-install/cold-process/warm-process riêng;
- đo first useful paint, first settings-ready, first worker-ready, first model-ready và first successful provider task;
- log `cache_name`, `hit/miss`, `age_ms`, `stale`, `key_version`, `source` nhưng không log token/prompt/response;
- xác định process tree/port/temp cleanup sau mỗi runtime test.

### Phase 1 — Read-only/diagnostic path

1. BackendOS settings snapshot có fingerprint + save invalidation.
2. Giữ MCP Scanner TTL/single-flight hiện tại; thêm hit/miss metrics nếu cần.
3. Electron progressive UI hydration và per-probe scheduler; không đổi task/route semantics.
4. Static grammar/provider metadata memoization chỉ nếu baseline chứng minh có ích.

### Phase 2 — Provider UI discovery

1. Electron model discovery luôn live; không thêm model-list response cache.
2. Giữ live verify trước pinned model selection và tránh để discovery chặn first useful paint.
3. Extension chỉ memoize in-memory registry/descriptor; không thêm source CacheStorage.

### Phase 3 — Static provider asset reuse

1. Verify pinned snapshot một lần mỗi process/startup.
2. Cache verified source strings/bundle theo snapshot identity.
3. Rerun provenance/contract tests và clean startup sau mọi snapshot update.

### Phase 4 — Chỉ sau khi có evidence

Xem xét connection/client lifetime của MCP Scanner hoặc các diagnostic client nếu profiling chứng minh TLS/connect setup là bottleneck. Mỗi client pool mới phải có close-on-shutdown, key theo endpoint/config và xử lý endpoint change; không triển khai chỉ vì tên “cache” nghe nhanh hơn.

## 7. Verification plan cho implementation tương lai

### 7.1. Source/contract checks

- BackendOS: settings cache reload khi external `mtime_ns/size` đổi; save invalidation; malformed settings fallback; copy isolation; concurrent read/write.
- BackendOS: route cache isolation Extension/Electron/provider; stale registration ID, retiring, busy, provider mismatch đều miss/fail closed.
- Electron: model discovery luôn live; không có model-list cache để stale; pinned selection vẫn live-verify; snapshot stale fields/render banner đúng severity.
- Electron: provider asset cache chỉ hit sau hash/provenance pass; manifest/file change bắt buộc miss/fail.
- Extension: token 401 invalidation; pending provision/unregister survives service-worker restore; stale runtime ping triggers re-injection; no CacheStorage source path.
- All: `git diff --check`, syntax/type/test suite phù hợp và no secret/artifact leakage.

### 7.2. Cross-layer replay

Mỗi cache ở boundary có behavior phải replay tối thiểu:

```text
fresh client / cache miss
→ provider registration or provision
→ incremental provider event
→ relay/schema
→ persisted snapshot/done
→ parser/orchestrator
→ consumer-visible output
```

Sau đó replay live discovery, explicit refresh, navigation/restart và asset-cache hit/drift riêng. Assertion phải ở consumer boundary: HTTP status/body hoặc SSE `[DONE]`, persisted event kind/task/stream IDs, structured tool/result semantics và worker cleanup. Chỉ thấy “endpoint trả 200” hoặc “file có tồn tại” là chưa đủ.

### 7.3. Runtime matrix

Chạy trên đúng source/build/config/commit đã ghi marker:

- Electron clean `BACKENDOS_ELECTRON_USER_DATA_DIR`: startup shell, default workers, one DeepSeek/Gemini canary, model discovery explicit và restart.
- Electron warm profile: repeated dashboard refresh, provider route hit, repeated live model discovery, settings save/external edit.
- Extension fresh storage/profile: service-worker bootstrap, token fetch, first register, provider runtime ping/reinject, pending provision/unregister recovery.
- BackendOS restart giữa pending/heartbeat/stream để chứng minh cache không làm mất recovery hoặc tạo zombie.

Mỗi run phải ghi:

- command, binary/config/profile và repo commit/artifact provenance;
- exit code, assertion marker, log/artifact path;
- cache hit/miss/age và authoritative revalidation result;
- process/PID/port cleanup;
- PASS/FAIL/BLOCKED/NOT RUN cho từng cell.

## 8. Rollback và recovery

Cache changes phải rollback được bằng cách:

- feature flag hoặc cấu hình disable cho diagnostic/static bundle cache; model discovery không có response cache;
- giữ authoritative path nguyên vẹn để cache bypass không đổi behavior;
- xóa cache memory bằng process restart; không yêu cầu xóa user browser profile;
- disk cache mới (nếu sau này thật sự cần) phải versioned, bounded, non-secret và có safe delete/migration;
- khi phát hiện stale route/task/metadata, fail closed, invalidate exact key và ghi reason; không retry mutation mù.

Không chạy `git reset --hard`, destructive checkout, recursive delete hoặc xoá repo Extension để rollback. Repo Chrome Extension được bảo vệ và phải luôn tồn tại.

## 9. Kết luận và acceptance accounting của audit này

### Nên làm

1. Process-local BackendOS settings snapshot với file fingerprint và explicit invalidation.
2. Electron model discovery luôn live; không cache model-list response.
3. Electron verified provider script bundle cache sau provenance/hash verification.
4. Progressive Electron first paint + diagnostic TTL/backoff có stale labeling.
5. Giữ và đo các cache hiện có thay vì gộp chúng hoặc mở rộng sang state authoritative.

### Không nên làm

1. Không cache task/queue/stream/lease/heartbeat/terminal result.
2. Không thêm raw prompt/response/tool/cookie/token cache.
3. Không dùng model/DOM/script cache cũ để bypass live provider precondition.
4. Không dùng Chrome `CacheStorage` cho provider source/runtime.
5. Không chia sẻ một cache giữa Extension và Electron.

| Criterion | Status | Evidence / giới hạn |
|---|---|---|
| Inventory cả ba repo và related cross-repo boundary | **VERIFIED** | Source inspection tại audit snapshot; current branches/HEAD và dirty state được ghi trong §11 |
| Phân biệt cache an toàn với authoritative state | **VERIFIED** | Đối chiếu `HostDriver`, `SwarmEngine`, provider worker/runtime, persistence và existing docs |
| Có recommendation cho fresh install/cold/warm client | **VERIFIED** | §2, §4, §6 |
| Đã implement cache runtime | **VERIFIED (source/contract)** | Settings snapshot và verified script bundle có focused tests; model-list cache đã được gỡ và live discovery contract được bảo vệ |
| Chứng minh latency cải thiện | **NOT RUN** | Chưa có benchmark cold-vs-warm trên cùng binary/config/commit |
| Chứng minh không regression runtime live | **NOT RUN** | Chưa restart/replay provider matrix sau implementation |
| Chứng minh release readiness | **NOT VERIFIED** | Đây là design/audit, không phải release evidence |

## 10. Implementation update trong task này

Đã triển khai các phần có blast radius thấp, giữ nguyên authoritative path:

### BackendOS settings snapshot

- `bridge_core/settings_manager.py` có process-local normalized snapshot.
- Cache key gồm absolute settings path và fingerprint `device/inode/mtime_ns/size`; external edit được phát hiện ở lần đọc tiếp theo.
- `save_bridge_settings()` invalidates cache sau khi ghi thành công.
- Caller nhận deep copy, nên request/pipeline không thể mutate object dùng chung.
- Không tạo disk cache mới và không cache prompt-builder/effective request output.

### Electron provider model discovery

- Đã gỡ model-list cache khỏi `src/main.js`, `src/preload.js` và `src/ui/renderer.js`.
- Mỗi `getModels(provider)` thực hiện live discovery trên provider surface; refresh và auto-probe không có cache bypass flag vì không còn list cache.
- `prepareTask()`/model selection vẫn live-verify model pinned trước submit.
- `src/model-cache.js` và model-cache unit test đã bị xóa để tránh dead cache code.
- Verified provider asset bundle cache vẫn giữ nguyên vì nó cache static, hash-verified source chứ không cache provider state.

### Electron verified provider script bundle

- `src/provider-surface.js` cache source strings theo provider asset root/descriptor.
- Trước cache hit, file/manifest signature phải còn nguyên; cache miss hoặc drift gọi lại `verifyProviderAssetSnapshot()`.
- Snapshot drift bị fail-closed; test đã sửa một asset sau lần hit và nhận đúng `runtime hash mismatch`.
- Cache chỉ process-local; không có “last verified” disk marker và Electron không đọc live Chrome Extension checkout.

### Phần cố ý chưa triển khai

- Không thêm cache mới vào Chrome Extension runtime vì static registry/token/update-check/pending lifecycle hiện hữu đã có ownership riêng; không dùng `CacheStorage`.
- Chưa thay đổi UI diagnostic scheduler/TTL ngoài các degraded-state improvements đã có trong worktree; đây là phase riêng cần live measurement trước khi chỉnh.
- Chưa cache queue, task, stream, lease, heartbeat, auth, prompt/response, cookie hoặc DOM control.

### Verification sau implementation

| Check | Result | Evidence |
|---|---|---|
| BackendOS focused cache tests | **VERIFIED** | `python -m pytest tests/test_settings_cache.py -q` → `3 passed` |
| BackendOS settings/provider/scanner/prompt regression | **VERIFIED** | `python -m pytest tests/test_electron_provider_host_routing.py tests/test_mcp_scanner_integration.py tests/test_gemini_prompt_profile.py tests/test_manual_prompt_fastpath.py -q` → `131 passed` |
| BackendOS compile/diff | **VERIFIED** | `python -m py_compile bridge_core/settings_manager.py`; `git diff --check` |
| Electron cache/profile tests | **VERIFIED** | `npm run test:cache` → asset drift test passed; `npm run test:profiles` → profile tests passed |
| Electron syntax | **VERIFIED** | `npm run check` exit `0` |
| Electron contract/provider snapshot | **VERIFIED** | `node --test tests/contract.test.js --test-name-pattern="Electron settings mirror\|pinned provider snapshot\|provider snapshot fails closed\|host loads Gemini and DeepSeek scripts"` → full loaded contract `213 passed` |
| Live cold/warm latency improvement | **NOT RUN** | Chưa có cùng binary/config/commit benchmark trên clean user-data/profile |
| Live provider no-regression canary | **NOT RUN** | Chưa restart/replay provider matrix sau patch |

Các test trên chứng minh source/contract/invalidation/drift behavior; chúng chưa chứng minh latency thực tế hoặc release readiness.

## 11. Audit provenance và workspace safety

Snapshot source được inspect trong phiên audit:

| Repo | Branch | HEAD | Worktree |
|---|---|---|---|
| BackendOS | `codex/electron-cdp-browser-host-g0-g2` | `217f864` | dirty, có pre-existing source/test/docs changes |
| Electron | `main` | `a731606` | dirty, gồm profile/lifecycle/UI/test changes có sẵn |
| Chrome Extension | `main` | `64aa3f9` | clean tại thời điểm audit |

Các dirty changes không thuộc task này không được reset, stage, commit hoặc sửa. Tài liệu mới này chỉ thuộc BackendOS `docs/`; handover được cập nhật ở mức summary để giữ continuity, không xóa lịch sử cũ.

**VERIFIED:** task này không tạo external runtime side effect, không restart process, không đổi settings, không đổi route, không đổi provider assets và không commit/push.
