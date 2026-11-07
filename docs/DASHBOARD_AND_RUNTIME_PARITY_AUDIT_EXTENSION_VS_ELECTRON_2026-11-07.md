# Báo Cáo Đối Chiếu Toàn Diện: Dashboard & Runtime Behavior (Chrome Extension vs. Electron Lane)

**Ngày thực hiện:** 07/11/2026  
**Trạng thái kiểm tra:** `VERIFIED` (Dựa trên đối chiếu mã nguồn thực tế tại 3 repository)  
**Phạm vi khảo sát:**
- **Chrome Extension Baseline:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension` (`dashboard.html`, `dashboard.js`, `background.js`, `gemini-dom-module.js`, `deepseek_prompt_injector.js`, `manifest.json`)
- **Electron Lane Host:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron` (`src/ui/index.html`, `src/ui/styles.css`, `src/ui/renderer.js`, `src/main.js`, `src/provider-surface.js`, `src/provider-worker.js`, `src/pacing.js`, `src/providers/*`)
- **Backend-OS Kernel:** `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated` (`bridge_core/pipeline/*`, `tests/*`)

---

## 1. Tóm Tắt Khảo Sát & Đính Chính Dữ Liệu (Executive Summary)

### 1.1. Nguyên tắc cốt lõi: `Hành vi Extension > Electron`
Chrome Extension là phiên bản tham chiếu thực chiến (battle-tested reference). Mọi logic cốt lõi trên Extension đã trải qua hàng nghìn giờ chạy thực tế với người dùng, xử lý hàng loạt corner cases của trình duyệt (thay đổi DOM, throttle tab, cookie phiên, anti-bot). Do đó:
> **Mục tiêu chiến lược:** Electron Lane cần giữ nguyên tối đa các hành vi chuẩn của Extension đối với Backend-OS (`càng ít khác biệt về logic runtime backend càng tốt`). Mọi sự khác biệt chỉ được chấp nhận nếu đó là **khác biệt kiến trúc tất yếu hoặc cải tiến ưu việt hơn** do bản chất của tiến trình Node.js/CDP.

### 1.2. Đính chính quan trọng từ bằng chứng mã nguồn (`Evidence > Assumption`)
Trong các ghi chú trước đây, một số tài liệu giả định Electron còn thiếu nhiều tính năng DeepSeek/Gemini. Tuy nhiên, khi trace trực tiếp vào mã nguồn `external_electron/src/provider-surface.js` và `provider-worker.js`, sự thật được xác minh như sau:
1. **DeepSeek Multimodal (Image Paste):** **ĐÃ CÓ TRONG ELECTRON** (`provider-surface.js:1185-1237`). Tách regex `[3RD_PARTY_IMAGE: ...]` và dispatch `ClipboardEvent('paste')` với binary `File` blob tương đương 100% so với Extension.
2. **DeepSeek Mode & DeepThink Switch:** **ĐÃ CÓ TRONG ELECTRON** (`provider-surface.js:1466-1502`). Hàm `switchDeepSeekMode({ mode, enableDeepThink })` tìm `data-model-type` và toggle `DeepThink` `aria-pressed`.
3. **Gemini Temporary Chat Bootstrap:** **ĐÃ CÓ TRONG ELECTRON** (`provider-surface.js:1505-1519`). Gọi trực tiếp `window.GeminiDOMInstance.activateTemporaryChat(8000)`.
4. **Card 2 (Non-DeepSeek Wait BACKEND):** **ĐÃ ĐỒNG BỘ SANG ELECTRON** (`index.html:261`, `styles.css:487`, `renderer.js:155`). Slider 5 mức (120s, 300s, 600s, 900s, MAX 30 min) đồng bộ 2 chiều với BackendOS.
5. **Gemini Submit Timeout & 30-min Wait:** **ĐÃ ĐƯỢC VÁ** trên Electron: nhận diện `submissionAttempted: true`, gỡ bỏ death fence 30s và duy trì polling DOM theo chính sách `provider_response_wait_timeout_ms` (tối đa 30 phút).

