
---

# Hướng Dẫn Cài Đặt & Sử Dụng GPT Agent

## 1) Các file được tạo sau khi xác thực license

Sau khi xác thực license thành công, chương trình sẽ tự động tạo:

1. **`.env`** – File cấu hình chứa API token và các biến môi trường
2. **`openapi*.yaml`** – OpenAPI spec dùng cho **ChatGPT Actions** *(URL sẽ tự cập nhật khi ngrok chạy)*
3. **`instruction*.txt`** – Instructions dùng cho GPT Controller/Hub
4. **`ngrok_config.txt`** – Mẫu cấu hình ngrok

---

## 2) Các file batch (giúp khởi động nhanh)

Nếu trong cùng thư mục với `gpt_agent.exe` có các file sau:

* **`start_ngrok.bat`** – Chạy ngrok và tự cập nhật URL vào `openapi*.yaml`
* **`start_all.bat`** – Chạy cả server và ngrok cùng lúc (mỗi cái ở một cửa sổ riêng)

---

## 3) Hướng dẫn sử dụng

### Bước 1 — Khởi động server

Chạy `gpt_agent.exe` *(nếu bạn đang đọc file này thì thường server đã chạy sẵn)*.

* Server mặc định chạy tại: **[http://127.0.0.1:3210](http://127.0.0.1:3210)**
* Có thể đổi port trong file **`.env`**

---

### Bước 2 — Chạy ngrok (khi cần expose ra Internet)

#### Cách 1: Dùng batch file (khuyến nghị)

* Double-click **`start_ngrok.bat`**
* Script sẽ tự:

  * Mở tunnel ngrok
  * Cập nhật URL mới vào:

    * `openapi_dispatch_endpoint_only.yaml`
    * `openapi_worker_only1.yaml`

#### Cách 2: Chạy server + ngrok cùng lúc

* Double-click **`start_all.bat`**
* Mở 2 cửa sổ riêng cho server và ngrok, đồng thời auto update YAML

#### Cách 3: Chạy thủ công

```bash
# Terminal 1
ngrok http 3210

# Terminal 2
python auto_update_ngrok.py
```

#### Cài ngrok (nếu chưa có)

1. Tải tại: [https://ngrok.com/download](https://ngrok.com/download)
2. Lấy authtoken tại: [https://dashboard.ngrok.com/get-started/your-authtoken](https://dashboard.ngrok.com/get-started/your-authtoken)
3. Làm theo hướng dẫn trên dashboard ngrok để cấu hình authtoken

---

### Bước 3 — Cấu hình ChatGPT Actions

1. Mở phần **Actions** trong trang cấu hình GPT
2. Upload **một trong hai** file:

   * `openapi_dispatch_endpoint_only.yaml` *(dành cho Hub/Dispatch)*
   * `openapi_worker_only1.yaml` *(dành cho Worker)*
3. Nhập token xác thực lấy từ file `.env` (biến `GPT_AGENT_TOKEN`)

⚠️ **TUYỆT ĐỐI không chia sẻ `GPT_AGENT_TOKEN` cho bất kỳ ai.**

---

## 4) Tự động cập nhật URL ngrok

OpenAPI YAML sẽ tự cập nhật URL khi bạn dùng một trong các cách sau:

* `start_ngrok.bat`
* `start_all.bat`
* `auto_update_ngrok.py` *(theo dõi và cập nhật URL tự động)*

---

## 5) API Token (rất quan trọng)

Token nằm trong file `.env`:

* Biến: `GPT_AGENT_TOKEN`

⚠️ Quy tắc an toàn:

* Không chia sẻ token
* Không commit `.env` lên git
* Nếu token bị lộ → đổi token ngay trong `.env`

Bạn có thể đổi token thành chuỗi bất kỳ, miễn là đủ khó đoán.

---

## 6) Tài liệu & kiểm tra nhanh

* **Health check:** [http://127.0.0.1:3210/health](http://127.0.0.1:3210/health)
* **ngrok dashboard:** [http://127.0.0.1:4040](http://127.0.0.1:4040) *(khi ngrok đang chạy)*

---

## 7) Xử lý sự cố thường gặp

### Server không khởi động

* Port **3210** có bị chiếm không?
* Xem log trong console
* Kiểm tra file `.env` có tồn tại và đúng định dạng

### ngrok không hoạt động

* Đã cài ngrok chưa?
* Đã cấu hình authtoken chưa?
* Mở ngrok dashboard: [http://127.0.0.1:4040](http://127.0.0.1:4040) để kiểm tra tunnel

### OpenAPI YAML không được cập nhật URL

* Chạy thủ công: `python auto_update_ngrok.py`
* Hoặc lấy URL trong ngrok dashboard và cập nhật thủ công trong file YAML

---

## 8) Hỗ trợ

Khi cần hỗ trợ, vui lòng chuẩn bị:

* Thông báo lỗi (log/console)
* Machine ID (nếu có)
* Vị trí file license

---

---

# Hướng Dẫn Tạo ChatGPT Action (GPT Agent Controller)

Sau khi server + ngrok chạy ổn, bạn tạo **Custom GPT** và cấu hình **Actions** để ChatGPT gọi API.

---

## Bước 4 — Tạo Custom GPT và điền thông tin

### 4.1 Tạo Custom GPT

1. Mở ChatGPT
2. Vào **Explore GPTs** (chatgpt.com/gpts)
3. Chọn **Create**
4. Chuyển sang tab **Configure**

### 4.2 Thông tin cơ bản (gợi ý)

* **Name:** `GPT Agent Controller`
* **Description:** `GPT dùng để điều khiển GPT Agent server qua API.`

### 4.3 Dán Instructions (System Prompt)

1. Mở file `instruction_for_swarm.txt` *(dành cho Hub điều phối worker)*
2. Copy toàn bộ nội dung
3. Paste vào ô **Instructions** trong tab Configure

---

## Bước 5 — Cấu hình Actions (quan trọng)

### 5.1 Mở phần Actions

Trong **Configure**, kéo xuống:
**Actions → Add actions**

### 5.2 Dán/import OpenAPI YAML

Chọn 1 trong 2 file:

* `openapi_dispatch_endpoint_only.yaml` → Hub/Dispatch
* `openapi_worker_only1.yaml` → Worker

### 5.3 Kiểm tra server URL trong YAML

Sau khi import, xem mục **Servers**:

* Nếu dùng ngrok: `https://xxxxx.ngrok-free.app`

⚠️ URL sai → GPT không gọi được API.

---

## Bước 6 — Authentication (API Token)

### 6.1 Lấy token trong `.env`

```env
GPT_AGENT_TOKEN=xxxxxx
```

### 6.2 Nhập vào Action

Chọn **API Key**, rồi nhập:

* **Key Name:** `Authorization`
* **Value:** `Bearer <TOKEN>`

Ví dụ:

```
Bearer abcdef123456
```

⚠️ Thiếu chữ `Bearer` → dễ bị **401 Unauthorized**.

---

## Bước 7 — Test Action trong ChatGPT

1. **Save**
2. Mở GPT vừa tạo và thử gọi action

**Lưu ý:** Khi tunnel đổi URL → chạy lại `start_ngrok.bat` để cập nhật YAML.

---

## Bước 8 — Checklist khi bị lỗi

### 8.3 Token đúng chưa?

Sai token thường gây:

* `401 Unauthorized`

### 8.4 YAML đúng endpoint chưa?

Mở YAML kiểm tra:

```yaml
servers:
  - url: https://xxxx.ngrok-free.app
```

Sai URL → sửa thủ công hoặc chạy script auto update.

---

## Lưu ý khi Publish GPT

* Publish GPT → người khác có thể dùng Actions
* Nhưng họ **không có token** trong `.env` → request sẽ fail
* Muốn chia sẻ thật → cần cơ chế token riêng / token theo user

⚠️ Không nên publish nếu đang dùng token cá nhân.

---

---

# Vận hành Hub/Worker bằng Extension Bus

## 4.1 Cài extension “extension bus”

1. Chrome → `chrome://extensions`
2. Bật **Developer mode**
3. **Load unpacked**
4. Chọn thư mục unpacked tên **`extension bus`**
5. (Tuỳ chọn) Pin extension để dễ mở Dashboard

## 4.2 Mở Dashboard

1. Click icon **extension bus**
2. Mở **Dashboard / Registry**

## 4.3 Thiết lập tab HUB (tab ChatGPT có Dispatch Action)

1. Mở **1 tab ChatGPT** và chọn đúng **GPT Hub**
   *(Custom GPT đã cấu hình Actions = `openapi_dispatch_endpoint_only.yaml`)*
2. Quay lại Dashboard → chọn đúng tab đó trong danh sách
3. Ở phần **Set**:

   * Chọn **Action/GPT = tab Hub**
   * Bấm **Set as Hub**

## 4.4 Thiết lập các tab WORKER (tab ChatGPT có Worker Action)

Lặp lại cho từng worker:

1. Mở tab ChatGPT mới và chọn đúng **GPT Worker**
   *(Custom GPT đã cấu hình Actions = `openapi_worker_only1.yaml` hoặc worker tương ứng)*
2. Quay lại Dashboard → chọn đúng tab worker
3. Bấm **Connect**
4. Điền metadata (tuỳ chọn nhưng nên có):

   * `label` *(optional)*
   * `role` *(bắt buộc)*
   * `skills/capabilities` *(tuỳ chọn)*
5. Bấm **Connect**

## 4.5 Giao việc qua HUB (Inject Draft + Focus)

1. Trên Dashboard → bấm **Inject Draft + Focus**
2. Chuyển sang tab Hub → nhập lệnh
3. Hub sẽ điều phối xuống worker theo `skills/metadata`

---
