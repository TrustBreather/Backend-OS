# Electron Dashboard UI “Cực mượt” — Audit và kế hoạch tối ưu

**Ngày audit:** 2026-11-15 (ICT)

**Phạm vi:** Electron Provider Runtime dashboard (`external_electron/src/ui`)

**Mục tiêu:** dashboard phải có cảm giác phản hồi tức thì, ổn định khi runtime đang bận, không giật layout, không làm mất input, và luôn nói đúng trạng thái authoritative của BackendOS.

**Trạng thái:** Audit / kế hoạch triển khai; tài liệu này chưa sửa UI code.

> Đây là tài liệu đánh giá và thiết kế hướng tối ưu, không phải bằng chứng rằng các đề xuất đã được triển khai. Các nhận định được gắn `VERIFIED`, `ASSUMPTION`, `NOT VERIFIED`, `BLOCKED` hoặc `NOT RUN` theo protocol của repo.

## 1. Kết luận ngắn

UI hiện tại đã có một số nền tảng tốt cho cảm giác mượt: render có signature guard, refresh có single-flight, chuyển provider tab có optimistic intent và stale-response protection, input settings được giữ khi backend tạm mất, và các bề mặt lớn đã bỏ `backdrop-filter` trong lớp override hiện tại.

Điểm làm dashboard chưa đạt cảm giác “cực mượt” không nằm chủ yếu ở màu sắc hay thêm animation. Ba vấn đề có ảnh hưởng lớn hơn là:

1. **Geometry chưa được chứng minh là responsive theo kích thước thật của content container.** Ảnh cho thấy card DeepSeek bị cắt ở mép phải. Nếu 1536×864 là toàn bộ viewport thì đây là lỗi P0; nếu ảnh chỉ là crop của cửa sổ lớn hơn thì vẫn thiếu affordance cho overflow. Source hiện có grid ba cột cố định ở overview, `main-content`/`workspace-stage` chặn overflow và chỉ có breakpoint theo viewport, chưa có container-aware layout.
2. **Dashboard đang trộn nhiều lớp trạng thái và nhiều nhịp persistence.** Một số control save ngay, một số save bằng nút “Save changes”, provider settings lại có nút save riêng. Người dùng phải đoán thay đổi nào đã có hiệu lực và thay đổi nào còn pending.
3. **Refresh/render vẫn có thể tạo cảm giác “reload nhẹ”.** `refresh()` đã single-flight nhưng vẫn poll snapshot mỗi 3.5 giây; khi provider state đổi, `renderProviders()` thay toàn bộ `grid.innerHTML`. Signature guard giảm số lần thay DOM, nhưng khi có thay đổi thật thì focus, selection, scroll anchor và visual continuity chưa được bảo đảm bằng keyed patch.

Thứ tự ưu tiên nên là:

| Ưu tiên | Mục tiêu | Lý do |
|---|---|---|
| P0 | Không clipping, không layout shift, không mất input khi refresh | Đây là lỗi cảm nhận ngay lập tức và có thể làm người dùng tưởng app bị hỏng |
| P0 | Phân biệt loading / stale / delayed / error / ready | Trạng thái sai màu hoặc sai ngữ nghĩa làm người dùng thao tác sai |
| P1 | Render theo phần tử thay đổi, refresh adaptive/event-driven | Giảm repaint, DOM churn và request nền |
| P1 | Một mô hình save rõ ràng, feedback tức thì, rollback được | Tránh cảm giác click không có tác dụng hoặc save nửa vời |
| P1 | Tối ưu accessibility, typography, hit target, keyboard flow | Mượt không chỉ là FPS; còn là không phải đoán và không phải click lại |
| P2 | Tinh chỉnh visual polish và animation budget | Chỉ có ý nghĩa sau khi state/layout/interaction đã ổn định |

## 2. Provenance và giới hạn của audit

### 2.1. Bằng chứng đã quan sát

| Nguồn | Kết quả | Phân loại |
|---|---|---|
| Ảnh người dùng cung cấp `D:\Temp\codex-clipboard-94dc948b-d354-4ee4-802d-d23e8ff462c8.png` | 1536×864; thấy top provider rail, sidebar runtime, banner delayed, ba provider card và provider settings | `VERIFIED` cho hình ảnh đã gửi |
| `external_electron/src/ui/index.html` | Có provider rail, sidebar, overview/activity/settings panes, provider settings panels, shared save và provider save | `VERIFIED` từ source hiện tại |
| `external_electron/src/ui/styles.css` | Có grid ba cột, overflow boundaries, nhiều breakpoint, motion preference, `contain: layout paint`, và lớp style override giảm backdrop blur | `VERIFIED` từ source hiện tại |
| `external_electron/src/ui/renderer.js` | Có signature guards, single-flight refresh, optimistic tab intent, dirty-state preservation, model discovery tuần tự và interval refresh 3500 ms | `VERIFIED` từ source hiện tại |
| Runtime visual replay cùng đúng binary/config/commit của source trên | Chưa chạy trong task này | `NOT RUN` |