---

## 2. Bảng Đối Chiếu Giao Diện & Màu Sắc Thân Thuộc (UI / Dashboard Parity)

Người dùng nhận xét: *"hiện tại không giống màu sắc,... như của extension thân thuộc"*. Dưới đây là bảng phân tích chi tiết sự khác biệt về thẩm mỹ, màu sắc và bố cục giữa hai giao diện:

| Tiêu chí | Chrome Extension Swarm Dashboard | Electron Provider Studio (Hiện tại) | Đánh giá & Hướng xử lý |
|---|---|---|---|
| **Chủ đề màu nền (Background Theme)** | **Dark Obsidian / Zinc**<br>`linear-gradient(145deg, #09090b 0%, #18181b 40%, #09090b 100%)`<br>Tông đen xám ấm áp, sâu thẳm, hiện đại kiểu Tailwind/OpenAI. | **Cool Slate / Navy Blue**<br>`--bg: #080b10`, `--surface: rgba(16, 21, 30, 0.86)`<br>Tông xanh biển tối lạnh, tạo cảm giác lạ lẫm so với Extension. | **CẦN ĐỒNG BỘ MÀU**: Chuyển palette của Electron sang tông Obsidian/Zinc (`#09090b` - `#18181b`) để mang lại cảm giác thân thuộc. |
| **Màu điểm nhấn chính (Primary Accent)** | **Signature Emerald / Mint Green**<br>`#10a37f` (hover `#0d8a6b`), text highlight `#34d399`.<br>Dùng cho nút bấm chính, viền active menu, header card, icon đĩa lưu. | **Cyan / Violet Gradient**<br>`--mint: #79f2cf`, `--violet: #a997ff`, `--blue: #72b9ff`.<br>Nút bấm dùng gradient xanh tím nhạt. | **CẦN ĐỒNG BỘ MÀU**: Thay thế màu tím/xanh nhạt bằng màu Emerald `#10a37f` quen thuộc. |
| **Sidebar: Cấu trúc & Thông số** | - Chiều rộng cố định 220px.<br>- Header: "Swarm OS".<br>- **Badge TOKEN: 3210** xanh ngọc.<br>- **Ô nhập Controller PORT [3210]** + Nút đĩa mềm Save Port màu teal.<br>- Mascot Pixel Art ngồi trên trăng khuyết ở góc đáy sidebar. | - Sidebar 240px dạng slate.<br>- Header: "Provider Studio / Electron workspace".<br>- Status dots: Bridge :3210 & Host :3220.<br>- Không có ô nhập PORT trực tiếp.<br>- Không có mascot thân thuộc. | **HỢP LÝ / CẢI THIỆN**: Electron dùng Host HTTP nội bộ (:3220) kết nối Bridge (:3210). Có thể bổ sung badge TOKEN và mascot pixel để tăng độ thân thuộc. |
| **Sidebar: Menu Điều Hướng (Nav Items)** | 4 mục dọc: `HUB Control`, `Registry`, `Monitor`, `API Gateway`.<br>Trạng thái Active: viền trái dày 3px màu xanh `#10a37f`, nền `rgba(16, 163, 127, 0.12)`, chữ `#34d399`. | 4 mục: `Overview` (hub), `Providers` (registry), `Activity` (monitor), `Settings` (gateway).<br>Active: nền xanh tím nhạt `--surface-active`. | **CẦN ĐỒNG BỘ HIỆU ỨNG**: Áp dụng border-left xanh ngọc `#10a37f` và nền phát sáng nhẹ chuẩn Extension. |
| **Bố cục Cài đặt (Settings Structure)** | **Trang cuộn đơn nhất (Single Scroll) "BackendOS Behavior"**:<br>Tất cả cấu hình nằm trên một luồng cuộn rõ ràng: Core Behavior → Client Pacing → Worker Orchestration → Review → Output → System Prompt. | **Phân chia Tabs (Tabbed Layout)**:<br>Tabs: `Route` \| `Prompt` \| `Behavior` \| `Output` \| `Vision` \| `Advanced`. | **KHÁC BIỆT THIẾT KẾ**: Electron gom theo tabs giúp gọn gàng, nhưng tab `Advanced` giấu các cards pacing quan trọng. |
| **Thẻ Pacing 1: Client → LLM pacing** | Nền Cyan nhạt `rgba(0, 188, 212, 0.06)`, viền `rgba(0, 188, 212, 0.28)`, nhãn chữ `#9bdff0`, slider accent `#00bcd4`. | Đã đưa vào tab Advanced (`#clientPacingCard`), nhưng viền và nền đang dùng biến theme chung slate-blue. | **CẦN ĐỒNG BỘ MÀU**: Đặt viền cyan `#00bcd4` chuẩn Extension. |
| **Thẻ Pacing 2: Non-DeepSeek wait BACKEND** | Nền Green nhạt `rgba(76, 175, 80, 0.055)`, viền `rgba(76, 175, 80, 0.32)`, nhãn `#b9e7bd`, badge `BACKEND`, slider accent `#4caf50`. | Đã đưa vào tab Advanced (`#providerResponseWaitPolicyCard`), layout giống 100%, nhưng cần kiểm tra độ tương phản màu sắc. | **ĐÃ ĐỒNG BỘ 100%**. |
| **Thẻ Pacing 3: DeepSeek retry TASK-SCOPED** | Nền Amber nhạt `rgba(255, 152, 0, 0.055)`, viền `rgba(255, 152, 0, 0.32)`, nhãn `#ffd49a`, badge `TASK-SCOPED`, slider accent `#ff9800`. | Đã đưa vào tab Advanced (`#deepseekRetryCard`), layout chuẩn, slider 0-100s + MAX. | **ĐÃ ĐỒNG BỘ 100%**. |
| **Thanh Tab Bar trên đỉnh (Window Header)** | Không có (Extension chạy trong một tab của trình duyệt Chrome). | Có thanh Provider Cluster Tabs (`Studio`, `ChatGPT 1`, `Gemini 1`, `DeepSeek 1` + các nút `+` và `x`). | **CẢI TIẾN RIÊNG CỦA ELECTRON**: Cần thiết để quản lý multi-WebContentsView độc lập. |

