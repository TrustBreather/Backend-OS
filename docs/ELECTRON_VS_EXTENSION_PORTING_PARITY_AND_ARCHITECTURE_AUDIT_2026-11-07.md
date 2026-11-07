# Báo Cáo Đối Chiếu Kiến Trúc & Sai Lệch Porting: Chrome Extension vs. Electron Lane

**Ngày kiểm tra:** 07/11/2026  
**Phạm vi đối chiếu:**
- **Chrome Extension Baseline:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension`
- **Electron Host:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`
- **Backend-OS Kernel:** `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`

---

## 1. Mục Tiêu & Cơ Sở Khảo Sát

Khi di chuyển (port / migration) các provider worker từ nền tảng **Chrome Extension (Manifest V3)** sang **Electron Host độc lập**, có hai nhóm khác biệt xuất hiện:
1. **Khác biệt kiến trúc bắt buộc (Necessary / Intentional Architectural Divergences):** Do bản chất runtime của Electron (Node.js Process, toàn quyền OS, CDP trực tiếp, BrowserHost) khác biệt hoàn toàn so với Chrome Extension (bị sandbox, worker bị kill sau 30s, CSP hạn chế, giao tiếp postMessage qua isolated world). Những điểm này **cần phải khác** để Electron hoạt động tối ưu.
2. **Sai lệch phát sinh do Porting (Accidental Porting Regressions / Gaps):** Những tính năng, guard clauses, hoặc cơ chế phụ trợ từng có trên Extension nhưng khi chuyển giao sang Electron đã bị bỏ sót, gọt tỉa hoặc triển khai chưa trọn vẹn, có thể gây ra lỗi runtime ngầm (như bài học về pacing cooldown và submit hang vừa được xử lý).

Báo cáo này phân loại toàn diện, minh bạch dựa trên bằng chứng mã nguồn (`Evidence > Assumption`).

---

## 2. Bảng Đối Chiếu Tổng Thể (Parity Matrix)

