# GPT Action Scenarios - Kịch Bản Thực Tế
## GPT Action Gọi Endpoint Để Phục Vụ User Chat Tự Nhiên

**Date:** 2026-01-10  
**Questions:**
1. GPT Action gọi qua tùy ý dùng endpoint nào để phục yêu cầu user chat tự nhiên đúng không?
2. Kịch bản thực tế thế nào?
3. Phân biệt kernel plane vs connector plane?

---

## 🎯 TÓM TẮT NHANH

### ✅ GPT Action Có Thể Gọi Endpoint Tùy ý

**GPT Action:**
- ✅ Có quyền truy cập **TẤT CẢ** endpoints trong OpenAPI spec
- ✅ Tự quyết định endpoint nào để gọi dựa trên user intent
- ✅ Có thể gọi **bất kỳ endpoint nào** trong cả kernel plane và connector plane
- ✅ Tự orchestrate workflow (sequence các endpoint calls)

**Kernel Plane vs Connector Plane:**
- **Kernel Plane** = Primitives (low-level operations)
- **Connector Plane** = Device abstraction (high-level operations)
- GPT Action có thể chọn dùng plane nào tùy theo use case

---

## 📊 KỊCH BẢN THỰC TẾ

### Scenario 1: User muốn kiểm tra status thiết bị

**User Chat:**
```
User: "Kiểm tra status của thiết bị printer"
```

**GPT Action Workflow:**

**Option A: Dùng Connector Plane (Recommended - Higher Level)**

1. **Create Job**
   ```
   POST /v1/jobs
   {
     "goal": "Check printer status",
     "workspace_root": "workspace"
   }
   → Response: {job_id: "j_xxx", status: "OK"}
   ```

2. **Scan Devices**
   ```
   POST /v1/devices/scan
   {
     "job_id": "j_xxx",
     "filters": {"device_class": ["printer"]},
     "max_devices": 10
   }
   → Response: {
       status: "OK",
       devices: [{device_id: "dev.printer:001", ...}],
       suggested_next: "call_capabilities"  // ← GPT Action biết next step
     }
   ```

3. **Get Capabilities**
   ```
   GET /v1/devices/dev.printer:001/capabilities?job_id=j_xxx
   → Response: {
       status: "OK",
       capabilities: [
         {verb_id: "printer.get_status", risk: "low", ...}
       ],
       suggested_next: "call_exec"  // ← GPT Action biết next step
     }
   ```