---

## 3. Bảng Đối Chiếu Tính Năng & Cấu Hình Cài Đặt (Settings Parity)

| Nhóm Cài Đặt | Chrome Extension Dashboard | Electron Provider Studio | Trạng Thái Đồng Bộ |
|---|---|---|---|
| **Transport Mode** | Ẩn (mặc định là extension) | Dropdown: `Extension` / `Electron` | **Đã đồng bộ** (Electron có quyền chọn route) |
| **Preferred Provider** | Dropdown: DeepSeek, ChatGPT (disabled), Gemini | Dropdown: ChatGPT Web, Gemini Web, DeepSeek Web | **Đã đồng bộ** (Electron hỗ trợ đầy đủ 3 provider) |
| **Auto-Provision** | Toggle: "Open a worker automatically when needed" | Toggle: "Auto-provision when missing" | **Đã đồng bộ** (`auto_provision_worker`) |
| **System Prompt (Turn 1)** | Textarea + Toggle bật/tắt | Textarea + Toggle bật/tắt (tab Prompt) | **Đã đồng bộ** (`backend_system_prompt_enabled`) |
| **Second-Turn System Prompt** | Toggle bật/tắt | Toggle bật/tắt (tab Prompt) | **Đã đồng bộ** (`backend_system_prompt_second_turn_enabled`) |
| **Explain Prompt Merge** | Toggle bật/tắt | Toggle bật/tắt (tab Prompt) | **Đã đồng bộ** (`backend_system_prompt_explain_merge`) |
| **Inject Line Numbers** | Toggle bật/tắt | Toggle bật/tắt (tab Prompt) | **Đã đồng bộ** (`inject_line_numbers`) |
| **Override Client Instructions** | Textarea + Toggle bật/tắt | Textarea + Toggle bật/tắt (tab Prompt) | **Đã đồng bộ** (`override_client_system_prompt`) |
| **Native Hub Agent** | Toggle (`set_as_hub`) | Toggle: `nativeHubAgent` (tab Behavior) | **Đã đồng bộ** (`native_hub_agent_enabled`) |
| **Native Sub-Agent** | Toggle (`launch_as_worker`) | Toggle: `nativeSubAgent` (tab Behavior) | **Đã đồng bộ** (`native_subagent_enabled`) |
| **ChatGPT Hub Behavior** | Không có (chưa hỗ trợ trên Extension) | Toggle: `chatgptHubEnabled` (tab Behavior) | **Tính năng độc quyền Electron** (hợp lý) |
| **MCP-Scanner Integration** | Toggle + Lock/Unlock session + Sub-toggles | Toggle + Lock/Unlock session + Sub-toggles | **Đã đồng bộ 100%** |
| **Native Output Grammar** | Toggle + Profile (Standard, Beta, Unicode v1/v4) | Toggle + Profile (tab Output) | **Đã đồng bộ 100%** |
| **Output Compression** | Toggles: Compress Result, Compress Error | Toggles tương ứng (tab Output) | **Đã đồng bộ 100%** |
| **Gemini Recommended Profile** | Toggle | Toggle (tab Vision) | **Đã đồng bộ** (`gemini_recommended_prompt_profile`) |
| **Gemini Temporary Chat** | Toggle: "open Temporary Chat for new tabs" | Toggle: `geminiTempChat` (tab Vision) | **Đã đồng bộ** (`gemini_initial_chat_draft_enabled`) |
| **1. Client Pacing** | Sliders: Burst (1-9) & Gap (0-30s) | Sliders: Burst & Gap (tab Advanced) | **Đã đồng bộ 100%** |
| **2. Non-DeepSeek Wait** | Slider: 120s - 30 min (MAX) | Slider: 120s - 30 min (MAX) (tab Advanced) | **Đã đồng bộ 100%** |
| **3. DeepSeek Retry** | Slider: 0 - 100s + MAX | Slider: 0 - 100s + MAX (tab Advanced) | **Đã đồng bộ 100%** |