| Thành phần / Tính năng | Chrome Extension Lane | Electron Lane | Phân loại | Mức độ rủi ro |
|---|---|---|---|---|
| **Process Lifecycle** | Ephemeral MV3 Service Worker (tự hủy sau 30s idle) | Persistent Node.js Main Process (`main.js` + `provider-worker.js`) | Kiến trúc bắt buộc | Đã kiểm soát (vừa vá time-decay) |
| **Client Pacing & Burst** | Rolling window + continuation bypass (`taskBypassesFreshPacing`) | Đồng bộ với Extension (`pacing.js` + `provider-worker.js`) | Đã vá đồng bộ | Đã khắc phục 100% |
| **DeepSeek: Prompt Submit** | `deepseek_prompt_injector.js`: `execCommand` + prototype setter + valueTracker reset + `!isDisabled` guard | `provider-surface.js`: `submitDeepSeek` trực tiếp, check Stop settle, valueTracker reset, `!isSendDisabled` guard | Đã vá đồng bộ | Đã khắc phục 100% |
| **DeepSeek: Mode / DeepThink Switch** | `switchDeepSeekMode`: Tự động click `data-model-type` & `DeepThink` toggle button với MutationObserver | **CHƯA CÓ TRONG ELECTRON**: Không có logic chuyển đổi chế độ hoặc toggle DeepThink | **Sai lệch porting (Gap)** | **Trung bình - Cao** |
| **DeepSeek: Multimodal / Image Paste** | `deepseek_prompt_injector.js`: Tách regex `[3RD_PARTY_IMAGE: ...]` và dispatch `ClipboardEvent('paste')` dạng binary File | `provider-surface.js`: Chỉ nhận raw text, không bóc tách image URL hay dispatch clipboard paste | **Sai lệch porting (Gap)** | **Cao** (khi có tool image) |
| **DeepSeek: Capabilities / Vision** | Polling `input[type="file"]`, gửi `UPDATE_CAPABILITIES` lên BackendOS | **CHƯA CÓ TRONG ELECTRON**: Không kiểm tra hay báo cáo capabilities | **Sai lệch porting (Gap)** | **Thấp - Trung bình** |
| **DeepSeek: Auto-Retry / Regenerate** | Content script interval 2s: bắt warning path SVG, tính delay backoff, dispatch main world | Node.js `deepseek-worker-strategy.js`: thăm dò DOM `waitForDeepSeekRegenerate`, gọi `beginRetry` gửi append retrying | Kiến trúc thích ứng | Hoạt động tốt |
| **Gemini: Sniffer Interception** | `sniffer-bridge.js` + `sniffer-injected.js`: monkey-patch fetch/XHR, bắn `SWARM_GEMINI_SNIFFER` | `page-bridge.js`: gom event vào `window.__BACKENDOS_CDP__`, Node.js drain định kỳ | Kiến trúc thích ứng | Hoạt động ổn định |
| **Gemini: DOM Baseline & Turn Key** | Đếm số lượng node (`assistantCount`) trong `captureDomBaseline` | Đánh dấu ID tuần tự qua `WeakMap` (`__BACKENDOS_GEMINI_NODE_KEYS__` + `backendos-gemini-turn-N`) | **Cải tiến kiến trúc (Ưu việt hơn)** | Hoạt động rất tốt |
| **Gemini: DOM Terminal Fallback** | `armDomTerminalFallback` chạy trong page content script | Node.js `gemini-worker-strategy.js` quản lý watchdog `geminiTerminalTimer` và settle fencer | Kiến trúc thích ứng | Hoạt động tốt |
| **Gemini: Phân loại lỗi DOM** | Dựa trên HTTP error & text thô | `classifyGeminiProviderFailure`: Regex đa ngữ (Anh / Việt) bắt quota, rate limit, server error chuyển 429/502 | **Cải tiến kiến trúc (Ưu việt hơn)** | Hoạt động rất tốt |
| **Gemini: Temporary Chat Bootstrap** | `gemini-adapter.js`: xử lý `BOOTSTRAP_PROVIDER` (`initial_chat_draft`) gọi `dom.activateTemporaryChat(8000)` | Có setting `gemini_initial_chat_draft_enabled` nhưng **chưa wire logic thực thi** | **Sai lệch porting (Gap)** | **Thấp** |
| **ChatGPT: Runtime & Control** | DOM scraper / content script (`chatgpt_monitor.js` + `chatgpt-injector.js`) | Codex Browser Host (`codex-browser-host.js` + `codex-runtime.js` + CDP Network stream) | **Cải tiến kiến trúc (Ưu việt hơn)** | Hoạt động rất tốt |
| **ChatGPT: Auto-Approve Dialogs** | Không có (hoặc xử lý thủ công) | `CHATGPT_UPSTREAM_DOM_COMPAT`: Tự động click "Allow/Confirm/Cho phép" dialogs qua MutationObserver | **Cải tiến kiến trúc (Ưu việt hơn)** | Rất tiện lợi |
| **Anti-Bot & Automation Surface** | Native Google Chrome browser profile (an toàn cao) | Mặc định lộ Electron UA, `navigator.webdriver = true` khi attach CDP, toạ độ offscreen `(-20000, -20000)` | Đã lập báo cáo audit độc lập | Cần hardening theo Roadmap |

---

## 3. Khác Biệt Kiến Trúc Bắt Buộc (Hợp Lý & Cần Phải Thế)

### 3.1. Mô hình Runtime: Persistent Node.js Process vs. Ephemeral MV3 Service Worker
* **Chrome Extension:** Chạy theo chuẩn Manifest V3. Google Chrome chủ động đình chỉ (suspend/kill) Service Worker sau mỗi 30 giây không có sự kiện. Do đó:
  - Extension không duy trì được bộ nhớ RAM liên tục.
  - Phải liên tục đọc/ghi vào `chrome.storage.local`.
  - Pacing state trước đây bị reset tự nhiên khi Service Worker thức dậy.
* **Electron Host:** Chạy trên tiến trình Node.js độc lập (`main.js`). Tiến trình này sống vĩnh viễn trong suốt phiên làm việc của người dùng.
  - *Lợi ích:* Không có độ trễ khởi động lại (cold start); kết nối WebSocket/IPC tới BackendOS là thường trực; quản lý worker pool mượt mà và tập trung.
  - *Yêu cầu kiến trúc:* Các hàng đợi trong bộ nhớ (`turnStarts`, `eventTail`, `pendingSnapshot`) bắt buộc phải có cơ chế suy giảm theo thời gian (time decay) hoặc giải phóng rõ ràng.

### 3.2. Ranh giới Thực thi & Cơ chế Giao tiếp (IPC / CDP vs. PostMessage / Isolated Worlds)
* **Chrome Extension:** 
  - Bị giam trong sandbox tiện ích. Giao tiếp giữa Page Main World và Service Worker phải bắc cầu qua 3 chặng: `Main World -> window.postMessage -> Content Script (Isolated World) -> chrome.runtime.sendMessage -> background.js`.
  - Không thể đọc response body của network requests ở mức extension API nếu trang chặn CORS.