### 2.2. Artifact không trùng hoàn toàn

Electron repo tại thời điểm audit:

```text
repo:    C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron
branch:  main
HEAD:    19d8927
dirty:   src/ui/index.html (pre-existing user change; preserved)
```

Có hai dấu hiệu source và ảnh không cùng một artifact:

- Ảnh hiển thị banner delayed với nền đỏ/maroon. Source hiện tại có rule `.error-banner.status-banner-delay` chuyển trạng thái delayed sang border/nền xanh tại `src/ui/styles.css:2207-2211`.
- Ảnh hiển thị prompt provider trực tiếp bên dưới heading. `src/ui/index.html:320-333` hiện đã gom một phần ChatGPT prompt/session/connector settings vào `<details>`; thay đổi này đang dirty và không được task này chỉnh sửa.

Do đó:

- Nhận xét visual trực tiếp từ ảnh là `VERIFIED` cho ảnh.
- Nhận xét implementation là `VERIFIED` cho source hiện tại.
- Kết luận “ảnh là runtime của đúng source hiện tại” là `NOT VERIFIED`.
- Không được dùng ảnh một mình để kết luận performance, state correctness hay artifact readiness.

## 3. Acceptance criteria cho một UI thật sự mượt

Các con số dưới đây là **target để đo**, không phải kết quả đã đạt. Chúng cần được kiểm chứng trên đúng build/config/runtime trước khi gọi là pass.

### 3.1. Phản hồi cảm nhận được

| Property | Target | Evidence cần có |
|---|---:|---|
| Pointer/keyboard feedback | visual feedback trong cùng frame, mục tiêu ≤16.7 ms | Performance trace + event timestamp |
| Chuyển sidebar/settings tab | không chặn bởi network; panel mới xuất hiện ≤100 ms sau click | UI trace với backend chậm/disconnected |
| Chuyển provider tab | optimistic visual switch ≤50 ms; authoritative reconciliation tách riêng | intent id + snapshot marker |
| Save click | hiện `Saving…` ngay cùng frame; kết quả success/error/stale rõ ràng | save-state log và DOM assertion |
| Hover/focus | không làm card/rail nhảy vị trí; không tạo reflow đáng kể | layout-shift trace, video hoặc geometry sample |
| Scroll | không long task >50 ms trong interaction; không scroll ngang ẩn | PerformanceObserver + geometry assertion |
| First useful paint | shell/nav/actions dùng được trước khi diagnostic probes hoàn tất | cold-start trace; không claim từ unit test |

### 3.2. Tính đúng của trạng thái

Mỗi provider phải có state machine hiển thị được ít nhất:

```text
unknown
→ loading / probing
→ ready / idle
→ busy / accepted / streaming
→ stale / delayed
→ error / auth_required / unavailable
→ recovering / ready hoặc error
```

UI không được biến `delayed diagnostics` thành `BackendOS offline`, không được biến `accepted` thành `completed`, và không được xoá một state mới hơn bằng snapshot cũ.

Mỗi state observable cần có:

- trạng thái hiện tại;
- thời điểm cập nhật hoặc độ tươi (`updated just now`, `stale 4s`);
- nguồn authoritative (`BackendOS`, `Electron host`, `Extension`);
- action hợp lệ tiếp theo (`Open view`, `Cancel`, `Retry`, `Reconnect`, `Settings`);
- lỗi/giới hạn nếu có.

### 3.3. Geometry

Ở mọi kích thước cửa sổ được hỗ trợ:

- không có content quan trọng bị cắt ngoài viewport mà không có affordance;
- provider cards không bị nén đến mức mất title/status/action;
- không xuất hiện horizontal overflow ẩn;
- khi snapshot đổi, chiều cao card và scroll anchor không nhảy không cần thiết;
- settings panels không làm overview trở thành một “bức tường” dài không có context.

## 4. Những gì hiện tại đã làm đúng và nên giữ

Không nên tối ưu bằng cách xoá các guard hiện có. Các phần dưới đây là nền tảng tốt:

1. **Không render lại khi dữ liệu không đổi.** `renderer.js:29-35`, `121-136` và `932-941` dùng signature để bỏ qua cập nhật không có thay đổi.
2. **Refresh single-flight.** `renderer.js:1281-1287` đặt `refreshQueued` khi một refresh đang chạy, tránh overlap trực tiếp.
3. **Optimistic tab intent có rollback.** `renderer.js:1588-1604` đổi visual state trước, gắn intent version và khôi phục tab cũ khi request thất bại.
4. **Dirty settings không bị snapshot ghi đè.** `renderer.js:932-946`, `1011-1059` bảo vệ input chưa save và hiển thị “unsaved edits preserved” khi BackendOS tạm unavailable.
5. **Provider tab close có lifecycle confirmation.** `renderer.js:1625-1647` không xoá tab khỏi renderer như thể đã thành công trước khi BackendOS xác nhận worker retired.
6. **Motion có preference và reduced-motion path.** `renderer.js:37-61` và `styles.css:1594-1609` đã có cơ chế tắt animation/transition.
7. **Một số surface lớn đã giảm chi phí compositor.** `styles.css:1804-1813` tắt `backdrop-filter` cho provider tabs, sidebar, monitor/settings cards và provider drawer trong lớp override; provider card có `contain: layout paint` tại `styles.css:1886-1891`.
8. **Activity có cap và raw diagnostics đóng mở được.** `renderer.js:1107-1135` chỉ lấy tối đa 120 event cho timeline và 40 event cho raw view.

