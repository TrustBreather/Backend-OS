# Prompt for Agent 3 — BackendOS × Electron Behavior Layer

> **ARCHIVED HANDOFF PROMPT:** This prompt is preserved for traceability only.
> Do not execute its implementation instructions as current architecture. The
> authoritative host-routing/lifecycle boundary is now
> [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md), and current
> source/tests take precedence over every historical completion gap or proposed
> ownership assignment in this prompt.

> **Current ChatGPT runtime provenance:** use the self-contained vendored
> `external_electron/third_party/codex-chatgpt-web/6.1.17/full` tree and its
> `provenance.json`. Read
> [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md)
> before any future vendor/runtime refresh. The `6.1.17` sync is already
> implemented; no separate upstream checkout is required by current operations.

Bạn là agent thứ ba thực hiện audit, debug và hoàn thiện migration cross-repo cho BackendOS + Electron Provider Host. Đây là prompt độc lập: hãy đọc toàn bộ prompt này trước khi sửa bất kỳ file nào.

## 0. Mục tiêu thật

Mục tiêu không phải làm cho unit test xanh hoặc làm dashboard hiển thị ready. Mục tiêu là chứng minh bằng source trace, contract test và live runtime evidence rằng pipeline sau đây thực sự chạy đúng:

~~~text
client harness hoặc Codex app
  -> BackendOS public route / owner gate
  -> ChatGPT Hub (chỉ khi Hub option ON)
  -> BackendOS MCP control plane
  -> Gemini/DeepSeek worker thật
  -> provider inject/send/stream/terminal
  -> worker tool_call về đúng interaction owner
  -> client role=tool hoặc Codex gate continuation
  -> exact worker resume
  -> worker result về active Hub
  -> final response về original owner
~~~

Nếu một boundary chưa được chứng minh, phải ghi NOT VERIFIED, BLOCKED hoặc NOT RUN; không được gọi là “đã hoạt động” chỉ vì model/broker test pass.

## 1. Đọc theo thứ tự bắt buộc

Đọc trực tiếp source hiện tại, không tin các completion report cũ:

1. C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\AGENTS.md
2. C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\docs\ELECTRON_BEHAVIOR_LAYER_CHATGPT_BRAIN_CLIENT_TOOL_BROKER_PLAN.md
3. C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\docs\ELECTRON_BACKENDOS_DIFF_BEHAVIOR_AUDIT.md
4. C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\docs\ELECTRON_BEHAVIOR_LAYER_PHASE_G0_BASELINE.md
5. C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\docs\ELECTRON_BEHAVIOR_LAYER_IMPLEMENTATION_REPORT_2026-10-30.md
6. C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron
7. C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension
8. C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full
9. C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\docs\CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md

Implementation report ngày 2026-10-30 đã được đánh dấu HISTORICAL CLAIM — SUPERSEDED / NOT VERIFIED. Không được dùng các câu COMPLETE, VERIFIED across all criteria hoặc GOAL_COMPLETE trong lịch sử để thay thế source/runtime evidence.

## 2. Phạm vi repository và ownership

~~~text
BackendOS
C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated
  owner: public API, prompt/tool contract, MCP, Swarm, stream, persistence,
         broker state, owner/gate policy, recovery

Electron Provider Host
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron
  owner: Electron process/profile/WebContents/CDP, provider adapters,
         provider lifecycle, normalized ProviderEvent

Chrome Extension baseline
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension
  owner: historical Extension route and rollback behavior when Electron OFF

Vendored ChatGPT runtime/source
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full
  owner: immutable third-party source/runtime snapshot; do not patch for BackendOS policy
~~~

BackendOS vẫn là authority duy nhất cho public task/stream/result contract. Electron không được trở thành Swarm scheduler thứ hai, MCP server thứ hai, tool executor thứ hai hoặc parser thứ hai.

codex-chatgpt-web phải được giữ nguyên. Không sửa upstream để né lỗi adapter.

## 3. Hành vi sản phẩm bắt buộc

Đây là bốn mode riêng, không được gộp thành một global switch:

| Electron | ChatGPT Hub | Contract bắt buộc |
|---|---|---|
| OFF | ignored / requires_electron | BackendOS console + Chrome Extension cũ vẫn là route authoritative; native BackendOS tools và worker behavior giữ nguyên |
| ON | OFF | Electron provider-host hiện tại chạy; không có ChatGPT Hub MCP fan-out, không có client-owned worker loop mới, không reverse-push vào Codex app |
| ON | ON + client_harness root | ChatGPT là reasoning Hub; BackendOS MCP chỉ expose launch_as_worker và close_worker; Gemini/DeepSeek là worker; client harness nhận OpenAI tool_calls và gửi role=tool continuation |
| ON | ON + codex_app root | Dùng broker generic nhưng bắt buộc Codex app gate/connector riêng; giữ upstream retained conversation/compaction/new-surface semantics; không suy diễn root này từ client harness |

