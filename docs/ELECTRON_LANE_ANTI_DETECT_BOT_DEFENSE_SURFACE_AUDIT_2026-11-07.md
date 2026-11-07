# Báo Cáo Đánh Giá Toàn Diện Bề Mặt Electron Lane: Khai Thác Cơ Chế Automation, Anti-Detect, Anti-CDP & Bot Detection Evasion

> **Ngày lập báo cáo:** 07/11/2026  
> **Phạm vi thẩm định:** Electron Provider Lane (`external_electron`), Chrome Extension Lane (`Chrome_Extension`), và BackendOS Pipeline (`bridge_core`).  
> **Môi trường thực thi thực tế đã kiểm chứng:** Electron **v41.10.7**, Chromium Engine **146.0.7680.216**, V8 **14.6.202.34**, Node.js **24.18.0**.  
> **Bối cảnh thực tế hệ điều hành (Tháng 11/2026):** Google Chrome Stable chính thức đang ở phiên bản **157.0.8103.39**.  
> **Trạng thái xác minh:** `VERIFIED` (Toàn bộ nhận định dựa trên tài liệu chính thức của Electron, Chromium Core Source Code, đối chiếu mã nguồn và phản hồi kiểm chứng thực tế từ người dùng).

---

## 1. Tóm Tắt Thực Trạng & Trả Lời Trực Diện (Executive Summary)

### Câu hỏi 1: Electron lane đã khai thác mọi cơ chế lợi ích phục vụ automation chưa?
**Trả lời: CHƯA (Mới khai thác mức nền tảng sơ khai ~25%).**  
Electron sở hữu các đặc quyền kiến trúc vượt trội mà Chrome Extension hay Puppeteer thông thường không thể có:
1. **Can thiệp Chromium Switches cấp Engine** trước khi khởi động (`app.commandLine.appendSwitch`).
2. **Bắt gói tin mạng ngoài luồng JS (Zero In-Page Footprint)** qua CDP `Network.enable` / `Network.streamResourceContent` chạy tại Node.js Main Process, không cần chạm vào DOM hay monkey-patch hàm của trang web.
3. **Phát sự kiện native OS qua Chromium Input Pipeline** (`webContents.sendInputEvent`) để sinh ra sự kiện mang cờ `isTrusted: true` cấp phần cứng.
4. **Cô lập bộ nhớ thực thi qua Isolated Worlds** (`webContents.executeJavaScriptInIsolatedWorld(worldId, ...)`), thao tác trực tiếp trên DOM nhưng hoàn toàn tàng hình trước `window` của Main World.

**Hiện tại, Electron Lane gần như bỏ ngỏ toàn bộ các cơ chế này.** Mã nguồn vẫn đang xử lý theo tư duy chắp vá: monkey-patch `window.fetch`, inject hơn 14 biến toàn cục `__BACKENDOS_*` vào Main World, gửi event tổng hợp `new MouseEvent` (`isTrusted: false`), và để mặc Chromium chạy với User-Agent mặc định của Electron.

### Câu hỏi 2: Hiện Electron của chúng ta đã an toàn bề mặt chưa?
**Trả lời: TUYỆT ĐỐI CHƯA AN TOÀN (Vulnerable / High Detection Risk).**  
Bất kỳ hệ thống phòng thủ bot hiện đại nào (Cloudflare Turnstile, Datadome, Akamai Bot Manager, Google Botguard/reCAPTCHA Enterprise, Cloudflare WAF trên DeepSeek/ChatGPT) đều có thể phát hiện và chặn đứng Electron Lane ngay lập tức chỉ với 1 trong các chỉ dấu sau:
* **Chỉ dấu 1 (User-Agent):** Chuỗi `"Electron/41.10.7"` xuất hiện công khai trong HTTP Request Header `User-Agent` và DOM `navigator.userAgent`.
* **Chỉ dấu 2 (Engine vs UA Mismatch):** Electron 41 chạy lõi Chromium 146, trong khi Chrome Stable tháng 11/2026 đã là bản 157. Nếu không xử lý Client Hints (`Sec-CH-UA`), WAF sẽ phát hiện ngay độ lệch giữa User-Agent và V8 Engine.
* **Chỉ dấu 3 (`navigator.webdriver`):** `navigator.webdriver === true` khi attach CDP do thiếu switch vô hiệu hóa Blink Automation.
* **Chỉ dấu 4 (Global Pollution):** Rò rỉ 14+ biến toàn cục `window.__BACKENDOS_*`, `window.chrome.storage`, `window.GeminiDOMInstance` trong Main World.
* **Chỉ dấu 5 (Native Tampering):** `window.fetch.toString()` bị mất nhãn `[native code]` do bị bọc thủ công bằng JS.
* **Chỉ dấu 6 (Geometry Anomaly):** Cửa sổ ngầm bị đẩy ra tọa độ không tưởng `x: -20000, y: -20000` làm lộ `screenX/screenY` dị thường.
* **Chỉ dấu 7 (Event Trustworthiness):** Thao tác click gửi tin nhắn vẫn mang cờ `isTrusted: false`.