4. **Execute Verb**
   ```
   POST /v1/devices/dev.printer:001/exec
   {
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

5. **Format Response cho User**
   ```
   GPT Action: "Printer đang hoạt động bình thường. 
                Status: online, Ink level: 80%"
   ```

**Option B: Dùng Kernel Plane (Lower Level - Direct)**

1. **Create Job**
   ```
   POST /v1/jobs
   ```

2. **Run Command Directly**
   ```
   POST /v1/commands/run
   {
     "job_id": "j_xxx",
     "cwd": "workspace",
     "command": "powershell Get-Printer | ConvertTo-Json",
     "shell": "powershell"
   }
   → Response: {
       status: "OK",
       stdout_raw: "{...printer info...}",
       exit_code: 0
     }
   ```

3. **Parse Output và Trả User**

**So sánh:**
- **Option A (Connector Plane):** Higher level, structured, có `suggested_next` hướng dẫn
- **Option B (Kernel Plane):** Lower level, flexible, GPT Action phải tự parse output

**✅ GPT Action CÓ THỂ CHỌN TÙY Ý dùng Option A hoặc Option B!**

---

### Scenario 2: User muốn sửa file config

**User Chat:**
```
User: "Sửa file config.json, thay đổi port từ 8080 sang 8081"
```

**GPT Action Workflow (Kernel Plane - Primitives):**

1. **Create Job**
   ```
   POST /v1/jobs
   ```

2. **Read File (DISCOVER)**
   ```
   POST /v1/fs/read
   {
     "job_id": "j_xxx",
     "path": "config.json"
   }
   → Response: {
       status: "OK",
       content: '{"port": 8080, ...}',
       truncated: false
     }
   ```

3. **Modify Content (ACT)**
   - GPT Action parse JSON, thay đổi port

4. **Write File (ACT)**
   ```
   POST /v1/fs/write
   {
     "job_id": "j_xxx",
     "path": "config.json",
     "content": '{"port": 8081, ...}',
     "overwrite": true
   }
   → Response: {
       status: "OK",
       suggested_next: "continue"
     }
   ```

5. **Verify (VERIFY)**
   ```
   POST /v1/fs/read
   {
     "job_id": "j_xxx",
     "path": "config.json"
   }
   → Response: {
       content: '{"port": 8081, ...}'  // ✅ Verified
     }
   ```

6. **Format Response cho User**
   ```
   GPT Action: "Đã sửa file config.json, port đã thay đổi từ 8080 sang 8081"
   ```

**✅ GPT Action dùng Kernel Plane primitives (fs_read, fs_write) để sửa file!**

---

### Scenario 3: User muốn chạy lệnh phức tạp

**User Chat:**
```
User: "Chạy script build và deploy ứng dụng"
```

**GPT Action Workflow (Kernel Plane - Plan Execution):**

1. **Create Job**
   ```
   POST /v1/jobs
   ```

2. **Execute Plan (Multiple Steps)**
   ```
   POST /v1/plan/execute
   {
     "job_id": "j_xxx",
     "plan": [
       {
         "type": "run_command",
         "command": "npm install",
         "shell": "powershell",
         "cwd": "workspace",
         "id": "step_0"
       },
       {
         "type": "run_command",
         "command": "npm run build",
         "shell": "powershell",
         "cwd": "workspace",
         "id": "step_1",
         "depends_on": ["step_0"]
       },
       {
         "type": "run_command",
         "command": "npm run deploy",
         "shell": "powershell",
         "cwd": "workspace",
         "id": "step_2",
         "depends_on": ["step_1"]
       }
     ],
     "fail_fast": true
   }
   → Response: {
       status: "OK",
       steps: [
         {id: "step_0", status: "OK", ...},
         {id: "step_1", status: "OK", ...},
         {id: "step_2", status: "OK", ...}
       ]
     }
   ```

**✅ GPT Action dùng Kernel Plane plan execution để chạy multi-step workflow!**

---

### Scenario 4: User muốn tương tác với terminal interactive

**User Chat:**
```
User: "Chạy npm init và trả lời các câu hỏi"
```

**GPT Action Workflow (Kernel Plane - Terminal Primitives):**

1. **Create Job**
   ```
   POST /v1/jobs
   ```

2. **Start Terminal**
   ```
   POST /v1/term/start
   {
     "job_id": "j_xxx",
     "command": "npm init",
     "cwd": "workspace"
   }
   → Response: {
       status: "OK",
       session_id: "term_xxx"
     }
   ```

3. **Read Terminal Output (wait for prompt)**
   ```
   POST /v1/term/read
   {
     "job_id": "j_xxx",
     "session_id": "term_xxx",
     "wait_ms": 500
   }
   → Response: {
       status: "OK",
       stdout: "package name: (workspace)",
       detected_interactive: true
     }
   ```

4. **Send Response**
   ```
   POST /v1/term/send
   {
     "job_id": "j_xxx",
     "session_id": "term_xxx",
     "input": "my-app\n"
   }
   ```

5. **Continue Reading và Sending** (loop cho đến khi xong)

6. **Stop Terminal**
   ```
   POST /v1/term/stop
   {
     "job_id": "j_xxx",
     "session_id": "term_xxx"
   }
   ```

**✅ GPT Action dùng Kernel Plane terminal primitives để handle interactive commands!**

---

### Scenario 5: User muốn thao tác GUI

**User Chat:**
```
User: "Mở Notepad và gõ 'Hello World'"
```

**GPT Action Workflow (Kernel Plane - UI Primitives):**

1. **Create Job**
   ```
   POST /v1/jobs
   ```

2. **Take Screenshot**
   ```
   POST /v1/ui/snapshot
   {
     "job_id": "j_xxx",
     "mode": "desktop",
     "ocr_enabled": true
   }
   → Response: {
       status: "OK",
       ocr_text: "...",
       ocr_blocks: [...],
       artifact: {id: "snapshot_xxx"}
     }
   ```

3. **Run Command to Open Notepad**
   ```
   POST /v1/commands/run
   {
     "job_id": "j_xxx",
     "command": "notepad",
     "shell": "cmd"
   }
   ```

4. **Wait for Window**
   ```
   POST /v1/ui/wait_text
   {
     "job_id": "j_xxx",
     "text": "Untitled - Notepad",
     "timeout_sec": 10
   }
   ```

5. **Type Text**
   ```
   POST /v1/ui/type
   {
     "job_id": "j_xxx",
     "text": "Hello World"
   }
   ```

**✅ GPT Action dùng Kernel Plane UI primitives để automate GUI!**

---

## 🔄 KERNEL PLANE vs CONNECTOR PLANE

### Kernel Plane (Primitives - Low Level)

**Endpoints:**
- `/v1/jobs` - Job management
- `/v1/commands/run` - Run shell command
- `/v1/fs/read`, `/v1/fs/write`, `/v1/fs/list` - File operations
- `/v1/term/start`, `/v1/term/send`, `/v1/term/read`, `/v1/term/stop` - Terminal
- `/v1/ui/*` - UI automation (snapshot, click, type, wait_text)
- `/v1/plan/execute` - Execute multi-step plan

**Đặc điểm:**
- ✅ Generic, platform-agnostic
- ✅ Flexible - GPT Action tự quyết định workflow
- ✅ Direct control - GPT Action orchestrate mọi bước
- ⚠️ GPT Action phải tự parse output và handle errors

**Use Cases:**
- Sửa file, chạy scripts, build projects
- Terminal interaction, GUI automation
- Generic system operations

---

### Connector Plane (Device Abstraction - High Level)

**Endpoints:**
- `/v1/devices/scan` - Discover devices
- `/v1/devices/{id}/capabilities` - Get device capabilities
- `/v1/devices/{id}/exec` - Execute device verb
- `/v1/devices/{id}/diagnose` - Diagnose device
- `/v1/devices/{id}/fix` - Auto-fix device

**Đặc điểm:**
- ✅ Structured - Response có `suggested_next` hướng dẫn
- ✅ Semantic - Verb-based (get_status, set_config, factory_reset)
- ✅ Device-aware - Biết device type, capabilities, risks
- ✅ Approval-aware - Handle approval flow tự động
- ✅ Evidence-driven - Collect evidence tự động

**Use Cases:**
- Interact với devices (printers, phones, IoT)
- Device-specific operations
- Structured device workflows

---

## 🎯 GPT ACTION DECISION LOGIC

### Khi Nào Dùng Kernel Plane?

**GPT Action chọn Kernel Plane khi:**
- User yêu cầu generic operations (sửa file, chạy command, build project)
- Cần flexibility và direct control
- Không có device-specific requirements
- Cần handle complex workflows (multi-step, conditional)

**Example:**
```
User: "Sửa file config.json"
→ GPT Action: Dùng /v1/fs/read + /v1/fs/write (Kernel Plane)
```

---

### Khi Nào Dùng Connector Plane?

**GPT Action chọn Connector Plane khi:**
- User yêu cầu device operations (check printer status, factory reset phone)
- Cần structured response với `suggested_next` guidance
- Cần device-specific semantics (verbs, capabilities)
- Cần approval handling tự động

**Example:**
```
User: "Kiểm tra status printer"
→ GPT Action: Dùng /v1/devices/scan → /v1/devices/{id}/capabilities → /v1/devices/{id}/exec (Connector Plane)
```

---

## 📋 WORKFLOW PATTERNS

### Pattern 1: Kernel Plane - DISCOVER → ACT → VERIFY

```
1. POST /v1/jobs
2. POST /v1/fs/list (DISCOVER - tìm file)
3. POST /v1/fs/read (DISCOVER - đọc file)
4. POST /v1/fs/write (ACT - sửa file)
5. POST /v1/fs/read (VERIFY - verify thay đổi)
```

**GPT Action tự orchestrate mọi bước.**

---

### Pattern 2: Connector Plane - SCAN → CAPABILITIES → EXEC

```
1. POST /v1/jobs
2. POST /v1/devices/scan
   → suggested_next: "call_capabilities"
3. GET /v1/devices/{id}/capabilities
   → suggested_next: "call_exec"
4. POST /v1/devices/{id}/exec
   → suggested_next: "continue"
```

**GPT Action follow `suggested_next` guidance.**

---

### Pattern 3: Hybrid - Kernel + Connector

```
1. POST /v1/jobs
2. POST /v1/devices/scan (Connector - tìm device)
3. POST /v1/devices/{id}/exec (Connector - get status)
4. POST /v1/fs/write (Kernel - save status to file)
5. POST /v1/commands/run (Kernel - notify user)
```

**GPT Action mix cả 2 planes tùy theo use case.**

---

## ✅ KẾT LUẬN

### 1. GPT Action Có Quyền Truy Cập Tất Cả Endpoints

**✅ Đúng!** GPT Action có thể gọi **BẤT KỲ endpoint nào** trong OpenAPI spec:
- Kernel Plane endpoints (primitives)
- Connector Plane endpoints (device abstraction)
- GPT Action tự quyết định endpoint nào để dùng

---

### 2. Kịch Bản Thực Tế

**Kernel Plane:**
- Generic operations (file, command, terminal, UI)
- GPT Action tự orchestrate workflow
- Direct control, flexible

**Connector Plane:**
- Device operations (scan, capabilities, exec)
- Structured response với `suggested_next` guidance
- Semantic, device-aware

**GPT Action có thể:**
- Chọn plane nào tùy use case
- Mix cả 2 planes trong 1 workflow
- Follow `suggested_next` từ Connector Plane hoặc tự quyết định với Kernel Plane

---

### 3. Phân Biệt Kernel Plane vs Connector Plane

| Aspect | Kernel Plane | Connector Plane |
|--------|--------------|-----------------|
| **Level** | Low-level primitives | High-level abstraction |
| **Endpoints** | `/v1/commands`, `/v1/fs/*`, `/v1/term/*`, `/v1/ui/*` | `/v1/devices/*` |
| **Response** | Generic output | Structured với `suggested_next` |
| **Control** | GPT Action tự orchestrate | Follow `suggested_next` guidance |
| **Use Cases** | File ops, commands, scripts, GUI | Device operations |
| **Flexibility** | High - GPT Action tự quyết định | Medium - Follow structured flow |

**Cả 2 planes đều quan trọng và GPT Action có thể dùng tùy ý!**

---

**File này mô tả kịch bản thực tế khi GPT Action gọi endpoint để phục vụ user chat tự nhiên.**