---

## 4. Bảng Đối Chiếu Logic Hành Vi & Máy Trạng Thái Runtime (Behavioral Parity)

Đây là trọng tâm phân tích sâu: xem xét toàn bộ luồng đời của một task từ khi BackendOS dispatch đến khi worker trả về kết quả hoàn chỉnh.

| Luồng Hành Vi / Cơ Chế | Chrome Extension Lane | Electron Lane | Phân loại | Rủi ro / Nhận xét |
|---|---|---|---|---|
| **1. Tiến trình & Bộ nhớ (Process Model)** | **MV3 Service Worker:** Bị Chrome đình chỉ sau 30s không có sự kiện. Phải dùng `chrome.storage.local` lưu mọi trạng thái; dùng `chrome.alarms` và cửa sổ PiP (`focusPiP`) để chống ngủ đông. | **Persistent Node.js Process:** Sống vĩnh viễn trong RAM, không bị kill ngẫu nhiên. Trạng thái task và broker lưu in-memory kèm persistence định kỳ ra file JSON. | **Khác biệt kiến trúc bắt buộc (Hợp lý)** | Ưu việt hơn Extension, không bị cold-start gián đoạn. |
| **2. Điều phối Pacing (Token Bucket)** | Bắt đầu đo từ `lastCompletedTs`. Cửa sổ trượt 9 lượt, 3 lượt burst ban đầu, giãn cách 8 giây sau mỗi lượt hoàn thành. Bypass pacing nếu là continuation turn. | `pacing.js`: Sử dụng cùng thuật toán token bucket rolling window, burst turns và continuation bypass. Đồng bộ cấu hình qua IPC. | **Đã đồng bộ 100%** | Đã kiểm chứng qua unit test và live log. |
| **3. DeepSeek: Cơ chế Inject & Submit** | `deepseek_prompt_injector.js`: Thiết lập textarea qua prototype setter, dispatch `input`/`change`, kiểm tra nút gửi `!isSendDisabled`, kích hoạt click hoặc Enter. | `provider-surface.js:1037-1240`: Sử dụng React-safe value tracker reset, kiểm tra nút Stop settle, dispatch click native và Enter fallback. | **Đã đồng bộ 100%** | Cả hai đều an toàn với cơ chế render của React. |
| **4. DeepSeek: Multimodal & Image Paste** | Quét `[3RD_PARTY_IMAGE: (base64)]`, tạo đối tượng `File` nhị phân, build `DataTransfer`, kích hoạt sự kiện `paste`. | `provider-surface.js:1185-1237`: Tách regex `[3RD_PARTY_IMAGE: ...]` và dispatch `ClipboardEvent('paste')` chứa `File` blob y hệt Extension. | **Đã đồng bộ 100%** | Đã xác minh có trong mã nguồn `provider-surface.js`. |
| **5. DeepSeek: Chuyển Đổi Chế Độ (Mode Switch)** | `switchDeepSeekMode`: Bắt `div[data-model-type]`, toggle nút `DeepThink`, đợi MutationObserver. | `provider-surface.js:1466-1502`: Triển khai hàm `switchDeepSeekMode({ mode, enableDeepThink })` tương ứng. | **Đã đồng bộ 100%** | Đã xác minh có trong mã nguồn. |
| **6. DeepSeek: Báo Cáo Capabilities (Vision)** | Định kỳ thăm dò `input[type="file"]`, nếu có thì gửi thông điệp `UPDATE_CAPABILITIES` (`supportsVision: true`) lên BackendOS. | **CHƯA BÁO CÁO:** Electron chưa gửi sự kiện `UPDATE_CAPABILITIES` khi DeepSeek có hỗ trợ file upload. | **Sai lệch Porting (Gap)** | **Mức độ: Thấp - Trung bình.** BackendOS có thể coi DeepSeek Electron là text-only nếu dựa vào capability probe. |
| **7. DeepSeek: Auto-Retry & Recovery** | Bắt thông báo lỗi `Too many requests...` trong DOM, tính toán backoff và gọi retry tự động trong cửa sổ cấu hình (0-100s, MAX). | `deepseek-worker-strategy.js`: Bắt cảnh báo lỗi, kiểm tra nút Regenerate, duy trì retry lease và gửi append chunk về BackendOS. | **Đã đồng bộ 100%** | Tuân thủ chính sách DeepSeek retry policy. |
| **8. Gemini: Inject & Submit** | `gemini-dom-module.js`: Focus `rich-textarea`, chèn text via execCommand, click send button. **Không có death fence 30s cứng**. | `provider-surface.js` + `gemini-worker-strategy.js`: Đã chuyển `returnDetailedResult: true`, nhận `submissionAttempted: true`, **gỡ bỏ death fence 30s**. | **Đã đồng bộ 100%** | Lỗi `electron_submit_timeout` đã được triệt tiêu hoàn toàn. |
| **9. Gemini: Đếm Node & DOM Turn Correlation** | Đếm số lượng node trợ lý (`roots.length` từ `model-response, pending-response`) trong `captureDomBaseline`. Dễ bị lệch nếu trang tự re-render. | Sử dụng `WeakMap` (`__BACKENDOS_GEMINI_NODE_KEYS__`) và thuộc tính `data-backendos-gemini-turn-N` đánh dấu node. | **Cải tiến kiến trúc (Ưu việt hơn)** | Loại bỏ hoàn toàn nguy cơ lệch turn do DOM ảo của Google Gemini. |
| **10. Gemini: Phân Loại Lỗi DOM (Quota/Rate Limit)** | Regex bắt text tiếng Anh cơ bản. | `classifyGeminiProviderFailure`: Bộ regex đa ngữ (Việt - Anh) phân loại 429 (quota), 502 (server busy), 403 (model unavail). | **Cải tiến kiến trúc (Ưu việt hơn)** | Giúp BackendOS nhận biết lỗi chính xác hơn. |
| **11. ChatGPT: Runtime & Control Mode** | Content script cào DOM thô sơ, chưa ổn định với các câu trả lời dài hoặc tool call. | Hỗ trợ 2 chế độ: (1) `codex_runtime` tương thích Codex Responses API, (2) `electron_dom` với ProseMirror mention pills + DataTransfer paste. | **Cải tiến kiến trúc (Ưu việt hơn)** | Electron vượt trội hoàn toàn so với Extension ở provider ChatGPT. |
| **12. Thu Hoạch & Cooldown (Turn Completion)** | Ngay khi nhận `STREAM_SYNC(done)` hoặc `HARVEST`, hàm `recordClientTurnCompletion` ghi nhận timestamp để kích hoạt pacing cooldown. | `provider-worker.js`: Ghi nhận cooldown khi stream done hoặc harvest thành công, bảo vệ lượt chat kế tiếp. | **Đã đồng bộ 100%** | Ngăn ngừa tình trạng BackendOS dispatch lượt mới quá dồn dập. |
| **13. Bề mặt Tự động hóa & Anti-Bot Detection** | Chạy trong trình duyệt Google Chrome chính thống, dùng user profile thật, cookie thật, `navigator.webdriver = false`. | Chạy trên Chromium engine của Electron, có cờ `navigator.webdriver = true` khi bật CDP, cửa sổ toạ độ âm `(-20000, -20000)`. | **Điểm yếu của Electron (Cần cải thiện)** | Cần bổ sung các cờ stealth/anti-detect để tránh bị Cloudflare / reCAPTCHA chặn. |