* **Electron Host:**
  - Node.js sở hữu trực tiếp Chromium Engine qua `webContents` và Chrome DevTools Protocol (`debugger`).
  - Có thể thực thi script trực tiếp vào bất kỳ ngữ cảnh nào (`worldId: 0` hay `worldId: 1`), lắng nghe sự kiện mạng ở tầng protocol (`Network.dataReceived`), hoàn toàn không bị rào cản CSP hay giới hạn extension.

### 3.3. Gemini Node Correlation: WeakMap Định Danh vs. Đếm Số Node
* **Chrome Extension (`gemini-sniffer-bridge.js:46-75`):** Sử dụng hàm `captureDomBaseline` đếm số lượng node trợ lý (`roots.length` từ selector `model-response, pending-response`).
  - *Hạn chế:* Khi Google Gemini render động, chuyển giao giữa `<pending-response>` và `<model-response>`, hoặc tự xóa node cũ trong cuộc trò chuyện dài, số lượng node có thể bị nhảy, dẫn đến nhận diện lệch turn.
* **Electron Host (`provider-surface.js:288-335`):** Sử dụng một `WeakMap` trong trang (`window.__BACKENDOS_GEMINI_NODE_KEYS__`) để gán một định danh duy nhất (`backendos-gemini-turn-N`) cho từng instance DOM element.
  - *Đánh giá:* Đây là một **bước tiến kiến trúc vượt bậc** của Electron, giúp việc correlation giữa Turn hiện tại và DOM node của Gemini đạt độ chính xác tuyệt đối, không sợ bị ảnh hưởng bởi re-render.

### 3.4. ChatGPT: Codex Browser Host vs. Extension DOM Injector
* **Chrome Extension:** Dùng các selector query DOM (`contenteditable`, `div.ProseMirror`) và synthetic keypress để gõ văn bản và bấm submit.
* **Electron Host:** Tích hợp `codex-browser-host.js` cùng `codex-runtime.js`, kết hợp DOM compatibility shims (`CHATGPT_UPSTREAM_DOM_COMPAT`) và CDP network capture.
  - Tự động bắt và phê duyệt các hộp thoại yêu cầu cấp quyền chạy tool của ChatGPT (`window.__BACKENDOS_AUTO_APPROVE_TOOL_CALLS__`).
  - Lắng nghe trực tiếp luồng SSE/Stream transport từ network, không phụ thuộc hoàn toàn vào DOM render của OpenAI.

---

## 4. Các Sai Lệch Do Porting / Migration Cần Lưu Ý (Gaps & Inconsistencies)

Qua trace chi tiết mã nguồn giữa hai bên, dưới đây là các tính năng hiện có trên Extension nhưng đang bị thiếu hoặc lệch trên Electron:

### 4.1. [Mức độ: Trung bình - Cao] Thiếu Chuyển Đổi Chế Độ DeepSeek & Toggle DeepThink
* **Hiện trạng Extension (`providers/deepseek/deepseek-adapter.js:150-320`):**
  - Extension kiểm tra cấu hình `deepseekMode` ('instant' / 'default') và `deepseekEnableDeepThink` (boolean).
  - Có hàm `switchDeepSeekMode(mode, enableDeepThink)`:
    - Tìm và click `div[data-model-type="${mode}"]`.
    - Tìm thẻ span `DeepThink`, xác định button cha `[aria-pressed]`, và click để bật/tắt chế độ suy nghĩ sâu.
    - Dùng `MutationObserver` chờ React render xong nút rồi mới cho phép inject prompt (`modeReadyPromise`).
    - Lắng nghe message `SWITCH_DEEPSEEK_MODE` từ BackendOS/Dashboard để đổi mode động.
* **Hiện trạng Electron:**
  - Hoàn toàn **không có** `switchDeepSeekMode` hay logic toggle `DeepThink`.
  - File `external_electron/src/providers/deepseek-worker-strategy.js` và `provider-surface.js` chỉ tập trung vào việc submit và harvest.
* **Hệ quả thực tế:**
  - Trên Electron, DeepSeek sẽ chạy theo bất kỳ mode nào đang được lưu trong cookie/localStorage của phiên web đó. Nếu BackendOS hoặc người dùng chọn chế độ DeepThink (R1) hoặc tắt DeepThink (V3/Instant), Electron không thể can thiệp thay đổi trên giao diện.