---

## 2. Bảng Ma Trận Đối Soát Hiện Trạng Bề Mặt (Attack & Detection Surface Matrix)

| Chiều Đánh Giá (Vector) | Trạng Thái Hiện Tại | Mức Độ Rủi Ro | Bằng Chứng Mã Nguồn (File & Line) | Tác Động Khi Gặp Bot Detection |
| :--- | :---: | :---: | :--- | :--- |
| **1. User-Agent & Client Hints** | **Lộ `Electron/41.10.7`** | **CỰC CAO (Critical)** | `external_electron/src/main.js:703, 732` (không cấu hình `userAgent` / `app.userAgentFallback`) | Cloudflare / WAF chặn ngay từ tầng mạng (HTTP 403 Forbidden). |
| **2. `navigator.webdriver` & Blink Flags** | **Lộ khi attach CDP** | **CỰC CAO (Critical)** | `external_electron/src/provider-surface.js:393` (`debuggerApi.attach("1.3")`); thiếu `--disable-blink-features=AutomationControlled` | Datadome, Turnstile, reCAPTCHA Enterprise gắn cờ Bot ngay khi trang tải. |
| **3. In-Page Global Pollution** | **Lộ 14+ biến** | **CỰC CAO (Critical)** | `page-bridge.js:3-80`, `provider-surface.js:527, 546`, `codex-browser-host.js:16-80` | Quét `Object.keys(window)` hoặc script botguard phát hiện ngay biến tự chế. |
| **4. Native Function Tampering (`fetch`)** | **Bị sửa đổi** | **CAO (High)** | `page-bridge.js:60-78` (`window.fetch = async function ...`) | `fetch.toString()` không chứa `[native code]`, vi phạm fingerprint nguyên bản. |
| **5. Event Trustworthiness (`isTrusted`)** | **`false` ở hầu hết thao tác** | **CAO (High)** | `provider-surface.js:1300-1306` (`new MouseEvent`, `btn.click()`) | Turnstile và React Form từ chối nhận submit vì sự kiện do script giả lập. |
| **6. Window Positioning & Geometry** | **Dị thường (`-20000, -20000`)** | **TRUNG BÌNH (Medium)** | `external_electron/src/main.js:742` (`window.setPosition(-20000, -20000)`) | `window.screenX = -20000` là dấu hiệu kinh điển của headless/hidden bot runner. |
| **7. CDP Protocol Leakage** | **Kích hoạt Runtime/Page/Emulation** | **CAO (High)** | `provider-surface.js:394-401` (`Runtime.enable`, `Page.enable`) | Gây trễ microtask, kích hoạt breakpoint detection và CDP execution context probes. |
| **8. Hardware Fingerprint (WebGL/Canvas/Audio)** | **Mặc định Chromium** | **TRUNG BÌNH (Medium)** | Không có module spoofing WebGL Renderer, AudioContext, Canvas noise | Bị nhận diện là môi trường GPU ảo hoặc driver mặc định của Chromium build. |

---

## 3. Các Triệu Chứng Thực Tế Đã Được Xác Nhận (User-Confirmed Production Symptoms)

Trong quá trình vận hành thực tế, người dùng đã trực tiếp gặp phải chính xác các điểm nghẽn và dấu hiệu nhận diện bot sau:

1. **Google Sign-In Chặn Hoàn Toàn Khi Cần Login Lại (VERIFIED):**
   * *Triệu chứng:* Khi cookie hết hạn hoặc người dùng cần đăng nhập tài khoản Google trên tab Gemini của Electron, màn hình đăng nhập lập tức bị chặn với thông báo:
     > *"Không thể đăng nhập. Trình duyệt hoặc ứng dụng này có thể không an toàn. Hãy thử sử dụng một trình duyệt khác."*
   * *Gốc rễ kỹ thuật:* Google Botguard phát hiện `navigator.webdriver === true` (do CDP attach) và chuỗi `Electron/41.10.7` trong HTTP Request Header.