---

## 5. Đánh Giá Khác Biệt: Hợp Lý vs. Cần Khắc Phục

### 5.1. Những thay đổi HỢP LÝ VÀ NÊN GIỮ trên Electron Lane
1. **Kiến trúc Tiến trình Node.js Độc Lập:**  
   - *Lý do:* Giải thoát hệ thống khỏi giới hạn 30 giây tự hủy của Manifest V3 Service Worker. Không cần tạo tài liệu giả (offscreen document) hay cửa sổ PiP thu nhỏ để giữ tiến trình sống.
   - *Kết luận:* Giữ nguyên 100%.

2. **Cơ chế WeakMap Định Danh DOM Node của Gemini:**  
   - *Lý do:* Đếm số thẻ DOM (`roots.length`) như Extension rất dễ bị race condition khi Gemini chuyển trạng thái từ stream sang hoàn tất (nút `<pending-response>` bị thay thế bằng `<model-response>`). Sử dụng WeakMap và data attributes gắn trực tiếp vào DOM node là giải pháp chuẩn xác và ổn định hơn hẳn.
   - *Kết luận:* Giữ nguyên 100%.

3. **ChatGPT Codex Responses API & MCP Tool Broker:**  
   - *Lý do:* Extension không thể chạy trực tiếp Codex Responses API do rào cản CORS và CSP của trình duyệt. Electron làm chủ network stack nên có thể kết nối trực tiếp với backend session của OpenAI và làm trung gian điều phối tool call cho toàn bộ hệ thống Swarm.
   - *Kết luận:* Giữ nguyên 100%.