### 4.2. [Mức độ: Cao] Thiếu Xử Lý Ảnh (Multimodal Image Extraction & Paste) Trên DeepSeek
* **Hiện trạng Extension (`deepseek_prompt_injector.js:180-220`):**
  - Trước khi gõ text, Extension quét chuỗi prompt bằng Regex:
    ```js
    promptText = promptText.replace(/\[3RD_PARTY_IMAGE:\s*(data:image\/[^;]+;base64,[^\]]+)\]/g, (match, url) => {
        imageUrls.push(url);
        return "";
    }).trim();
    ```
  - Chuyển đổi base64 data URL thành `Blob` -> `File`, đưa vào `DataTransfer` và bắn `new ClipboardEvent('paste', { clipboardData: dt })` vào textarea.
  - Chờ UI của DeepSeek upload xong ảnh (tăng `maxWaitTime` từ 6s lên 10s-15s) rồi mới submit.
* **Hiện trạng Electron:**
  - Trong `provider-surface.js:submitDeepSeek`, hàm chỉ nhận `promptText` và inject thuần văn bản.
  - Không có đoạn regex tách `[3RD_PARTY_IMAGE: ...]` và không có logic giả lập paste ClipboardEvent dạng binary image.
* **Hệ quả thực tế:**
  - Nếu Agent/BackendOS điều phối một tác vụ có đính kèm ảnh chụp màn hình hoặc hình ảnh qua cú pháp `[3RD_PARTY_IMAGE: ...]`, Electron sẽ paste nguyên chuỗi base64 khổng lồ vào khung chat dưới dạng text thô, làm hỏng prompt và không upload được ảnh lên DeepSeek.
  *(Lưu ý: Gemini trên Electron vẫn hỗ trợ ảnh vì dùng `gemini-dom-module.js` vốn đã tích hợp sẵn module xử lý ảnh).*

### 4.3. [Mức độ: Thấp - Trung bình] Thiếu Báo Cáo Khả Năng Vision (`UPDATE_CAPABILITIES`)
* **Hiện trạng Extension (`providers/deepseek/deepseek-adapter.js:420-435`):**
  - Chạy `setInterval` kiểm tra:
    ```js
    const fileInput = document.querySelector('input[type="file"]');
    const hasFileInput = fileInput && !fileInput.disabled;
    ```
  - Nếu trạng thái thay đổi, gửi thông điệp `UPDATE_CAPABILITIES` (`supportsVision: hasFileInput`) lên BackendOS để BackendOS biết model hiện tại có hỗ trợ nhận file/ảnh hay không.
* **Hiện trạng Electron:**
  - Electron không theo dõi `input[type="file"]` và không gửi `UPDATE_CAPABILITIES`.

### 4.4. [Mức độ: Thấp] Chưa Kích Hoạt Gemini Temporary Chat Bootstrap
* **Hiện trạng Extension (`providers/gemini/gemini-adapter.js:240-270`):**
  - Khi tab mới được khởi tạo (provision), Extension nhận lệnh `BOOTSTRAP_PROVIDER` (`initial_chat_draft`) và gọi `dom.activateTemporaryChat(8000)` để mở cuộc trò chuyện tạm thời (tránh lưu rác vào lịch sử chat cá nhân).
* **Hiện trạng Electron:**
  - Trong `main.js` và `renderer.js` có setting `gemini_initial_chat_draft_enabled`, nhưng trong `gemini-worker-strategy.js` và `provider-surface.js` chưa có đoạn mã gọi `activateTemporaryChat`.

---

## 5. Đánh Giá Khả Năng Streaming (Stream Sync Parity)

Về câu hỏi: *"Hình như electron lane (deepseek) hiện tại không hardcore bật stream sync true nên giờ trả về kết quả cho client không có streaming?"*

### 5.1. Bằng chứng mã nguồn:
1. **Tại Electron (`external_electron/src/backend-client.js:45-56`):**
   ```js
   register(worker) {
     return this.request("/v1/swarm/register", {
       method: "POST",
       body: JSON.stringify({
         tab_id: worker.workerTabId,
         role: worker.role,
         provider: worker.provider,
         registration_kind: "electron",
         registration_id: worker.registrationId,
         stream_external_enabled: true,  // <-- ĐÃ ĐƯỢC BẬT CỐ ĐỊNH (TRUE)
         include_system_prompt: true
       })
     });
   }
   ```
