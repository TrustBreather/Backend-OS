# Connector Plane GPT Action Workflow
## GPT Action Gọi Connector Plane - Cần Request Body Hay Không?

**Date:** 2026-01-10  
**Question:** Connector plane chỉ cần GPT Action gọi qua có request body hay không cần? Hay chỉ cần gọi để "tools" trong connector plane đã có sẵn không cần GPT dò lần lượt lâu?

---

## 🎯 TÓM TẮT NHANH

### ✅ **GPT Action CÓ 2 LỰA CHỌN:**

1. **Pattern 1: Discovery Workflow (Guided)**
   - GPT Action gọi: `scan` → `capabilities` → `exec`
   - **Cần request body:** CÓ (cho mỗi endpoint)
   - **Ưu điểm:** Structured, có `suggested_next` hướng dẫn, GPT Action không cần biết trước device/verb

2. **Pattern 2: Direct Execution (Fast)**
   - GPT Action gọi trực tiếp: `exec` (nếu đã biết device_id và verb_id)
   - **Cần request body:** CÓ (với device_id, verb_id, params)
   - **Ưu điểm:** Nhanh hơn, ít API calls hơn

**Kết luận:** GPT Action **CẦN request body** cho mọi endpoint, nhưng **KHÔNG BẮT BUỘC** phải discover trước nếu đã biết device/verb.

---

## 📊 PHÂN TÍCH CHI TIẾT

### Pattern 1: Discovery Workflow (Recommended khi chưa biết device)

#### **Workflow:**

```
1. POST /v1/devices/scan
   Request Body: {
     "job_id": "j_xxx",
     "filters": {"device_class": ["printer"]},
     "max_devices": 10
   }
   → Response: {
       status: "OK",
       devices: [
         {device_id: "dev.printer:001", device_class: "printer", ...}
       ],
       suggested_next: "call_capabilities"  // ← GPT Action biết next step
     }

2. GET /v1/devices/dev.printer:001/capabilities?job_id=j_xxx
   Request Body: KHÔNG (GET request, chỉ có query params)
   → Response: {
       status: "OK",
       capabilities: [
         {
           verb_id: "printer.get_status",
           title: "Get Printer Status",
           risk: "low",
           params_schema: {...}
         },
         {
           verb_id: "printer.set_config",
           title: "Set Printer Config",
           risk: "medium",
           approval_required: false
         }
       ],
       suggested_next: "call_exec"  // ← GPT Action biết next step
     }

3. POST /v1/devices/dev.printer:001/exec
   Request Body: {
     "job_id": "j_xxx",
     "verb_id": "printer.get_status",
     "params": {}
   }
   → Response: {
       status: "OK",
       result: {status: "online", ink_level: 80},
       suggested_next: "continue"  // ← GPT Action biết đã xong
     }
```

#### **Đặc điểm:**

- ✅ **Cần request body:** CÓ (cho scan và exec)
- ✅ **Structured workflow:** GPT Action follow `suggested_next` guidance
- ✅ **Discovery:** GPT Action không cần biết trước device/verb
- ⚠️ **Nhiều API calls:** 3 calls (scan → capabilities → exec)
- ✅ **Safe:** GPT Action verify device và capabilities trước khi exec

---

### Pattern 2: Direct Execution (Fast - Khi đã biết device/verb)

#### **Workflow:**

```
1. POST /v1/devices/dev.printer:001/exec
   Request Body: {
     "job_id": "j_xxx",
     "verb_id": "printer.get_status",
     "params": {}
   }
   → Response: {
       status: "OK",
       result: {status: "online", ink_level: 80},
       suggested_next: "continue"
     }
```

#### **Đặc điểm:**

- ✅ **Cần request body:** CÓ (với device_id, verb_id, params)
- ✅ **Nhanh:** Chỉ 1 API call
- ✅ **Direct:** GPT Action đã biết device_id và verb_id
- ⚠️ **Risk:** Nếu device_id hoặc verb_id sai → lỗi
- ✅ **Efficient:** Không cần discover nếu đã biết