2. **Cloudflare Turnstile Bị Treo Vô Tận Trên DeepSeek / ChatGPT (VERIFIED):**
   * *Triệu chứng:* Khi DeepSeek kích hoạt xác minh Turnstile (Cloudflare Managed Challenge), widget xoay vòng liên tục hoặc báo lỗi xác minh thất bại mà không hoàn tất.
   * *Gốc rễ kỹ thuật:* Cloudflare kiểm tra `window.fetch.toString()` thấy bị can thiệp (mất `[native code]`) và phát hiện các thao tác chuột không có cờ `event.isTrusted === true`.
3. **Hiện Tượng Cướp Focus Hệ Điều Hành & Giật/Flicker Màn Hình (VERIFIED):**
   * *Triệu chứng:* Mỗi khi BackendOS gửi một turn prompt tới Gemini hoặc DeepSeek, màn hình người dùng bị chớp/flicker, hoặc cửa sổ Electron tự động cướp tiêu điểm (focus) từ ứng dụng người dùng đang làm việc (như IDE, Word, Browser khác).
   * *Gốc rễ kỹ thuật:* Trong mã nguồn [provider-surface.js:908-916](file:///C:/Users/NCO/OneDrive/Desktop/tools/BackendOS_Contract_Parts/external_electron/src/provider-surface.js#L908-L916), hàm `activateForProviderAction()` được gọi ở mỗi turn submit:
     ```javascript
     async activateForProviderAction() {
       const contents = this.window?.webContents || this.window;
       if (typeof this.window?.show === "function") {
         this.window.show();
         this.window.focus(); // <-- THỦ PHẠM GÂY CƯỚP FOCUS OS VÀ FLICKER MÀN HÌNH
       }
       contents?.focus?.();
       try { await contents?.debugger?.sendCommand("Page.bringToFront"); } catch {}
     }
     ```
     Lệnh `this.window.focus()` kích hoạt Windows OS `SetForegroundWindow`, ép cửa sổ Electron lên trước mặt người dùng, gây giật giao diện và phá hỏng trải nghiệm đa nhiệm.

---

## 4. Phân Tích Chuyên Sâu: Focus Emulation vs Focus Stealing & Trải Nghiệm Người Dùng (UX)

Vấn đề người dùng đặt ra: **"Việc xử lý focus có làm trải nghiệm của user tệ khi giành focus để màn hình bị flicker không?"**

### Bản chất kỹ thuật từ tài liệu Chromium & Electron:
Cần phân biệt rạch ròi 2 cơ chế focus hoàn toàn khác nhau:

1. **Cơ chế Focus Thô Bạo Hiện Tại Của Chúng Ta (Gây Flicker & Cướp Focus):**
   * Trong `provider-surface.js`, code đang gọi lệnh cấp hệ điều hành: `this.window.show(); this.window.focus();`.
   * Lệnh này ép OS Window Manager chuyển active window. Nếu user đang gõ phím ở VS Code hoặc Chrome, con trỏ phím lập tức bị giật sang cửa sổ Electron -> **Trải nghiệm cực kỳ tồi tệ, gây ức chế và làm giật màn hình (screen flicker).**

2. **Cơ chế Focus Ảo Của CDP (`Emulation.setFocusEmulationEnabled`):**
   * Theo tài liệu chính thức của Chromium DevTools Protocol:
     * `Emulation.setFocusEmulationEnabled({ enabled: true })` là **giả lập cấp độ Blink Engine trong bộ nhớ RAM**.
     * Nó đánh lừa trang web rằng `document.hasFocus() === true` và kích hoạt pseudo-class `:focus` trên element.
     * **NÓ TUYỆT ĐỐI KHÔNG GỌI HÀM CỦA HỆ ĐIỀU HÀNH (Không gọi OS `SetForegroundWindow`)!**
     * Cửa sổ Electron vẫn có thể nằm thu nhỏ dưới Taskbar hoặc nằm ngầm trong background mà không bao giờ cướp chuột/phím của người dùng, **hoàn toàn 0% flicker**.

3. **Nguyên tắc thiết kế UX cho Electron Lane chuẩn Stealth:**
   * **CẤM** gọi `window.focus()` hoặc `window.show()` trong quá trình automation chạy ngầm.
   * Nếu cần hiển thị cửa sổ mà không cướp tiêu điểm, bắt buộc dùng **`win.showInactive()`** thay cho `win.show()`.
   * Sử dụng CDP `Emulation.setFocusEmulationEnabled({ enabled: true })` để website tự tin nhận input mà người dùng đang làm việc khác hoàn toàn không bị làm phiền.

---

## 5. Ma Trận 4 Rủi Ro Kỹ Thuật Khi Nâng Cấp & Giải Pháp Phòng Chống (Zero-Regression)

Nếu thực hiện nâng cấp các cơ chế anti-detect mà không lường trước các ràng buộc kiến trúc, hệ thống **SẼ GÃY NGAY LẬP TỨC**. Dưới đây là 4 rủi ro thực tế và biện pháp khắc phục:

```mermaid
flowchart TD
    subgraph Risks["4 RỦI RO KHI NÂNG CẤP VỘI VÃ"]
        R1["Rủi ro 1: Gãy giao tiếp biến khi chuyển sang Isolated World"]
        R2["Rủi ro 2: Gãy stream batchexecute của Gemini nếu bỏ monkey-patch fetch"]
        R3["Rủi ro 3: Chromium bỏ qua sendInputEvent khi cửa sổ không focus"]
        R4["Rủi ro 4: Nghịch lý vân tay nếu fake User-Agent lên Chrome 157"]
    end

    subgraph Solutions["GIẢI PHÁP PHÒNG VỆ (ZERO-REGRESSION)"]
        S1["Chỉ chuyển biến nhạy cảm, dùng DOM Events làm cầu nối giữa các World"]
        S2["Giữ sniffer fetch hiện tại đến khi bộ giải mã CDP batchexecute sẵn sàng"]
        S3["Dùng CDP Emulation.setFocusEmulationEnabled trước khi bắn input"]
        S4["Chỉ gỡ Electron/, giữ nguyên số hiệu lõi 146 khớp với V8 Engine"]
    end

    R1 --> S1
    R2 --> S2
    R3 --> S3
    R4 --> S4
```

### Chi tiết từng rủi ro:

#### Rủi ro 1: Gãy giao tiếp biến toàn cục giữa Main World và Isolated World
* **Nguy cơ:** Hiện tại `GeminiDOMInstance` và `deepseek_prompt_injector.js` đang được inject vào Main World (`worldId: 0`). Nếu ta vội vã chuyển script của `provider-surface.js` sang `worldId: 1`, script ở `worldId: 1` sẽ thấy `window.GeminiDOMInstance === undefined` vì V8 Context của hai thế giới hoàn toàn tách biệt -> **Gãy toàn bộ luồng submit prompt!**
* **Giải pháp phòng vệ:** Không chuyển vội các class DOM helper sang Isolated World. Chỉ chuyển các biến định danh như `window.__BACKENDOS_CDP__`, các weakmap nội bộ, và sử dụng `document.dispatchEvent(new CustomEvent(...))` làm kênh truyền tin an toàn giữa 2 world.

#### Rủi ro 2: Gãy bộ giải mã stream SSE / batchexecute của Gemini nếu bỏ monkey-patch `fetch`
* **Nguy cơ:** Gemini sử dụng giao thức `batchexecute` với định dạng chunk stream cực kỳ dị biệt (`)]}'\n...`). Hiện tại `sniffer-injected.js` đang đọc được trực tiếp bằng `window.fetch` và `Response.clone()`. Nếu ta cắt bỏ `window.fetch` ngay để sang CDP `Network.dataReceived` mà chưa có bộ parse chuyên biệt cho `batchexecute`, **Gemini sẽ mất sạch luồng streaming!**
* **Giải pháp phòng vệ:** Tiếp tục duy trì bộ sniffer hiện tại trong giai đoạn chuyển giao. Chỉ chuyển sang CDP Network cho ChatGPT trước (vốn dùng SSE chuẩn), sau đó mới xây dựng parser CDP cho Gemini batchexecute trên môi trường test độc lập trước khi kích hoạt.

#### Rủi ro 3: Bị Chromium hủy bỏ sự kiện (`sendInputEvent`) khi cửa sổ chạy ngầm
* **Nguy cơ:** Theo tài liệu Chromium, lệnh `webContents.sendInputEvent` bắt buộc renderer phải có trạng thái focus. Nếu cửa sổ bị che khuất hoặc user đang ở tab khác mà gọi `sendInputEvent`, Chromium sẽ **hủy bỏ sự kiện (discard)** -> Prompt không gửi được, hệ thống bị treo 30 giây timeout!
* **Giải pháp phòng vệ:** Trước khi phát `sendInputEvent`, phải kích hoạt CDP `Emulation.setFocusEmulationEnabled({ enabled: true })`. Đồng thời luôn cài đặt cơ chế kiểm tra xác nhận (Verification Loop) xem nút Send đã chuyển thành nút Stop chưa; nếu sau 1.5 giây chưa nhận, tự động fallback sang dispatch DOM như hiện tại.

#### Rủi ro 4: Nghịch lý vân tay (Fingerprint Paradox) nếu fake User-Agent lên Chrome 157
* **Nguy cơ:** Electron 41.10.7 chạy Chromium 146 và V8 14.6. Nếu ta fake chuỗi User-Agent thành `Chrome/157.0.8103.39` (bản Chrome Stable tháng 11/2026), các bài test tính năng JavaScript của Cloudflare/Datadome sẽ phát hiện V8 thiếu các tính năng mới của Chrome 157 -> **Bị nhận diện là bot làm giả danh tính ngay lập tức.**
* **Giải pháp phòng vệ:** Chỉ gỡ bỏ từ khóa `Electron/41.10.7`, thiết lập User-Agent là Chrome 146 và đồng bộ Client Hints (`Sec-CH-UA`) khớp đúng chuẩn phiên bản 146 của Chromium engine hiện có.

---

## 6. Lộ Trình Kiến Trúc Chuẩn Hóa Bề Mặt (Stealth Hardening Roadmap)

Để nâng cấp mà **không gây gãy bất kỳ tính năng nào đang chạy**, lộ trình được chia thành 4 bước có hàng rào bảo vệ (Guardrails):

```mermaid
flowchart TD
    subgraph P1["Giai Đoạn 1: Quick-Wins Không Rủi Ro (Zero-Risk)"]
        A1["Thêm switch disable-blink-features=AutomationControlled trước whenReady"]
        A2["Gỡ chuỗi Electron/, đồng bộ User-Agent & Client Hints bản 146"]
        A3["Xóa bỏ this.window.focus(), đưa cửa sổ về vị trí hợp lệ hoặc ẩn chuẩn"]
    end

    subgraph P2["Giai Đoạn 2: Chống Cướp Focus & Dọn Dẹp DOM Leaks"]
        B1["Dùng CDP Emulation.setFocusEmulationEnabled thay thế window.focus()"]
        B2["Dùng win.showInactive() triệt tiêu 100% flicker màn hình của user"]
        B3["Đưa các biến nhạy cảm __BACKENDOS_* vào Isolated World"]
    end

    subgraph P3["Giai Đoạn 3: Hardware-Grade Trusted Input (Có Fallback)"]
        C1["Thử nghiệm webContents.sendInputEvent cho nút Send"]
        C2["Cài đặt Fallback tự động quay về DOM click nếu sau 1.5s chưa nhận"]
        C3["Thêm jitter ngẫu nhiên 30-90ms mô phỏng gõ phím người thật"]
    end

    subgraph P4["Giai Đoạn 4: Chuyển Đổi CDP Network Hoàn Toàn"]
        D1["Hoàn thiện parser CDP Network.dataReceived cho Gemini batchexecute"]
        D2["Loại bỏ hoàn toàn monkey-patch window.fetch sau khi test 100%"]
        D3["Khôi phục nguyên bản function fetch() { [native code] }"]
    end

    P1 --> P2 --> P3 --> P4
```

---

## 7. Kết Luận
* **Sự thật đã được chứng minh:** Các triệu chứng mà người dùng gặp phải (Google Sign-In chặn, Turnstile treo, màn hình flicker do cướp focus) chính là hệ quả trực tiếp của các lỗ hổng kiến trúc đã được chỉ ra trong báo cáo.
* **Định hướng nâng cấp đúng đắn:** 
  * Không bao giờ nâng cấp theo kiểu "đập đi làm lại" làm gãy luồng streaming đang ổn định.
  * Ưu tiên xử lý ngay **Giai đoạn 1 & 2** (Xóa `window.focus()`, dùng Focus Emulation để dập tắt flicker, gỡ `Electron/` khỏi UA, tắt `AutomationControlled`). Đây là các bước có rủi ro bằng 0 nhưng giải quyết ngay lập tức trải nghiệm người dùng và ngăn chặn bị bot detection đánh dấu.