2. **Tại BackendOS Driver (`bridge_core/hosts/electron_driver.py:412`):**
   ```python
   async def resolve_target_tab(self, client: Any, *, require_stream_sync: bool = False, preferred_provider: Optional[str] = None) -> int:
       del require_stream_sync  # Electron registration owns its stream plane.
   ```
3. **Tại luồng gửi dữ liệu (`external_electron/src/provider-worker.js:700-750`):**
   - Electron gọi `this.appendDirect(active, "snapshot", text)` -> Gửi `POST /v1/swarm/streams/append`.
   - BackendOS nhận snapshot và tính delta để đẩy ra SSE stream cho client.

### 5.2. Kết luận về Streaming:
* **Electron ĐÃ BẬT stream sync true khi đăng ký.**
* Việc thỉnh thoảng cảm giác "không có streaming" xuất phát từ:
  - Hiện tượng **Dirty XML chunk-splitting** (vừa vá xong): Khi DeepSeek sinh ra thẻ XML bị cắt đôi giữa các chunk, buffer bị giữ lại chờ đóng thẻ hoặc bị look-ahead chặn, khiến client không thấy text tuôn ra mượt mà cho đến khi turn kết thúc.
  - Hiện tượng **pacing cooldown 8s** (vừa vá xong): Giữa các turn nối tiếp (continuation), client phải đợi trọn 8s trước khi prompt được inject vào DeepSeek, tạo cảm giác bị đứng hình trước khi stream bắt đầu.
  - **Tần suất snapshot append**: Electron gom snapshot qua `flushSnapshots` (chỉ gửi cumulative text mới nhất khi append trước đó đã hoàn tất). Nếu DeepSeek generate rất nhanh trong 1-2 giây, số lượng chunk SSE bắn ra có thể ít hơn so với khi mạng chậm.

---

## 6. Lộ Trình Khuyến Nghị Hoàn Thiện (Actionable Roadmap)

Dựa trên các bằng chứng thu thập được, đây là các hạng mục nên được ưu tiên xử lý tiếp theo trên Electron lane:

### Ưu tiên 1 (High): Bổ sung Image Extraction & Clipboard Paste cho DeepSeek
* **Mục tiêu:** Đồng bộ tính năng đa phương thức với Extension.
* **Giải pháp:** Trong `external_electron/src/provider-surface.js:submitDeepSeek`, bổ sung regex bóc tách `[3RD_PARTY_IMAGE: ...]` và dispatch `ClipboardEvent('paste')` tương tự như `deepseek_prompt_injector.js:180-220` trước khi inject text và bấm Send.

### Ưu tiên 2 (Medium): Bổ sung DeepSeek Mode & DeepThink Toggle
* **Mục tiêu:** Cho phép BackendOS/Dashboard kiểm soát chế độ suy nghĩ của DeepSeek trên Electron.
* **Giải pháp:** Bổ sung phương thức `switchDeepSeekMode(mode, enableDeepThink)` vào `provider-surface.js`, tìm selector `div[data-model-type]` và button `DeepThink` `[aria-pressed]` để click trước khi submit prompt.

### Ưu tiên 3 (Low): Wire Gemini Temporary Chat Bootstrap
* **Mục tiêu:** Kích hoạt tính năng Temporary Chat khi `gemini_initial_chat_draft_enabled: true`.
* **Giải pháp:** Trong `gemini-worker-strategy.js`, khi worker vừa khởi động hoặc nhận task đầu tiên, gọi `surface.activateTemporaryChat()` nếu setting được bật.

---

## 7. Kết Luận Chung

Việc porting từ Chrome Extension sang Electron đã hoàn thành được **khoảng 85-90% các tính năng cốt lõi**, trong đó nhiều thành phần trên Electron đã được nâng cấp vượt trội hơn Extension (WeakMap turn tracking cho Gemini, Codex CDP automation cho ChatGPT, regex đa ngữ phân loại lỗi). 

Hai rào cản lớn nhất gây trục trặc gần đây là **Pacing Cooldown tích lũy** và **Submit Hang trên DeepSeek** đều đã được điều tra tận gốc và vá dứt điểm. Các sai lệch còn lại (Image paste trên DeepSeek, DeepThink toggle) là những khoảng trống tính năng độc lập, hoàn toàn có thể bổ sung theo lộ trình trên mà không gây xáo trộn kiến trúc đã ổn định.