---

## 🤔 GPT ACTION KHI NÀO CHỌN PATTERN NÀO?

### Pattern 1 (Discovery) - Khi nào?

**GPT Action chọn Discovery Pattern khi:**

1. **User request mơ hồ:**
   ```
   User: "Kiểm tra status của printer"
   → GPT Action: Chưa biết device_id → Cần scan
   ```

2. **User không chỉ rõ device:**
   ```
   User: "Kiểm tra tất cả printers"
   → GPT Action: Cần scan để tìm tất cả devices
   ```

3. **GPT Action chưa biết capabilities:**
   ```
   User: "Làm gì đó với printer"
   → GPT Action: Chưa biết verb_id → Cần get capabilities
   ```

4. **First-time interaction:**
   - GPT Action chưa có context về devices
   - Cần discover để build context

---

### Pattern 2 (Direct) - Khi nào?

**GPT Action chọn Direct Pattern khi:**

1. **User chỉ rõ device:**
   ```
   User: "Kiểm tra status của printer 'dev.printer:001'"
   → GPT Action: Đã biết device_id → Gọi trực tiếp exec
   ```

2. **GPT Action đã có context:**
   ```
   GPT Action đã scan trước đó → Đã biết device_id và verb_id
   → Gọi trực tiếp exec cho lần sau
   ```

3. **User repeat request:**
   ```
   User: "Kiểm tra lại status" (sau khi đã check lần trước)
   → GPT Action: Dùng lại device_id và verb_id đã biết
   ```

4. **Performance-critical:**
   - GPT Action muốn tối ưu số API calls
   - Đã verify device/verb trước đó

---

## 🚀 OPTIMIZED WORKFLOW (Best Practice)

### **Hybrid Pattern: Discover Once, Use Many Times**

#### **First Request (Discovery):**

```
User: "Kiểm tra status printer"

1. POST /v1/devices/scan
   → GPT Action lưu: {device_id: "dev.printer:001", connector_id: "printer.ipp"}

2. GET /v1/devices/dev.printer:001/capabilities
   → GPT Action lưu: {
       verb_ids: ["printer.get_status", "printer.set_config"],
       risks: {...}
     }

3. POST /v1/devices/dev.printer:001/exec
   → Response: {status: "online", ...}
```

#### **Subsequent Requests (Direct):**

```
User: "Kiểm tra lại status"

1. POST /v1/devices/dev.printer:001/exec  // ← Direct, không cần scan lại
   Request Body: {
     "job_id": "j_yyy",
     "verb_id": "printer.get_status",  // ← Đã biết từ lần trước
     "params": {}
   }
```

**✅ GPT Action tối ưu bằng cách cache device_id và verb_id!**

---

## 📋 REQUEST BODY REQUIREMENTS

### **POST /v1/devices/scan**

**Request Body: REQUIRED**
```json
{
  "job_id": "j_xxx",
  "filters": {
    "device_class": ["printer"],
    "transport": ["network"],
    "connector_id": ["printer.ipp"]
  },
  "timeout_sec": 20,
  "max_devices": 10
}
```

**Response:**
```json
{
  "status": "OK",
  "devices": [...],
  "count": 1,
  "suggested_next": "call_capabilities"
}
```

---

### **GET /v1/devices/{device_id}/capabilities**

**Request Body: KHÔNG** (GET request)
- Chỉ có query param: `?job_id=j_xxx`

**Response:**
```json
{
  "status": "OK",
  "device_id": "dev.printer:001",
  "capabilities": [
    {
      "verb_id": "printer.get_status",
      "title": "Get Printer Status",
      "risk": "low",
      "params_schema": {...},
      "result_schema": {...}
    }
  ],
  "count": 1,
  "suggested_next": "call_exec"
}
```

---

### **POST /v1/devices/{device_id}/exec**

**Request Body: REQUIRED**
```json
{
  "job_id": "j_xxx",
  "verb_id": "printer.get_status",
  "params": {
    // Verb-specific parameters
  },
  "approval_token": "appr_xxx"  // Optional, nếu verb requires approval
}
```