Quy tắc ownership:

- Client harness phải không cần biết worker thực tế là Gemini hay DeepSeek.
- Worker nhận client-owned tools qua prompt/schema contract của request, không tự nhận BackendOS control tools mặc định.
- BackendOS native console path khi Hub OFF vẫn dùng native BackendOS tools.
- Chỉ Hub mới thấy MCP control tools.
- MCP public surface không expose wait_for_worker hoặc get_worker_result.
- Chỉ có hai public controls: launch_as_worker, close_worker.
- Connector name là setting/profile, không hard-code generic behavior vào Codex Native2; upstream validation/mention behavior phải giữ riêng trong adapter upstream-compatible.
- Client-harness root không được gọi ngược MCP của Codex app khi Codex app đang đóng.
- Codex-app root không nhận unsolicited work nếu gate của nó chưa mở.

## 4. Các gap đã được xác nhận — không được bỏ qua

### 4.1 MCP schema và executor đang lệch

Hiện tại:

- mcp_core/mcp_schema.py công bố:
  - launch_as_worker: task, tab_id, close_after_harvest;
  - close_worker: worker_session_id, tab_id.
- mcp_core/mcp_executor.py lại đọc:
  - provider, job_id, root_session_id;
  - lease_id thay cho worker_session_id.
- Test hiện tại gọi field ngoài schema nên chưa phải MCP contract test thật.
- Schema không khai báo provider, executor mặc định gemini; public contract hiện không yêu cầu DeepSeek được một cách rõ ràng.

Phải định nghĩa một canonical schema duy nhất, validate ở MCP boundary, và test payload JSON-RPC đúng như client/ChatGPT gửi từ tools/list.

### 4.2 MCP launch/close chưa chứng minh lifecycle thật

Hiện tại launch_as_worker chủ yếu tạo broker root/lease và trả text acknowledgement. close_worker chủ yếu đổi lease state.

Không được coi là đạt nếu chưa trace được:

~~~text
MCP tools/call
  -> provider selection
  -> Swarm enqueue / Electron ProviderWorker registration
  -> provider tab/worker identity
  -> inject/send
  -> stream snapshot/done/failed
  -> persisted result
  -> cancellation/close/retirement cleanup
~~~

### 4.3 Electron behavior modules hiện có thể chỉ là scaffold

Phải chứng minh các module trong:

~~~text
external_electron/src/behavior/
~~~

được import và gọi từ production path của main.js, provider-worker.js, codex-chatgpt-surface.js, codex-browser-host.js hoặc backend-client.js. Một file contract test import trực tiếp module không chứng minh runtime đã dùng module đó.

### 4.4 Hub flag chưa được chứng minh là runtime gate

chatgpt_hub_enabled/chatgptHubEnabled hiện có settings/UI/snapshot và MCP tool-list selection, nhưng source audit cho thấy stream/prompt delegation vẫn key off native_sub_agent_enabled.

Phải chứng minh sau reload/restart:

- Hub OFF không kích hoạt behavior layer mới.
- Electron OFF vẫn vào Extension route.
- Electron ON + Hub OFF không có MCP fan-out.
- Chỉ Electron ON + Hub ON mới bật client-owned Hub delegation.

### 4.5 Tool continuation chưa đủ contract

PromptBuilder hiện mới nhận diện trường hợp message cuối cùng là một role=tool. Phải xử lý và test:

- nhiều tool result trong một continuation;
- parallel_tool_calls;
- duplicate result;
- stale/wrong tool_call_id;
- is_error=true;
- client disconnect/cancel trong lúc pending;
- exact worker job/tab resume sau continuation.

### 4.6 Broker state-machine risks

Phải xử lý hoặc ghi rõ acceptance cho:

- collision call_id giữa hai root không được overwrite map;
- duplicate result phải validate root/worker/source owner trước idempotency;
- không complete/close worker khi còn pending client calls nếu chưa có terminal policy rõ ràng;
- cancel/close phải dọn legacy hijacked_sessions và fence late events;
- persistence phải có version/migration/corruption/restart/reconciliation semantics, không chỉ best-effort JSON snapshot.

## 5. Upstream ChatGPT boundary

Giữ nguyên source của codex-chatgpt-web. Trace upstream để phân biệt:

- previous_response_id và response state;
- retained conversation / conversationKey;
- connector identity và requireRetainedConversation;
- compaction handoff;
- fresh/reused surface policy;
- function call/output item semantics;
- cancellation/retry.

Không được biến hành vi upstream Codex app thành mặc định bắt buộc cho ChatGPT Hub. Chính sách phải owner/profile-specific:

~~~text
Codex app profile
  -> giữ retained conversation/compaction/new surface semantics của upstream

ChatGPT Hub profile
  -> dùng upstream-compatible policy được chọn rõ ràng
  -> worker result ưu tiên resume active Hub
  -> không tự mở tab mới chỉ vì worker result vừa về
  -> rotation chỉ khi context pressure/lease loss/recovery/policy trigger
~~~

ChatGPT function call không được coi :::tool text là canonical state nếu structured broker event/continuation cần được giữ.

## 5A. Generic BackendOS MCP connector decision

Use one generic BackendOS MCP Gateway/endpoint with app-specific connector
profiles. Do not build a ChatGPT-only MCP server and do not make one global
conversation, credential, or broker root shared by every app.

```text
BackendOS MCP Gateway
  ├─ auth/session registry
  ├─ connector/profile registry
  ├─ RootInteractionSession + DelegationBroker
  └─ launch_as_worker + close_worker

ChatGPT Web
  -> profile chatgpt_hub
  -> required when Electron ON + ChatGPT Hub ON

Codex/native clone
  -> native/direct flow by default, no BackendOS connection
  -> optional explicit native_app/codex_app adapter to the same gateway
```

Rules:

- Do not infer ownership from display name, `Codex Native2`, or `@codex`.
- Bind MCP session to authenticated registration, owner, gate, profile, root,
  and endpoint scope.
- One endpoint may serve many apps, but roots, leases, calls, credentials,
  cancellation authority, and result paths remain isolated.
- Hub profile exposes only `launch_as_worker` and `close_worker`; legacy QA
  tools are a separate profile.
- A cloned native app can use the gateway if it implements MCP or an explicit
  GateAdapter; do not add a second scheduler/vendor branch in core.
- `launch_as_worker` cannot return only an immediate lease acknowledgement if
  no `wait`/`get_result` tool exists. Prefer an awaitable/long-lived launch
  call returning terminal worker result, or prove a protocol-native progress /
  cancellation continuation supported by the client. Do not secretly add a
  third public polling tool.
- MCP controls Hub-to-BackendOS delegation. Worker client-owned tool calls
  still return through the original OpenAI/Codex gate and resume the exact
  root/lease.

## 6. Workflow bắt buộc trước khi sửa

Không bắt đầu trên mixed dirty worktree mà không ghi baseline:

~~~powershell
git status --short --branch
git rev-parse HEAD
git diff --stat
git diff --check
~~~

Làm riêng cho BackendOS, Electron và Extension. Phân loại untracked thành:

~~~text
source / docs / test / probe / build artifact / runtime artifact / secret-risk
~~~

Không dùng:

~~~text
git reset --hard
git checkout --
git restore --source=...
git clean -fd
force push
~~~

Không stage file unrelated, secret, cookie, raw prompt/response, runtime log, .codegraph, generated dependency/build folder hoặc local handover nếu policy không cho phép.

Checkpoint phải tách được:

~~~text
PRE_CHECKPOINT_HEAD..MIGRATION_BASELINE
  = migration có sẵn trước behavior-layer work

MIGRATION_BASELINE..AGENT3_BRANCH
  = thay đổi riêng của Agent 3
~~~

Nếu không tách được dirty BackendOS an toàn, dừng staging và báo BLOCKED. Không tạo mega-commit từ toàn bộ dirty tree.

## 7. Thứ tự triển khai nếu cần sửa code

### G0 — inventory/baseline

Deliver:

- ownership map;
- current source trace;
- exact MCP schema/executor map;
- producer -> serializer -> schema -> persistence -> consumer field map;
- imports/runtime wiring map;
- baseline tests và known failures;
- checkpoint provenance từng repo.

Không sửa production trước khi G0 reproducible.

### G1 — canonical contracts

Ổn định:

- RootInteractionSession;
- WorkerLease;
- ToolCallEnvelope;
- ToolResultEnvelope;
- InteractionOwner;
- DelegationBroker.

Contract phải có owner/gate/connector/profile, IDs, error/cancel state, version/migration và idempotency rõ ràng.

### G2 — single-worker client-owned loop

Chứng minh thật:

~~~text
client harness
  -> ChatGPT Hub
  -> one real worker
  -> worker client tool_call
  -> OpenAI delta.tool_calls
  -> client role=tool
  -> exact worker resume
  -> worker result
  -> Hub return
  -> final client response
~~~

Không dùng fake final text marker làm assertion duy nhất.

### G3 — Gemini + DeepSeek fan-out

Chứng minh:

- hai worker active cùng root;
- provider selection đúng;
- job/tab/call IDs không collision;
- cùng một client tool không collision;
- một worker fail không xóa worker kia;
- deterministic fan-in;
- root cancel không để orphan;
- late result bị reject/quarantine.

### G4 — owner/gate adapter