Đây là các invariant cần được giữ trong mọi patch tiếp theo.

## 5. Audit chi tiết và đề xuất tối ưu

### 5.1. P0 — Geometry và responsive container

**Evidence:**

- `styles.css:796-804` đặt `.provider-grid` thành `repeat(3, minmax(0, 1fr))`.
- `styles.css:497-505` đặt `.main-content { overflow: hidden; }`.
- `styles.css:528-532` đặt `.workspace-stage { overflow: hidden; }`.
- `styles.css:1641-1646` cho `.overview-pane` chỉ `overflow-y: auto`, không có chiến lược horizontal overflow rõ ràng.
- Ảnh 1536×864 cho thấy provider thứ ba bị cắt ở cạnh phải.

**Rủi ro:** Nếu viewport thực sự chỉ rộng 1536 px, người dùng không thể biết/click toàn bộ DeepSeek card; nếu đây là crop, layout vẫn chưa tự chứng minh được ranh giới content và window.

**Đề xuất:**

1. Đo geometry thật trong runtime trước khi sửa:

   ```js
   ({
     viewport: [innerWidth, innerHeight],
     dpr: devicePixelRatio,
     bodyScroll: [document.body.scrollWidth, document.body.clientWidth],
     stageScroll: [workspaceStage.scrollWidth, workspaceStage.clientWidth],
     gridScroll: [providerGrid.scrollWidth, providerGrid.clientWidth]
   })
   ```

2. Chuyển quyết định số cột từ viewport breakpoint thuần sang **container-aware layout**. Chỉ dùng ba cột khi mỗi card còn đủ min width; nếu không tự chuyển 2 rồi 1 cột.
3. Giữ `min-width: 0` ở mọi grid/flex child và kiểm tra `scrollWidth > clientWidth` trong test.
4. Nếu sản phẩm cố ý hỗ trợ horizontal provider deck, phải hiển thị scroll affordance/gradient và keyboard navigation; không được `overflow: hidden` làm người dùng mất content.
5. Không dùng `transform: scale` hoặc zoom để “nhét” ba card vào một viewport nhỏ; đó chỉ che lỗi geometry và làm chữ khó đọc.

**Acceptance:**

- `VERIFIED` khi 1536×864, 1280×800, 1024×768 và một viewport DPR 1.25 không clipping content quan trọng.
- `NOT VERIFIED` cho runtime hiện tại vì task chưa chạy geometry probe đúng artifact.

### 5.2. P0 — First paint và progressive hydration

**Evidence:** `renderer.js:1283-1347` đợi `window.backendos.getSnapshot()` rồi hydrate nhiều nhóm: provider catalog, Electron lane, settings, providers, runtime, MCP scanner và activity. Banner có nhánh “diagnostics are temporarily delayed” tại `renderer.js:1313-1322`, cho thấy snapshot có thể reachable nhưng một hoặc nhiều probe chậm.

**Rủi ro:** Một probe chậm có thể làm người dùng thấy UI chưa sẵn sàng dù shell và một phần state đã dùng được. Banner delayed nếu dùng màu error sẽ làm cảm giác “app đang hỏng”.

**Đề xuất:**

1. Render shell/nav/provider skeleton từ local HTML ngay lập tức.
2. Hydrate theo tầng:

   ```text
   T0: window shell + navigation + cached last-known summary
   T1: backend reachable + authoritative settings availability
   T2: provider state + active task
   T3: optional MCP/scanner/model diagnostics
   ```

3. Tách `backend down`, `backend reachable but diagnostics delayed`, `snapshot stale`, `provider unavailable` thành các status tone khác nhau:

   - down: đỏ, có action kiểm tra/reconnect;
   - delayed: amber/neutral, không dùng language “offline”;
   - stale: xám/amber, hiển thị timestamp;
   - ready: xanh, không pulse liên tục.

4. Không hiển thị spinner cho tác vụ dự kiến dưới 150–200 ms; dùng delayed indicator để tránh flicker.
5. Cached state chỉ được dùng với nhãn stale rõ ràng; không gọi cache là live.

**Compatibility invariant:** `/v1/bridge_settings` vẫn authoritative; optional probe lỗi không được làm settings loaded biến thành writable giả. Invariant này đã được nêu trong `docs/ELECTRON_DASHBOARD_4000MS_BACKEND_TIMEOUT_ROOT_CAUSE_2026-11-06.md` và phải giữ nguyên.

### 5.3. P0 — Status hierarchy và semantic truth