**Response:**
```json
{
  "status": "OK",
  "device_id": "dev.printer:001",
  "verb_id": "printer.get_status",
  "result": {
    "status": "online",
    "ink_level": 80
  },
  "suggested_next": "continue",
  "evidence": [...],
  "artifacts": [...]
}
```

---

## ✅ KẾT LUẬN

### 1. GPT Action CẦN Request Body

**✅ Đúng!** GPT Action **CẦN request body** cho:
- `POST /v1/devices/scan` - Cần job_id, filters
- `POST /v1/devices/{id}/exec` - Cần job_id, verb_id, params

**KHÔNG cần request body cho:**
- `GET /v1/devices/{id}/capabilities` - Chỉ có query params

---

### 2. GPT Action KHÔNG BẮT BUỘC Phải Discover Trước

**✅ GPT Action có thể:**

**Option A: Discovery Pattern (Guided)**
- Gọi `scan` → `capabilities` → `exec`
- Ưu điểm: Safe, structured, có `suggested_next` guidance
- Nhược điểm: Nhiều API calls (3 calls)

**Option B: Direct Pattern (Fast)**
- Gọi trực tiếp `exec` nếu đã biết device_id và verb_id
- Ưu điểm: Nhanh, ít API calls (1 call)
- Nhược điểm: Cần biết trước device_id và verb_id

**Option C: Hybrid Pattern (Optimized)**
- Discover lần đầu → Cache device_id và verb_id
- Dùng direct cho các lần sau
- Ưu điểm: Tối ưu cả performance và safety

---

### 3. "Tools" Trong Connector Plane

**Connector Plane "tools" = Device Capabilities (Verbs)**

**GPT Action có thể:**

1. **Discover tools trước (Recommended khi chưa biết):**
   ```
   GET /v1/devices/{id}/capabilities
   → GPT Action biết được tất cả verbs có sẵn
   → Chọn verb phù hợp với user intent
   ```

2. **Dùng trực tiếp (Khi đã biết verb_id):**
   ```
   POST /v1/devices/{id}/exec
   {verb_id: "printer.get_status"}
   → GPT Action skip discovery, gọi trực tiếp
   ```

**✅ GPT Action KHÔNG CẦN "dò lần lượt" nếu đã biết verb_id!**

---

### 4. Best Practice cho GPT Action

**Recommendation:**

1. **First request:** Dùng Discovery Pattern (scan → capabilities → exec)
   - Build context về devices và capabilities
   - Verify device/verb trước khi exec

2. **Subsequent requests:** Dùng Direct Pattern (exec)
   - Tái sử dụng device_id và verb_id đã biết
   - Tối ưu performance

3. **Caching strategy:**
   - Cache device_id và capabilities trong session
   - Refresh cache nếu device list thay đổi

4. **Error handling:**
   - Nếu direct exec fail (device not found) → Fallback to discovery
   - Nếu verb_id không tồn tại → Get capabilities để verify

---

## 📊 COMPARISON TABLE

| Aspect | Discovery Pattern | Direct Pattern | Hybrid Pattern |
|--------|-------------------|----------------|----------------|
| **API Calls** | 3 (scan + capabilities + exec) | 1 (exec) | 1 (exec) after first discovery |
| **Request Body** | Required (scan, exec) | Required (exec) | Required (exec) |
| **Safety** | ✅ High (verify before exec) | ⚠️ Medium (assume device/verb exists) | ✅ High (verify first time) |
| **Speed** | ⚠️ Slower (3 calls) | ✅ Fast (1 call) | ✅ Fast (1 call) |
| **Use Case** | First-time, unknown device | Known device/verb | Optimized for repeat |
| **GPT Action Guidance** | ✅ Has `suggested_next` | ✅ Has `suggested_next` | ✅ Has `suggested_next` |

---

**File này giải thích cách GPT Action gọi Connector Plane và khi nào cần request body.**