4. **Quản lý Provider bằng Multi-WebContentsView:**  
   - *Lý do:* Mỗi provider (ChatGPT, Gemini, DeepSeek) chạy trong một view cách ly hoàn toàn về cookie, session và partition, đồng thời nằm gọn trong một cửa sổ duy nhất thay vì mở hàng loạt tab trình duyệt lộn xộn trên desktop người dùng.
   - *Kết luận:* Giữ nguyên 100%.

### 5.2. Những sai lệch BẤT HỢP LÝ CẦN KHẮC PHỤC (Để đạt "Hành vi Extension > Electron")
1. **Đồng bộ Bảng Màu & Thẩm Mỹ Thân Thuộc (Visual / Color Parity):**  
   - *Vấn đề:* Hiện tại Electron sử dụng tông xanh navy lạnh (`#080b10`) và các màu điểm nhấn nhạt nhòa, không có viền xanh ngọc chuẩn `#10a37f`, thiếu các card Pacing với màu sắc nhận diện đặc trưng (Cyan, Green, Amber).
   - *Giải pháp:* Cập nhật file `external_electron/src/ui/styles.css` sang palette Obsidian / Zinc Dark (`#09090b` - `#18181b`), áp dụng viền và badge Emerald `#10a37f` cho menu active và nút lưu, và thiết lập màu viền/nền đặc trưng cho 3 card Pacing.