**Evidence:** Card hiện render `stateLabel(state)`, `Worker`, `Task`, `Authentication`, action và lifecycle trong `renderer.js:137-177`. Ảnh cho thấy một card có status `ACCEPTED` màu amber và card khác `IDLE` màu green, nhưng không có timestamp, phase explanation hoặc next action ngoài button.

**Rủi ro:** `ACCEPTED` dễ bị đọc như warning hoặc completed; `Ready`, `Authenticated`, `Extension`, `Unverified` nằm trong cùng trường “Authentication” nhưng không cùng semantic level.

**Đề xuất hierarchy cho card:**

```text
Provider name + transport
Primary state: Ready / Working / Needs sign-in / Delayed / Error
Secondary facts: account/session, worker assigned, task id (collapsed/copyable)
Next action: Open view / Cancel / Retry / Reconnect
Last updated: relative time + source
```

Nên đổi mapping:

| Hiện tại | Vấn đề | Hướng hiển thị |
|---|---|---|
| `ACCEPTED` | Không nói đang ở phase nào | `Accepted · waiting for provider` hoặc `Working` + phase detail |
| `Authentication: Ready` | “Ready” không phải auth | `Account ready` / `Sign-in required` / `Probe unverified` |
| `Managed` | Internal ownership | secondary label `Electron-managed`, có tooltip |
| Worker `910003` | Hữu ích cho debug nhưng nặng với người dùng | `Worker assigned` + copy/details |
| Task id raw | Có thể dài, gây noise | truncate + copy + full value trong details |

**Không được** đổi state label chỉ để làm UI “đẹp” nếu mapping làm mất distinction giữa accepted, streaming, done, cancelled và failed.

### 5.4. P0/P1 — Refresh và render strategy

**Evidence:**

- `renderer.js:1281-1347` single-flight nhưng `setInterval(refresh, 3500)` tại `renderer.js:1725-1728` vẫn gọi refresh đều khi idle.
- `renderer.js:121-178` tạo lại toàn bộ provider card bằng `grid.innerHTML` khi signature provider thay đổi.
- `renderer.js:1112-1127` cũng thay toàn bộ timeline bằng `timeline.innerHTML` khi activity signature đổi.

**Rủi ro:** Khi task chuyển phase, toàn bộ card subtree bị recreate; focus, selection, hover state, text selection và scroll anchor có thể mất. Polling không cần thiết khi cửa sổ bị background hoặc provider idle làm tăng request/CPU contention. Đây là UX risk dù backend vẫn đúng.

**Đề xuất theo thứ tự:**

1. Giữ single-flight và queued refresh hiện tại.
2. Thay fixed interval bằng scheduler có các mode:

   | Runtime state | Refresh strategy |
   |---|---|
   | Window hidden/minimized + all provider idle | pause hoặc backoff dài |
   | Window visible + all idle | poll chậm, ví dụ 5–10 s; target cần đo |
   | Active task/streaming | event-driven nếu có, fallback poll nhanh có giới hạn |
   | Save/probe in flight | refresh theo completion signal, không tự tạo storm |
   | Backend error | exponential backoff có cap và nút retry rõ |

3. Render provider bằng keyed nodes:

   - create card một lần;
   - patch status/text/action từng node;
   - không thay node nếu value không đổi;
   - giữ focus và `document.activeElement` nếu action vẫn tồn tại;
   - giữ `scrollTop`/scroll anchor khi cập nhật không ảnh hưởng chiều cao.

4. Activity timeline nên append/prepend delta thay vì dựng lại 120 item; nếu cần clear thì clear theo generation id.
5. Model discovery không được là prerequisite của first usable paint.

**Acceptance:**

- snapshot cũ không được overwrite intent mới;
- refresh khi hidden không tạo request storm;
- click/focus/scroll không bị mất khi provider state đổi;
- không có long task >50 ms do renderer patch trong canary.

### 5.5. P1 — Provider settings: giảm scroll, giảm context switching

**Evidence:** `renderer.js:105-119` lấy các provider settings panel từ drawer template, gắn vào từng provider section và đặt drawer hidden. CSS `styles.css:1655-1685` đặt card và settings panel thành các hàng/cột trong cùng overview grid. Source hiện tại vẫn có drawer markup tại `index.html:310-365`, nhưng flow chính đang render inline; `index.html:320-333` còn có `details` cho một phần advanced settings.

**Rủi ro:** Overview trở thành một trang dài: người dùng nhìn card runtime, sau đó gặp prompt settings của ChatGPT/Gemini/DeepSeek liên tiếp. Thông tin operational và configuration bị trộn. Card có thể cao/không đồng đều khi một provider có nhiều controls hơn.

**Hướng đề xuất:**

1. Overview card chỉ giữ summary và primary action.
2. `Configure` mở side sheet/drawer của đúng provider; provider settings không nằm đồng thời dưới cả ba card.
3. Side sheet có:

   - title/provider identity;
   - dirty indicator;
   - sticky save footer;
   - `Esc` đóng, focus trap, restore focus;
   - close confirmation chỉ khi có unsaved changes;
   - “Applied to new sessions”/“Applies immediately” theo contract thật.