Chứng minh riêng:

- client_harness OpenAI gate;
- codex_app Responses/native gate;
- client harness không reverse-push Codex Native2;
- Codex app không nhận work nếu gate đóng;
- connector name configurable và match được với ChatGPT Web connector.

### G5 — ChatGPT Electron Hub integration

Không đóng phase nếu chỉ có dashboard card hoặc contract test. Bắt buộc có:

- production import/wiring;
- exact MCP payload;
- real worker launch/close;
- structured function call identity;
- multi-tool continuation;
- owner/gate validation;
- active Hub result return;
- turn 2+N/compaction/new-tab evidence;
- Electron OFF/Hub OFF negative path.

### G6/G7 — dashboard và live handoff

Dashboard phải báo distinct state, không suy external readiness từ process liveness hoặc runtime key đơn lẻ. Live matrix phải có IDs, config provenance, PID, artifact path, exit code và cleanup status.

## 8. Verification commands nền

Offline baseline:

~~~powershell
cd C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron
npm run check
npm run test:contract
node --test tests/behavior-contracts.test.js

cd C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated
.\.venv\Scripts\python.exe -m pytest -q @(Get-ChildItem -File tests/test_behavior_*.py | ForEach-Object { $_.FullName }) tests/test_native_stream_orchestrator.py tests/test_native_grammar_matrix.py tests/test_electron_provider_host_routing.py
git diff --check
~~~

Các lệnh trên chỉ xác nhận offline contract. Không được gọi chúng là live provider proof.

Live evidence tối thiểu:

- exact source commit và config provenance;
- BackendOS/Electron process PID và port;
- root_id, lease_id, job_id, provider_worker_id, stream_id;
- MCP JSON-RPC request/response;
- provider injection/send/stream markers;
- snapshot -> done/failed/cancelled artifact;
- OpenAI SSE/tool_calls/role=tool payload;
- exact worker resume marker;
- final Hub return;
- provider/lease/tab cleanup;
- no raw secrets/cookies/prompts/tool arguments trong report.

Nếu BackendOS 3210 không chạy, ghi NOT RUN hoặc BLOCKED; không tự biến thành PASS bằng fixture.

## 9. Quy tắc sửa lỗi

- Sửa root cause ở authoritative owner, không duplicate business logic.
- Không thêm hidden fallback để che mất MCP/schema mismatch.
- Không convert structured event thành text chỉ để parser hiện tại pass.
- Không làm yếu assertion.
- Không silently drop field/event/state.
- Không tự ý thay đổi upstream.
- Không thêm public MCP control tool thứ ba.
- Không đưa BackendOS native tool catalog vào worker nếu contract yêu cầu client-owned tools.
- Không tự động retry sau ambiguous provider side effect nếu chưa có acceptance fence/idempotency.
- Mỗi thay đổi phải có regression ở downstream consumer boundary.

## 10. Báo cáo bắt buộc của Agent 3

Trả về theo format:

~~~text
1. Scope và assumption
2. Repository/branch/HEAD/dirty manifest
3. Checkpoint commit IDs và diff commands
4. Source ownership map
5. Contract/schema changes
6. End-to-end field trace
7. State-machine transitions
8. Changed files + ownership rationale
9. Tests/commands + exact exit code
10. Live matrix:
    VERIFIED / PARTIAL / NOT VERIFIED / BLOCKED / NOT RUN
11. Process/artifact/cleanup status
12. Upstream parity scope
13. Unresolved risks
14. Rollback instructions
15. Commit/push state
~~~

Phải trả lời rõ từng câu:

- Client harness có thật sự không biết worker origin không?
- Một root có thật sự chạy Gemini và DeepSeek đồng thời không?
- Worker có gọi client-owned tool và resume sau role=tool thật không?
- MCP launch/close có chạm provider lifecycle thật không?
- Electron behavior code có production-wired không?
- Hub option có runtime gate thật không?
- Electron OFF có giữ nguyên Extension path không?
- MCP có đúng chỉ hai public controls không?
- Schema và executor có cùng field contract không?
- ChatGPT structured function call có giữ identity không?
- Codex app gate có thật sự bắt buộc không?
- Hub result có resume active tab trước rotation không?
- Upstream source có còn nguyên không?

Không đánh dấu complete nếu bất kỳ criterion bắt buộc nào còn NOT VERIFIED, BLOCKED hoặc NOT RUN.

## 11. Kết quả mong đợi

Nếu source hiện tại chưa đạt, hãy nói thẳng “implementation chưa complete” và đưa evidence/root cause/next patch boundary. Không cần cố bảo vệ completion report cũ. Mục tiêu là một cross-repo pipeline đúng và có thể rollback, không phải một report đẹp hoặc một bộ test chỉ chứng minh chính các fixture của nó.