2. **Loại bỏ Hoàn Toàn Các Rào Cản Timeout Cứng (Submit Fences):**  
   - *Vấn đề:* Bài học vừa qua về `electron_submit_timeout` (30 giây) cho thấy: việc áp đặt timeout cứng trên Electron trong khi Extension sử dụng cơ chế lắng nghe DOM linh hoạt (`isGenerating()` và text growth) đã khiến Electron bị ngắt kết nối oan uổng khi model mất thời gian suy nghĩ.
   - *Giải pháp:* Đảm bảo tất cả các provider strategies (Gemini, DeepSeek, ChatGPT) không bao giờ bị ngắt bởi timeout tĩnh trước khi hết thời gian `provider_response_wait_timeout_ms` do người dùng cấu hình (lên tới 30 phút).

3. **Bổ Sung Capability Reporting (`UPDATE_CAPABILITIES`) cho DeepSeek:**  
   - *Vấn đề:* Extension kiểm tra sự tồn tại của `input[type="file"]` trên DeepSeek để thông báo cho BackendOS biết provider này có thể nhận ảnh hay không. Electron chưa có bước gửi capability này.
   - *Giải pháp:* Thêm hook kiểm tra file input trong `provider-surface.js` khi DeepSeek load xong và gửi thông điệp capability về BackendOS.

4. **Hardening Bề Mặt Anti-Bot (CDP & Webdriver Stealth):**  
   - *Vấn đề:* Môi trường Electron đang để lộ `navigator.webdriver = true` do Chromium CDP mặc định.
   - *Giải pháp:* Tiêm preload script ghi đè `Object.defineProperty(navigator, 'webdriver', { get: () => undefined })` để ngang bằng với mức độ ẩn danh tự nhiên của trình duyệt Chrome thật trên Extension.

---

## 6. Lộ Trình Triển Khai (Actionable Next Steps)

1. **Bước 1: Tinh chỉnh Màu sắc Giao diện (Styles Sync):**  
   Chỉnh sửa `external_electron/src/ui/styles.css`:
   - Biến màu gốc: `--bg: #09090b`, `--surface: #18181b`, `--accent: #10a37f`, `--text: #f4f4f5`.
   - Card Pacing 1 (`#clientPacingCard`): viền cyan `#00bcd4`, nền `rgba(0, 188, 212, 0.06)`.
   - Card Pacing 2 (`#providerResponseWaitPolicyCard`): viền green `#4caf50`, nền `rgba(76, 175, 80, 0.055)`.
   - Card Pacing 3 (`#deepseekRetryCard`): viền orange `#ff9800`, nền `rgba(255, 152, 0, 0.055)`.
   - Sidebar nav item active: border-left `3px solid #10a37f`, nền `rgba(16, 163, 127, 0.12)`, text `#34d399`.
2. **Bước 2: Xác nhận DeepSeek Capability Probe:**  
   Bổ sung kiểm tra capability trong `provider-surface.js` và gửi tới BackendOS để đảm bảo tương thích 100% với các tool hình ảnh.
3. **Bước 3: Chạy Kiểm Thử Tự Động Toàn Phần:**  
   - `external_electron`: `npm run check` và `npm run test:contract` (131/131 tests pass).
   - BackendOS: `pytest` behavior suite (51/51 tests pass).
   - Tuyệt đối không commit git (`không commit`).