4. Nếu vẫn giữ inline mode, mỗi provider settings phải là accordion có trạng thái đóng mặc định, không tự thay DOM parent khi user đang edit.
5. Không tạo hai bản UI có cùng field id/authority. Một control chỉ có một owner và một persistence path.

**Cảnh báo compatibility:** Provider-specific settings có prompt/connector/tool behavior. Chỉ chuyển vị trí presentation; không tạo store thứ hai, không đổi field name, không gửi secret xuống renderer. Các boundary parity hiện có trong `docs/ELECTRON_EXTENSION_DASHBOARD_PARITY.md` phải được giữ.

### 5.6. P1 — Save semantics: một mô hình nhất quán

**Evidence:**

- Shared settings save bằng `saveSettingsBtn` tại `renderer.js:1391-1417`, gọi `Promise.all` cho settings, client pacing và DeepSeek retry.
- Một số control save ngay khi `change`: auto-approve tại `renderer.js:1358-1370`, Temporary Chat tại `renderer.js:1372-1388`, pacing/retry sliders tại `renderer.js:1419-1462`.
- Provider settings có nút save riêng tại `renderer.js:1506-1522`.

**Rủi ro:** User không biết toggle nào đã commit, toggle nào chỉ dirty; “Saved” của một nhánh có thể đứng cạnh failure của nhánh khác. `Promise.all` cũng không tự cung cấp partial-result explanation nếu một operation thành công và operation khác thất bại.

**Chọn một trong hai policy và ghi rõ trong UI:**

**Policy A — Explicit save:**

- mọi control trong cùng một scope chỉ dirty local;
- sticky footer “Save changes” + “Discard”;
- save transaction có version/etag nếu backend hỗ trợ;
- success chỉ khi authoritative GET/readback khớp;
- failure giữ input, nêu field/operation failed.

**Policy B — Auto-save:**

- mỗi control có pending/saving/saved/error;
- debounce cho text/slider;
- rollback rõ nếu backend reject;
- undo trong thời gian ngắn;
- không hiển thị nút Save mang tính giả.

Với dashboard này, **Policy A cho group settings + Policy auto-save chỉ cho các preference độc lập** là phương án ít gây bất ngờ nhất, nhưng phải đánh dấu đây là quyết định UX trước khi code.

### 5.7. P1 — Model discovery và các tác vụ chậm không chặn UI

**Evidence:** `renderer.js:1208-1279` đặt `dynamicModelsLoading`, disable button, rồi `for ... of providers` gọi `await window.backendos.getModels(provider)` tuần tự. `autoProbeGeminiModel()` tại `renderer.js:1548-1557` có deadline 30 giây và retry mỗi 1 giây.

**Rủi ro:** Một provider chậm làm provider sau phải đợi; user thấy settings “đang đọc model menus” lâu dù những phần khác dùng được. Auto-probe 30 giây sau startup tạo activity nền khó đoán.

**Đề xuất:**

- first paint dùng `Auto / Live Probed` ngay;
- probe từng provider độc lập bằng `Promise.allSettled` hoặc queue bounded;
- cache theo provider + surface/session revision;
- stale-while-revalidate: dùng danh sách cũ có nhãn stale trong khi probe mới chạy;
- cancel/ignore kết quả probe cũ bằng generation id;
- không thay `<select>` nếu option list không đổi;
- nút probe phải có progress theo provider (`ChatGPT…`, `Gemini…`) thay vì một message chung;
- deadline và retry được hiển thị là diagnostic operation, không làm status của BackendOS thành error.

### 5.8. P1 — Top provider rail: ít nhiễu, dễ hiểu, không nhảy

**Evidence:** `index.html:10-77` có Runtime, All, Motion, EXT/ELEC và ba provider clusters; `styles.css:87-106` dùng fixed rail với `overflow-x: auto`, scrollbar ẩn; `styles.css:112-148` cho cluster hover transform và glow.

**Vấn đề UX:**

- cùng một provider xuất hiện ở top rail và card; state được lặp thêm ở sidebar;
- `EXT`/`ELEC` là shorthand nội bộ, không thân thiện nếu không hover;
- scrollbar ẩn làm nhiều tab hơn không có affordance;
- hover `translateY(-1px)` trên rail khiến hit target có cảm giác di chuyển;
- `--window-controls-reserve` hard-code `208px`/`188px` có thể làm content rail hụt width trên các window decoration khác nhau.

**Đề xuất:**

1. Tách hai khái niệm:

   - **workspace navigation:** Runtime / provider tabs;
   - **transport mode:** Extension / Electron segmented control có label đầy đủ trong tooltip/accessibility name.

2. Dùng state dot nhỏ + label phase; không lặp worker id trong tab nếu không cần.
3. Giữ tab width ổn định; không transform theo hover, chỉ đổi background/border.
4. Khi tab overflow:

   - hiện gradient edge hoặc nút scroll;
   - keyboard arrow/Home/End;
   - không ẩn scrollbar mà không có tín hiệu khác.

5. Nếu native window controls có thể cung cấp inset, dùng giá trị runtime; nếu không, cần test nhiều window size và decoration.

### 5.9. P1 — Motion/compositor budget

**Evidence:** Source có nhiều `box-shadow`, `filter`, `backdrop-filter`, animation keyframes và `transition: all` trong các selector cũ; đồng thời có lớp override giảm backdrop blur và provider card `contain: layout paint`.

**Nguyên tắc:** “Mượt” = frame ổn định, không phải nhiều animation.

**Nên giữ:**

- animation chỉ trên `opacity`/`transform` của phần tử nhỏ;
- reduced-motion và motion toggle;
- `contain` cho card/timeline khi không phá accessibility/overflow;
- shadow tĩnh nhẹ trên surface lớn.

**Nên giảm/bỏ:**

- `backdrop-filter` trên surface lớn hoặc fixed overlay;
- pulse liên tục cho mọi trạng thái ready;
- hover transform làm thay geometry/hit position;
- `transition: all`, thay bằng property list;
- glow nhiều lớp trên từng provider card khi có ba card cùng lúc;
- background grid/full-window pseudo-element nếu profiler cho thấy repaint.

**Visual rule:** Không dùng animation để che delay backend. Khi backend chậm, dùng trạng thái tĩnh có timestamp và action; không cho spinner chạy vô hạn.

### 5.10. P1 — Typography, contrast và information density

**Evidence:** `styles.css` có nhiều label 8–11 px, đặc biệt metadata/activity/setting description. Ảnh cho thấy card có khoảng trống lớn nhưng text operational lại nhỏ và nhạt.

**Đề xuất:**

- body/control text chính tối thiểu 12–13 px ở desktop; metadata có thể 11 px nhưng không dùng cho thông tin duy nhất;
- tăng contrast cho label/value pair;
- title/status/action cùng một visual scan line;
- dùng monospace chỉ cho worker/task/port, không dùng cho prose;
- truncate internal id nhưng có copy/full value;
- giảm câu mô tả dài trong card; đưa giải thích dài vào tooltip/details;
- status pill không chỉ dựa màu; luôn có text + icon/shape ổn định.

Không tự động đổi toàn bộ palette theo ảnh. Palette hiện tại đã có accent theo provider; cần đo contrast và giữ provider distinction, đặc biệt mint/violet/blue trên dark surface.

### 5.11. P1 — Accessibility và keyboard smoothness

**Evidence:**

- Focus ring tồn tại tại `styles.css:72-76`.
- Settings tabs tại `index.html:123-130` có `role="tab"`, nhưng markup hiện không cho thấy `aria-selected`, `aria-controls`, id tương ứng hoặc keyboard arrow behavior.
- `errorBanner` tại `index.html:94` chưa có `role="alert"`/`aria-live` trong markup.
- Nhiều scrollbar bị ẩn tại `styles.css:1037`, `1619`.
- Close tab là `.tab-close-btn` dạng `span` bên trong button tại `index.html:40-73`; click delegation có xử lý nhưng semantics keyboard riêng chưa rõ.

**Đề xuất:**

1. Settings tab implement đúng ARIA tablist: `aria-selected`, `aria-controls`, `tabindex`, Arrow/Home/End.
2. Nav pane có `aria-current`/`aria-controls` và focus không mất khi đổi pane.
3. Error/status banner có `role` và live announcement phù hợp; tránh đọc lại mỗi poll nếu message không đổi.
4. Close provider tab là button thật hoặc có role/keyboard semantics rõ, không lồng button vào button.
5. Hit target cho action chính ≥36 px desktop; control nhỏ phải có keyboard equivalent và tooltip không phải nguồn thông tin duy nhất.
6. Không ẩn scrollbar nếu đó là tín hiệu duy nhất cho content còn tiếp tục.
7. Test zoom 125%/150%, high contrast và reduced motion.

### 5.12. P1 — Privacy và diagnostics surface

**Evidence:** `renderActivity()` render `event.message`, `task_id`, `tool_name`, source và raw JSON vào UI tại `renderer.js:1117-1135`. Settings parity doc xác nhận secret/API key không được gửi renderer; đây là invariant cần giữ.

**Rủi ro:** Nếu backend event message chứa prompt hoặc sensitive metadata, Activity/raw view có thể hiển thị dữ liệu không nên xuất hiện trên dashboard.

**Đề xuất:**

- event schema phân biệt `public_message` và `debug_message`;
- redaction ở authoritative producer trước khi tới renderer, không chỉ CSS hide;
- task id/worker id copyable nhưng có policy retention;
- raw diagnostics chỉ dành cho explicit details, có warning nếu có sensitive data;
- không đưa token, cookie, raw prompt, API key hoặc clipboard content vào activity event.

## 6. Thiết kế target cho luồng người dùng

### 6.1. Mở dashboard

```text
window created
→ shell/nav usable immediately
→ last-known snapshot shown as stale (nếu có)
→ backend reachability resolves
→ provider states hydrate independently
→ optional probes/models arrive without blocking controls
```

Người dùng phải click được Settings/Activity trước khi MCP Scanner hoặc live model probe hoàn tất.

### 6.2. Đổi provider preferred

```text
click provider tab
→ selected tab đổi ngay
→ control hiển thị “Selecting …”
→ authoritative setSettings
→ fresh snapshot có revision mới
→ success: mark preferred
→ failure/stale: rollback đúng intent mới nhất + message có action
```

`renderer.js:1588-1604` đã có nền tảng optimistic intent; patch sau cần giữ behavior này và thêm visual pending/error thay vì chỉ đổi class.

### 6.3. Save settings

```text
edit
→ dirty marker + scope rõ
→ click save
→ feedback cùng frame
→ save request có operation id
→ authoritative readback
→ success hoặc rollback/error; input không biến mất
```

Nếu nhiều backend operation cùng save, UI cần hiển thị từng result hoặc transaction contract thật. Không dùng chữ `Saved` nếu mới chỉ request POST thành công mà chưa chứng minh GET/readback phù hợp.

## 7. Lộ trình triển khai khuyến nghị

### Phase 0 — Instrument và xác minh artifact

1. Xác định đúng binary/config/commit dùng để chụp ảnh.
2. Chạy geometry probe ở các kích thước/DPR đã nêu.
3. Thêm PerformanceObserver tạm thời cho long task/layout shift, hoặc dùng DevTools trace nếu không muốn sửa source.
4. Đo baseline:

   - snapshot latency theo endpoint/phase;
   - refresh frequency khi idle/hidden/active;
   - DOM node count trước/sau provider update;
   - `scrollWidth/clientWidth`;
   - focus/scroll preservation;
   - frame drops khi click tab, save, activity update.

**Gate:** không chỉnh visual dựa trên ảnh nếu provenance vẫn không khớp.

### Phase 1 — P0 behavior

1. Fix/verify container-aware provider grid và overflow affordance.
2. Tách first paint khỏi optional diagnostics.
3. Chuẩn hoá semantic status model và status tones.
4. Giữ dirty input và intent version qua mọi refresh/save.

### Phase 2 — P1 rendering/interaction

1. Keyed patch cho provider cards và activity list.
2. Adaptive/event-driven refresh với single-flight hiện hữu.
3. Một save policy rõ ràng; operation status/rollback/readback.
4. Provider settings side sheet/accordion, một owner cho mỗi control.
5. Model discovery song song có cache/cancel/generation id.

### Phase 3 — P1/P2 polish

1. Typography/contrast/hit target.
2. ARIA/keyboard/focus trap.
3. Top rail simplify và overflow affordance.
4. Animation/compositor budget, reduced-motion verification.

## 8. Verification matrix bắt buộc sau khi code

### 8.1. Static/contract checks

| Check | Expected |
|---|---|
| `node --check src/ui/renderer.js` | exit 0 |
| `node --check src/ui/provider-catalog.js` | exit 0 |
| Electron `npm run check` | exit 0, không có lint regression |
| UI contract tests | assert status mapping, dirty preservation, stale intent, tab ARIA |
| `git diff --check` | exit 0 |

### 8.2. Runtime visual matrix

Mỗi case phải chạy đúng binary/config/commit và ghi lại exit/cleanup:

| Case | Required assertion |
|---|---|
| 1536×864, 3 providers idle | không clipping/horizontal overflow; tất cả action visible |
| 1536×864, active task | state đổi không làm mất focus/scroll; cancel có feedback tức thì |
| 1280×800 và 1024×768 | grid chuyển layout hợp lý, không text/action chồng nhau |
| DPR 1.25/1.5 | không crop ngoài viewport, không hit target lệch |
| Backend delayed | shell/settings available theo tier; banner không nói offline sai |
| Backend down | stale/disabled state rõ; unsaved input không mất |
| provider update out-of-order | intent mới thắng; response cũ không overwrite |
| model probe slow/fail | provider khác vẫn dùng được; retry/cancel rõ |
| Activity 120+ events | scroll ổn định, cap/virtualization đúng, raw details không tự mở |
| reduced motion | không animation/transition gây delay; layout vẫn đúng |
| keyboard only | tab/rail/settings/drawer/close/save đi được và focus visible |

### 8.3. Cross-layer evidence

Dashboard UI không được coi là verified chỉ vì DOM render đúng. Cần trace:

```text
BackendOS authoritative snapshot
→ preload/IPC response
→ renderer state
→ visible status/action
→ user action
→ IPC mutation
→ authoritative readback
→ visible confirmed state
```

Các case save, provider selection, cancel, reconnect và stale snapshot phải có downstream assertion; HTTP 200 hoặc button text `Saved` một mình chưa đủ.

## 9. Những shortcut không được dùng

- Không tăng timeout toàn cục để che snapshot/refresh chậm.
- Không thêm `setTimeout`/sleep cố định để “làm mượt” race mà không có state/event condition.
- Không tắt error banner hoặc đổi mọi lỗi thành `Loading…`.
- Không xoá dirty guard để snapshot mới ghi đè input.
- Không làm yếu assertion chỉ vì screenshot đã nhìn “đỡ hơn”.
- Không duplicate settings store giữa Electron và Extension.
- Không đưa secret/raw prompt/clipboard vào renderer hoặc activity.
- Không claim 60 FPS, atomic save, race-free, production-ready hay release-ready nếu chưa có trace/evidence tương ứng.

## 10. Acceptance accounting của tài liệu này

| Criterion | Status | Evidence |
|---|---|---|
| Đánh giá visual từ ảnh người dùng | `VERIFIED` | Ảnh 1536×864 đã được inspect; các điểm clipping/banner/card được ghi nhận |
| Trace implementation UI hiện tại | `VERIFIED` | `external_electron/src/ui/index.html`, `styles.css`, `renderer.js` và line references trong tài liệu |
| Phân biệt ảnh và source artifact | `VERIFIED` | Screenshot/source mismatch về banner và ChatGPT details; dirty state ghi rõ |
| Đề xuất tối ưu theo priority, contract và evidence | `VERIFIED` | Sections 5–8, có target và acceptance |
| Chứng minh runtime hiện tại đã đạt “cực mượt” | `NOT RUN` | Chưa chạy đúng binary/config/commit live replay/performance trace |
| Chứng minh không còn clipping ở mọi viewport | `NOT VERIFIED` | Chưa có geometry matrix runtime |
| Chứng minh refresh/render không tạo jank | `NOT VERIFIED` | Chưa có Performance trace/long-task evidence sau patch |
| Chứng minh save/readback và stale response đúng | `NOT RUN` | Task này chỉ viết audit, không thay code và không chạy E2E |

## 11. Kết luận hành động

Nếu chỉ có một vòng triển khai, nên làm **Phase 0 + Phase 1** trước: xác minh artifact, đo geometry, bỏ clipping, tách progressive hydration và chuẩn hoá status semantics. Đây là phần tạo khác biệt lớn nhất cho cảm giác mượt và độ tin cậy.

Sau đó mới làm keyed rendering/adaptive refresh và save policy. Visual polish như glow, gradient, animation chỉ nên làm cuối; nếu layout/state còn nhảy thì thêm hiệu ứng sẽ làm lỗi nổi bật hơn chứ không làm UI mượt hơn.

## 12. Post-change implementation result — 2026-11-15

Phần P0/P1 đã được triển khai trong Electron commit `079b8cd` (`perf(ui): smooth provider dashboard refresh and layout`). Commit chỉ chứa các file thuộc task:

- `external_electron/src/ui/renderer.js`
- `external_electron/src/ui/styles.css`
- `external_electron/tests/ui-smoothness-contract.test.js`

### Evidence sau triển khai

`VERIFIED`:

- `npm run check` — exit `0`.
- `node --test tests/ui-smoothness-contract.test.js` — `3/3` pass.
- `npm run test:contract` trên runtime workspace hiện tại — `214/214` pass.
- Live CDP geometry probe trên đúng Electron dashboard target, viewport thực tế `1244×786`, `devicePixelRatio=1.25`:
  - `body`, `main`, `overview pane`, `provider grid` đều có `scrollWidth == clientWidth`;
  - provider cards không vượt `grid` bounds.
- CDP emulation matrix sau khi reload đúng UI source:
  - `1536×864`: 3 cột, khoảng `389px/card`, không overflow;
  - `1280×800`: 2 cột, khoảng `470px/card`, settings panels đúng row;
  - `1024×768`: 2 cột, khoảng `385px/card`, không overflow;
  - `800×700`: 2 cột đều khoảng `409px` trong body min-width `940px`, không tạo implicit track.

### Behavior đã thay đổi

- Provider deck dùng container-aware layout và media fallback để không tạo implicit column khi legacy `max-width: 980px` rule cùng tồn tại.
- Provider cards, settings panels và save action được map explicit row/column ở layout 3/2/1 cột.
- Hover không còn dịch card/tab/button theo trục Y, giữ hit target ổn định.
- Dashboard refresh chuyển từ fixed `setInterval(refresh, 3500)` sang scheduler:
  - active task/streaming: `1200ms`;
  - idle visible: `5000ms`;
  - diagnostic error: `7500ms`;
  - hidden/minimized: `15000ms`;
  - visibility change quay lại visible sẽ trigger refresh sớm;
  - single-flight và queued refresh hiện hữu vẫn được giữ.

`NOT VERIFIED`:

- Chưa chứng minh long-task/frame-time trong một full user interaction trace; geometry không overflow không đồng nghĩa đã chứng minh 60 FPS.
- Chưa chạy clean-worktree full contract vì detached worktree không có runtime dependency/assets giống workspace Electron đang chạy; lỗi quan sát được là provider asset hash mismatch và `Cannot find module 'electron'`. Đây được phân loại `ENVIRONMENTAL/BLOCKED`, không phải kết quả của UI contract.
- Chưa claim release-readiness hoặc production stability cho toàn bộ Electron runtime.
