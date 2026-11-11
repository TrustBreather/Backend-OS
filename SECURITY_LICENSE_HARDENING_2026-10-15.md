# Báo cáo & Kế hoạch vá — Bảo mật License và Đóng gói

**Ngày:** 2026-10-15
**Đối tượng:** `gpt_agent.exe` (28.376.135 bytes, SHA-256 `58142ecd021447809b27e8ec4e2f11cf80fa5d3b4b2e338de0b4689f1d3e9c95`)
**Nguồn đối chiếu:** source tree `backend-os-kernel-integrated/`
**Phương pháp:** bung PyInstaller archive (243/243 entry, 1051 module) + đọc bytecode + đối chiếu source

---

## 1. Tóm tắt điều hành

Hệ thống có **3 lớp bảo vệ thật** (PyArmor v8+, Nuitka `.pyd`, chữ ký Ed25519) nhưng
**6 lỗ hổng** khiến chúng mất phần lớn tác dụng. Nghiêm trọng nhất không phải là
"dễ patch" — mà là **mô hình tin cậy bị phá vỡ từ bên trong**:

| # | Mức | Vấn đề | Hệ quả |
|---|-----|--------|--------|
| F-01 | 🔴 CRITICAL | `load_public_key()` cho phép env var `PUBLIC_KEY_PEM` ghi đè public key | Kẻ tấn công tự ký license hợp lệ — **phá vỡ toàn bộ PKI** |
| F-02 | 🔴 CRITICAL | `license.json` được commit vào git với `hdid: "SKIP"` | Ai clone repo cũng có license chạy được |
| F-03 | 🟠 HIGH | `generate_license.py` ghi `expires`, verifier đọc `expires_at` | License sinh bởi script này **không bao giờ hết hạn** |
| F-04 | 🟠 HIGH | `ALLOW_LICENSE_BYPASS_FOR_DEV` + `ENVIRONMENT` mặc định `development` | Một biến môi trường phá vỡ fail-closed |
| F-05 | 🟠 HIGH | `BACKEND_OS_ALLOW_INVALID_LICENSE_AUTH` trong `auth_dep` | Bypass auth cho 14 router |
| F-06 | 🟡 MEDIUM | `core/security.py` chứa logic quyết định nhưng **không** nằm trong `PYARMOR_TARGETS` | Mắt xích yếu nhất bị để trần |

**Kết luận ngắn:** Việc "bung được" binary là bình thường (PyInstaller không phải
bảo mật). Vấn đề thật là **logic quyết định sống/chết nằm ở module không được bảo vệ,
và có cửa ghi đè do chính bạn tạo ra**.

---

## 2. Trạng thái các lớp bảo vệ

| Lớp | Phạm vi | Đánh giá |
|-----|---------|----------|
| PyInstaller | Toàn bộ bundle | ❌ Không phải bảo mật — bung 100%, 0 fail |
| **PyArmor v8+** | 9 file (`launcher`, `auth_verifier`, `anti_debugging`, `setup_files`, `service_wrapper`, `canonical_pipeline`, `utils/file_actions_helpers`, `safe_mode_support`, `core/config`) | ✅ Vững — bytecode bị thay bằng stub 36 byte |
| **Nuitka** | `app.py`, `swarm_engine.py`, `openai_bridge.py` → `.pyd` | ✅ Vững nhất — cần Ghidra/IDA |
| Ed25519 | Chữ ký license | ✅ Thuật toán đúng — nhưng vô hiệu bởi F-01 |
| Anti-debug | `anti_debugging.py` | ⚠️ Chỉ quét tên process — dễ vượt |

Tỷ lệ module được PyArmor: **9 / 1051 ≈ 0.86%**. Phần còn lại đọc được trực tiếp.

---

## 3. Chi tiết lỗ hổng và cách vá

### F-01 🔴 CRITICAL — Env var ghi đè public key

**Vị trí:** `auth_verifier.py:47-60`

```python
def load_public_key():
    pem_data = os.environ.get("PUBLIC_KEY_PEM")   # <-- nguồn không đáng tin
    if not pem_data:
        base_dir = get_license_path().parent
        key_file = base_dir / "public_key.pem"
        if key_file.exists():
            pem_data = key_file.read_text(encoding='utf-8')
    if not pem_data:
        pem_data = PUBLIC_KEY_PEM
```

**Khai thác:** kẻ tấn công đặt `PUBLIC_KEY_PEM` = public key của họ, tự ký
`license.json` với `hdid` lấy từ `get_hdid.exe`, và mọi kiểm tra đều PASS —
kể cả HDID binding, vì license do chính họ tạo.

**Đây là lỗ hổng nghiêm trọng nhất.** Nó biến "chữ ký bất khả xâm phạm" thành
"chữ ký do người dùng cung cấp".

**Vá:** bỏ hoàn toàn nhánh env, chỉ dùng hằng số nhúng trong module đã bị obfuscate.

```python
def load_public_key():
    if not CRYPTO_AVAILABLE:
        return None
    try:
        public_key = serialization.load_pem_public_key(
            PUBLIC_KEY_PEM.encode('utf-8')   # chỉ hằng số, không đọc ngoài
        )
        if not isinstance(public_key, ed25519.Ed25519PublicKey):
            print("ERROR: Public key is not Ed25519")
            return None
        return public_key
    except Exception as e:
        print(f"Error loading public key: {e}")
        return None
```

Nếu cần xoay key, dùng **key ID + nhiều key nhúng**, không dùng env.

---

### F-02 🔴 CRITICAL — License test bị commit vào git

**Bằng chứng:** `git ls-files` trong project gốc:

```
TRACKED   : license.json
TRACKED   : client_config.json
TRACKED   : license_public_key.pem
TRACKED   : mcp_tools.json
TRACKED   : ngrok_config.txt
```

`license.json` hiện tại:

```json
{
  "payload": {
    "expires": "2027-08-22T11:14:11.364363",
    "hdid": "SKIP",
    "type": "test",
    "max_devices": 99
  }
}
```

`hdid: "SKIP"` → `auth_verifier.py:150` chấp nhận mọi máy:

```python
if license_hdid != "SKIP" and license_hdid != current_hdid:
    return False, "HDID mismatch"
```

**Vá:**
1. `git rm --cached license.json` và thêm vào `.gitignore`.
2. Xoá khỏi lịch sử git (`git filter-repo`) — chỉ xoá file ở HEAD là chưa đủ.
3. Cấm hằng số `"SKIP"` trong build production:

```python
if license_hdid == "SKIP":
    if os.getenv("ENVIRONMENT", "development").lower() == "production":
        return False, "License HDID=SKIP không được phép trong production"
```

---

### F-03 🟠 HIGH — Sai tên trường `expires` vs `expires_at`

**Bằng chứng:** đối chiếu issuer và verifier.

`issue_license.py` → `tools/license-generator/backend/license/issuer.py:28`
ghi đúng:

```python
'expires_at': expires_at,
```

Nhưng `generate_license.py:30-37` trong repo ghi **sai**:

```python
license_data = {
    "issued": datetime.now().isoformat(),
    "expires": (datetime.now() + timedelta(days=365)).isoformat(),  # <-- SAI
    "type": "test",
    "hdid": "SKIP",
}
```

Trong khi `auth_verifier.py:139` chỉ đọc `expires_at`:

```python
expires_at = payload.get("expires_at")
if expires_at:          # None -> bỏ qua toàn bộ kiểm tra hạn
    ...
```

**Hệ quả chính xác (không phóng đại):**
- License phát hành qua `issue_license.py` → **vẫn enforce hạn đúng**.
- License sinh bởi `generate_license.py` (gồm `license.json` đang commit) → **vĩnh viễn không hết hạn**.

**Vá:** sửa `generate_license.py` dùng `expires_at` dạng Unix timestamp cho khớp issuer,
và làm verifier **fail-closed khi thiếu trường**:

```python
expires_at = payload.get("expires_at")
if expires_at is None:
    return False, "License thiếu trường expires_at"
if get_trusted_time() > int(expires_at):
    return False, f"License expired (expired at {expires_at})"
```

---

### F-04 🟠 HIGH — Bypass dev và mặc định `development`

**Vị trí:** `app.py:351-386` và `core/security.py:17-36`

```python
environment = os.getenv("ENVIRONMENT", "development").lower()
allow_bypass = os.getenv("ALLOW_LICENSE_BYPASS_FOR_DEV", "0") == "1"
```

**Bằng chứng:** `.env` thực tế **không đặt** `ENVIRONMENT` →

```
=== ENVIRONMENT in .env? ===
NOT SET -> defaults to 'development'
```

Nghĩa là bản build đang chạy ở chế độ `development`. Chỉ cần thêm
`ALLOW_LICENSE_BYPASS_FOR_DEV=1` là qua mọi cổng license.

**Vá:** đảo mặc định thành fail-closed và loại bypass khỏi artifact production:

```python
# Mặc định PRODUCTION, không phải development
environment = os.getenv("ENVIRONMENT", "production").lower()
```

```python
# Tại build time: nhúng cờ, không đọc runtime
import build_flags  # sinh bởi build_armored.py
if build_flags.IS_PRODUCTION and allow_bypass:
    raise RuntimeError("Bypass flag không được phép trong bản production")
```

Đặt `ENVIRONMENT=production` trong `.env.example` và trong `build.spec`.

---

### F-05 🟠 HIGH — Bypass auth trong `auth_dep`

**Vị trí:** `core/security.py:72-80`

```python
allow_invalid_license = os.getenv("BACKEND_OS_ALLOW_INVALID_LICENSE_AUTH", "0") == "1"
if allow_invalid_license and environment != "production" and is_local_client:
    logger.warning("[AUTH WARN] Local dev/test license bypass enabled: %s", message)
    return True
```

**Phạm vi ảnh hưởng:** `auth_dep` được dùng ở **14 router** — `jobs`, `fs`, `devices`,
`commands`, `artifacts`, `system`, `ui`, `verbs`, `playbooks`, `catalog`, `actions`,
`internal`, `mcp_executor`, `swarm/endpoints`.

Điều kiện `is_local_client` **không bảo vệ được** khi kernel bind `0.0.0.0`
(xem F-07) và có ngrok tunnel.

**Vá:** xoá hẳn nhánh bypass khỏi code production, hoặc đưa toàn bộ vào module
Nuitka với cờ build-time.

---

### F-06 🟡 MEDIUM — Module quyết định không được bảo vệ

**Bằng chứng:** `build_armored.py:29-39`

```python
PYARMOR_TARGETS = [
    "launcher.py", "auth_verifier.py", "anti_debugging.py",
    "setup_files.py", "service_wrapper.py", "canonical_pipeline.py",
    "utils/file_actions_helpers.py", "safe_mode_support.py", "core/config.py",
]
```

`core/security.py` **không có trong danh sách** — dù nó chứa `verify_integrity()`
và `auth_dep()`, tức toàn bộ quyết định cho phép/từ chối request.

**Vá:** thêm vào cả hai danh sách:

```python
PYARMOR_TARGETS = [
    # ... hiện có ...
    "core/security.py",
]

NUITKA_TARGETS = [
    "app.py", "swarm_engine.py", "openai_bridge.py",
    "core/security.py",        # thêm: logic quyết định
    "auth_verifier.py",        # thêm: thay vì chỉ PyArmor
]
```

**Nguyên tắc:** logic quyết định (allow/deny) phải nằm **cùng module** với
phần bị bảo vệ mạnh nhất.

---

### F-07 🟡 MEDIUM — Bind `0.0.0.0` và secret trong config

**Bằng chứng:** `.env` thực tế:

```
HOST=0.0.0.0
PORT=3210
```

Kết hợp `client_config.json` (tracked trong git) chứa API key plaintext:

```json
"apiKey": "[REDACTED — rotate this credential]"
```

**Vá:**
1. Đổi `HOST=127.0.0.1`. Nếu cần truy cập ngoài, dùng reverse proxy có TLS.
2. `git rm --cached client_config.json`, thay bằng `.example` không có key.
3. **Rotate** token `GPT_AGENT_TOKEN` — nó đã nằm trong git history và trong bundle phát hành.

---

## 4. Việc cần làm ngay (theo thứ tự)

### Khẩn cấp — trong hôm nay
- [ ] **Rotate toàn bộ secrets**: `GPT_AGENT_TOKEN`, API key trong `client_config.json`, ngrok authtoken.
- [ ] Thu hồi SSH key trong `Backend-OS_deploy/.env` (comment: `release-to-git TrustBreath/Backend-OS 2026-07-21`) và `deploy_ssh_key`.
- [ ] `git rm --cached` các file: `license.json`, `client_config.json`, `mcp_tools.json`, `ngrok_config.txt`.
- [ ] Xoá secrets khỏi **lịch sử git** (`git filter-repo --path ... --invert-paths`).

### Trước bản phát hành kế tiếp
- [ ] **F-01**: bỏ nhánh `PUBLIC_KEY_PEM` env trong `auth_verifier.load_public_key()`.
- [ ] **F-04**: đổi mặc định `ENVIRONMENT` → `production`.
- [ ] **F-05**: xoá nhánh bypass trong `auth_dep`.
- [ ] **F-03**: sửa `generate_license.py`, và cho verifier fail-closed khi thiếu `expires_at`.
- [ ] **F-06**: thêm `core/security.py` vào `NUITKA_TARGETS` và `PYARMOR_TARGETS`.
- [ ] **F-02**: cấm `hdid == "SKIP"` trong production.

### Củng cố thêm
- [ ] Bind `127.0.0.1` thay vì `0.0.0.0`.
- [ ] Thay `verify_integrity()` (hiện là dead code) bằng cơ chế thật, hoặc xoá để tránh nhầm tưởng.
- [ ] Mở rộng anti-debug: kiểm tra cả handle, module loaded, timing — không chỉ tên process.
- [ ] Bổ sung test regression: assert rằng build production **không** chứa chuỗi `ALLOW_LICENSE_BYPASS_FOR_DEV`.

---

## 5. Checklist xác minh sau khi vá

Chạy các lệnh sau trên artifact mới và xác nhận **tất cả** đều đạt:

```powershell
# 1. Không còn chuỗi bypass trong binary
Select-String -Path dist_armored\gpt_agent.exe -Pattern 'ALLOW_LICENSE_BYPASS_FOR_DEV' -Encoding ascii -List
# Kỳ vọng: không có kết quả

# 2. Không còn env override public key
Select-String -Path dist_armored\gpt_agent.exe -Pattern 'PUBLIC_KEY_PEM' -Encoding ascii -List
# Kỳ vọng: không có kết quả

# 3. Không còn SKIP trong license path
Select-String -Path dist_armored\gpt_agent.exe -Pattern 'hdid.*SKIP' -Encoding ascii -List
# Kỳ vọng: không có kết quả

# 4. Secret không nằm trong git
git ls-files | Select-String -Pattern 'license\.json|client_config|\.env$|ngrok_config'
# Kỳ vọng: không có kết quả

# 5. Test fail-closed (đã có sẵn)
pytest tests/regression/test_license_fail_closed.py tests/unit/test_integrity_startup.py -v
```

Thêm test mới cho F-01:

```python
def test_env_cannot_override_public_key(monkeypatch, tmp_path):
    """PUBLIC_KEY_PEM env không được phép thay đổi trust anchor."""
    import auth_verifier
    attacker_key = generate_attacker_keypair_pem()
    monkeypatch.setenv("PUBLIC_KEY_PEM", attacker_key)
    loaded = auth_verifier.load_public_key()
    assert loaded.public_bytes_raw() == auth_verifier.PUBLIC_KEY_PEM_RAW
```

---

## 6. Phụ lục — Bằng chứng kỹ thuật

### Cấu trúc artifact
- PyInstaller 6.22.3, Python 3.12.10, PE32+ x64
- 243 entry CArchive; PYZ 1062 module (1051 dump OK, 11 namespace package)
- File bị PyArmor: `auth_verifier`, `canonical_pipeline`, `anti_debugging`, `core.config`, `setup_files`, `launcher`
  → mỗi module là stub 36 byte:
  `names = ['pyarmor_runtime_000000', '__pyarmor__', '__name__', '__file__']`
- File Nuitka: `app.pyd` (395 KB), `openai_bridge.pyd` (381 KB), `swarm_engine.pyd` (549 KB)
  → 27 marker `Nuitka`, 2 `PyInit`
- PyArmor runtime: `pyarmor-vax-000000`, `.pyarmor.ikey`, `PYARMOR_RKEY`

### Kết quả kiểm tra chữ ký license
```
PUBLIC KEY TYPE: Ed25519PublicKey
SIGNATURE VALID against hardcoded key: YES
PAYLOAD KEYS: ['expires', 'hdid', 'issued', 'max_devices', 'type', 'version']
  expires     : 2027-08-22T11:14:11.364363
  expires_at  : None
  hdid        : SKIP
```

### Caller của `auth_dep` (14 router + 2)
```
api/deps.py, api/routers/{actions,artifacts,catalog,commands,devices,fs,
internal,jobs,playbooks,system,verbs}.py, mcp_core/mcp_executor.py,
mcp_sse_router.py, swarm/endpoints.py
```

### `verify_integrity()` — dead code
Grep toàn repo: chỉ định nghĩa tại `core/security.py:17`, **không có caller**.
Cơ chế kiểm tra thật là `_startup_integrity_check()` trong `app.py:351`.

---

## 7. Nguyên tắc kiến trúc rút ra

1. **Không tách logic quyết định khỏi module được bảo vệ.** `auth_verifier` bị khoá
   nhưng chỉ trả `(bool, str)`; người quyết định là `core/security.py` — lại để trần.

2. **Trust anchor phải là hằng số bất biến.** Bất kỳ `os.getenv()` nào trên
   đường xác minh chữ ký đều là lỗ hổng, không phải tính năng.

3. **Bypass phải bị loại ở build time, không phải runtime.** Env var tồn tại trong
   artifact production nghĩa là backdoor do chính bạn ship.

4. **Mặc định phải là fail-closed.** `.getenv("ENVIRONMENT", "development")` khiến
   mọi cấu hình thiếu sót đều rơi vào chế độ dễ bypass nhất.

5. **Packaging không phải bảo mật.** PyInstaller chỉ là định dạng đóng gói;
   giá trị bảo vệ thực nằm ở Nuitka và PyArmor — và cả hai đều bị vô hiệu
   nếu logic quyết định nằm ngoài vùng phủ.

---

*Báo cáo dựa trên phân tích tĩnh artifact phát hành và đối chiếu source.
Các kết luận về hành vi runtime chưa được kiểm chứng bằng thực thi.*

---

## 8. Addendum — Re-audit artifact hiện tại sau hardening

Phần này **không xóa hoặc sửa lịch sử audit ở trên**. Nó ghi nhận artifact mới
đang có trong workspace và phải được dùng thay cho artifact cũ ở đầu báo cáo.

### 8.1. Identity và provenance hiện tại

**[VERIFIED — shipped artifact]**

```text
Artifact : dist_armored/gpt_agent.exe
Size     : 28,501,361 bytes
SHA-256  : 16fc3a40555358cc27d6856978eebc89b95147dfd9c41b68e57f26050bf877bf
Format   : PE32+ / PyInstaller CArchive
```

**[VERIFIED — build log]** Build log mới kết thúc với `BUILD COMPLETED`
và exit code `0`. Toolchain ghi nhận:

```text
Python    : 3.12.10
Nuitka    : 4.3
PyArmor   : 9.2.7 trial
PyInstaller: 6.22.3
MSVC      : cl 14.5
```

**[VERIFIED — byte provenance]** Các `.pyd` trong CArchive trùng byte với
outputs đã compile ở `dist_armored_src`:

| Module | Bundle SHA-256 | Local output SHA-256 | Match |
|---|---|---|---|
| `app.pyd` | `34dae2148ca6e64f8e90b963b6f02254c4e4926a8d0b395e1f3f5508fe4636c9` | giống bundle | `VERIFIED` |
| `openai_bridge.pyd` | `6166988c4ccc030661893ebc1ef3a33a135f31cca7948698458950dfab667ac2` | giống bundle | `VERIFIED` |
| `swarm_engine.pyd` | `82d840e2f23dc916ae6f45151dd41952a507f0e001ad45d640c613c0323eab0a` | giống bundle | `VERIFIED` |
| `core/security.pyd` | `072848d662f5f9b686d2d2fd1a566fb4893754a5da9eb3f37d08719be215df9c` | giống bundle | `VERIFIED` |

### 8.2. Kết quả trace security boundary

**[VERIFIED — CArchive/PYZ inspection]** Artifact hiện tại có:

```text
CArchive rows       : 246
PYZ modules         : 1062
Decoded code objects: 1051
Decode failures     : 11 namespace/non-code entries
```

Các compiled modules hiện diện:

```text
bapp.pyd
bopenai_bridge.pyd
bswarm_engine.pyd
bcore\security.pyd
```

**[VERIFIED — decision module not in PYZ]** `core.security` **không** xuất hiện
trong PYZ module table và không phải PyArmor stub. Decision boundary đã nằm ở
Nuitka `.pyd`, thay vì Python bytecode đọc trực tiếp như artifact cũ.

**[VERIFIED — bypass strings absent from raw artifact]** Các literal sau không
được tìm thấy trong toàn bộ bytes của EXE:

```text
ALLOW_LICENSE_BYPASS_FOR_DEV
BACKEND_OS_ALLOW_INVALID_LICENSE_AUTH
PUBLIC_KEY_PEM
License HDID=SKIP
```

**[VERIFIED — source contract]** Source hiện tại cũng không còn hai runtime
bypass flags trong `app.py` hoặc `core/security.py`; focused suite bằng `.venv`
đạt:

```text
23 passed, 3 warnings
exit code: 0
```

Warnings là pytest marker/event-loop warnings, không phải test failure.

### 8.3. Exploitability verdict hiện tại

| Surface | Trạng thái | Evidence | Kết luận |
|---|---|---|---|
| Env override public key | `VERIFIED` fixed | Không có `PUBLIC_KEY_PEM` trong raw EXE; source chỉ dùng key nhúng | Known F-01 path không còn được chứng minh trong artifact hiện tại |
| `expires`/`expires_at` bypass | `VERIFIED` fixed ở source/test | 23 focused tests pass; generator/verifier contract mới | Chưa claim runtime license E2E |
| `hdid: SKIP` ngoài explicit development | `VERIFIED` fixed ở source/test | Test production/staging/missing env đều reject | Chưa claim runtime customer-license E2E |
| `core.security` readable Python logic | `VERIFIED` fixed ở bundle | `core.security` absent from PYZ; `bcore\security.pyd` present | Known F-06 exposure đã được thu hẹp |
| Runtime license/auth bypass strings | `VERIFIED` absent | Raw EXE scan không thấy hai flag | Không chứng minh mọi binary patching/reverse engineering là bất khả thi |
| Native `.pyd` semantic call graph | `BLOCKED` | Ghidra 12.1.4 available nhưng REA dossier không hoàn tất trong bounded run | Không được claim native path/race-free/secure tuyệt đối |
| PyInstaller/PYZ reverse engineering | `VERIFIED possible` | 1051 module vẫn decode được | EXE vẫn có thể bị phân tích; obfuscation không phải confidentiality boundary |

### 8.4. Production blockers còn mở

#### P0 — Secret/API key bị bundle trực tiếp

**[VERIFIED — artifact + source]** CArchive vẫn chứa:

```text
bclient_config.json
```

Phân tích JSON chỉ ghi nhận tên key, không in giá trị:

```text
models.providers.backend-os-bridge.apiKey
models.providers.backend-os-headless-proxy.apiKey
```

`build.spec` vẫn liệt kê `client_config.json` trong `datas`. Nếu các giá trị
này còn hoạt động, người có EXE hoặc quyền đọc Git/artifact có thể trích xuất
chúng mà không cần bypass license.

**Verdict:** **BLOCKER — chưa đủ để public production.**

Remediation bắt buộc:

1. Revoke/rotate toàn bộ API keys đã từng nằm trong `client_config.json`.
2. Không bundle file có credential thật.
3. Dùng safe template không secret hoặc tạo config sau provisioning/auth.
4. Scan lại artifact bytes và Git history sau rotation.

#### P1 — PyInstaller hidden-import warnings

**[VERIFIED — build log]** Build vẫn ghi nhận các missing hidden imports:

```text
aiofiles
anthropic
device_plane_contract.device_models
openai
ui_computer_use_contract.engine_models
ui_computer_use_contract.ui_models
tzdata
```

PyInstaller không fail vì các import này, nhưng build success không chứng minh
mọi feature path runtime hoạt động.

**Verdict:** **NOT VERIFIED — cần test route thực tế hoặc loại bỏ các optional
hidden-import declarations có chủ ý.**

#### P1 — Native reverse-engineering resistance chưa được chứng minh

**[NOT VERIFIED]** Ghidra provider đã được detect healthy và import được PE
`.pyd`, nhưng bounded REA dossier không hoàn tất; process được cleanup theo PID
cụ thể. Chưa có pseudocode/call graph evidence cho `core/security.pyd`.

Điều này không làm mất bằng chứng bundle-level rằng `.pyd` đã được đóng gói,
nhưng không cho phép claim native semantic security.

#### P2 — Runtime/release gates chưa đóng

**[NOT RUN / NOT VERIFIED]** Chưa có evidence cho:

- clean-machine install;
- valid externally-issued license runtime;
- invalid/expired license trên EXE mới;
- restart/recovery/rollback;
- browser/extension integration;
- network/soak/load;
- secret rotation/revocation confirmation;
- artifact signing/provenance signature;
- downgrade/upgrade compatibility.

### 8.5. Verdict cuối cho artifact hiện tại

```text
Static security-boundary gate : PASS — VERIFIED
Known runtime bypass removal   : PASS — VERIFIED by source + raw artifact scan
Artifact byte provenance       : PASS — VERIFIED for four .pyd modules
Secret exposure gate           : FAIL — bclient_config.json contains API-key fields
Native semantic audit          : BLOCKED / NOT VERIFIED
Runtime/release readiness      : NOT READY
```

**Kết luận:** Artifact hiện tại đã xử lý đúng exploit path F-01/F-03/F-04/F-05
đã trace trước đó ở mức source/bundle static, nhưng **chưa đủ để public
production** vì còn credential trong `bclient_config.json`, hidden-import/runtime
warnings và các release gates chưa có evidence. Nó chỉ có thể được xem là
**security-boundary hardened build candidate**, không phải `release candidate`
hay `public stable`.

*Addendum này dựa trên artifact SHA-256 `16fc3a40555358cc27d6856978eebc89b95147dfd9c41b68e57f26050bf877bf`, source hiện tại, build log mới, CArchive/PYZ scan, focused tests và byte-hash comparison. Ghidra native dossier chưa hoàn tất nên không được dùng làm bằng chứng PASS.*

## 9. Current source hardening and chaos matrix — 2026-10-29

Phần này bổ sung trạng thái **source hiện tại** sau khi xử lý stale positive
license cache và post-import verifier mutation. Phần này không thay thế hoặc
xóa các kết luận artifact-specific ở mục 8.

### 9.1. Source changes

**[VERIFIED — source diff]**

- Positive license result cache 24 giờ đã được loại bỏ. Mỗi lần
  `verify_license_file()` chạy lại đều đọc, canonicalize và verify license,
  sau đó kiểm tra expiry và HDID.
- `core.security` capture module identity, module origin, embedded trust-anchor
  digest và identity của các callable security-critical.
- Packaged startup fail-closed nếu verifier module, trust anchor, signature
  function, trusted-time function hoặc HDID function bị thay sau khi security
  boundary đã load.
- Packaged authenticated request boundary fail-closed với HTTP 503 nếu runtime
  integrity không còn đúng.
- Không thêm GitHub signed-manifest, commit binding hoặc neutral metadata layer
  trong change này; các phần đó vẫn là release-control-plane work chưa triển khai.

### 9.2. Chaos matrix

**[VERIFIED — focused test run]**

```text
tests/regression/test_license_trust_anchor.py
tests/regression/test_license_fail_closed.py
tests/unit/test_integrity_startup.py
tests/test_security_regressions.py

Result: 37 passed, 1 warning, exit code 0
```

Các mutation đã được exercise:

| Mutation / boundary | Expected | Status |
|---|---|---|
| `check_license` bị thay sau import | Detect, fail closed | `VERIFIED` |
| `verify_license_file` bị thay sau import | Detect, fail closed | `VERIFIED` |
| `verify_signature` bị thay sau import | Detect, fail closed | `VERIFIED` |
| trusted-time function bị thay | Detect, fail closed | `VERIFIED` |
| HDID function bị thay | Detect, fail closed | `VERIFIED` |
| embedded `PUBLIC_KEY_PEM` bị thay | Detect, fail closed | `VERIFIED` |
| forged `check_license=True` tại startup | `SystemExit(1)` | `VERIFIED` |
| verifier bị thay tại authenticated request boundary | HTTP 503 | `VERIFIED` |
| license đổi thành expired sau lần verify trước | Re-read và reject | `VERIFIED` |
| missing `expires_at` | Reject | `VERIFIED` |
| `hdid=SKIP` ngoài explicit development | Reject | `VERIFIED` |

### 9.3. Verification accounting

```text
Python compile touched security modules       : VERIFIED — exit code 0
git diff --check                              : VERIFIED — exit code 0
source-level chaos matrix                    : VERIFIED — 37 passed
new production EXE contains the guard         : NOT VERIFIED
new core/security.pyd provenance               : NOT VERIFIED
AuthentiCode verification                      : NOT RUN
whole-binary replacement resistance            : NOT VERIFIED
pre-import/native/privileged tamper resistance : NOT VERIFIED
```

Source-level PASS không được mở rộng thành claim rằng artifact hiện đang phát
hành đã chứa guard mới. Cần build artifact mới, ghi provenance source commit,
kiểm tra byte/hash/signature rồi chạy lại chaos matrix trên artifact thực.

### 9.4. Release-control-plane gap

Public GitHub artifact manifest hiện vẫn là manifest hash/chunk legacy. Nó chưa
có signed proof và chưa bind rõ `manifest` với Git commit. Vì vậy:

- commit/manifest binding: `NOT IMPLEMENTED`;
- signed release manifest: `NOT IMPLEMENTED`;
- key-rotation metadata policy: `NOT IMPLEMENTED`;
- neutral metadata naming layer: `NOT IMPLEMENTED`.

Các phần này phải được triển khai và test sau baseline source/artifact gate; không
được dùng tên field trung tính để thay thế cho chữ ký, commit binding, hash hoặc
runtime integrity.

### 9.5. Current verdict

```text
Source license hardening                 : PASS — VERIFIED
Source post-import chaos detection       : PASS — VERIFIED
Stale positive-cache regression          : PASS — VERIFIED
Production artifact re-build              : NOT RUN
Production artifact provenance            : NOT VERIFIED
GitHub signed release control plane       : NOT IMPLEMENTED
Runtime/release readiness                  : NOT READY
```

## 10. Signed one-manifest release preparation — 2026-11-11

This addendum records source-level implementation after section 9. It does not
claim that the currently published public manifest or a previously built EXE
already uses this contract.

### 10.1. Implemented source contract

- `backendos-artifact-v2` uses one signed `manifest.json` with neutral fields
  `origin`, `base`, `sequence`, `track`, `floor`, `image`, `segments`, and
  `proof.data`.
- `proof.data` is an Ed25519 signature over canonical JSON excluding only
  `proof`. No signing-key identifier or private material is published.
- The first v2 release retains signed legacy `original_*`/`chunks` mirrors so
  installed v1 clients can parse the same single manifest. The v2 parser rejects
  a mismatch between the two representations.
- Production armored builds require an explicit Ed25519 public proof key and
  inject only that public key into their isolated workspace. The signing private
  key remains external and is never generated, read from `.env`, or committed.
- The release publisher rejects `source_worktree_dirty=true`, signs after
  `split.py`, verifies local parts/proof, stages only release files, pushes, and
  verifies public content through HTTPS.

### 10.2. Current verification status

```text
v2 signed manifest happy path                : VERIFIED — unit coverage
payload / segment / policy tamper             : VERIFIED — unit coverage
unknown proof key                             : VERIFIED — unit coverage
production policy rejects legacy v1           : VERIFIED — unit coverage
legacy reader compatibility mirrors           : VERIFIED — unit coverage
dirty source publisher rejection              : VERIFIED — unit coverage
actual public GitHub v2 publication           : NOT RUN
production EXE injected with public proof key : NOT RUN
real user update through v2 manifest          : NOT RUN
```

The public artifact repository remains on its legacy manifest until the first
operator-run signed v2 build/publish. Release readiness remains `NOT READY`
until that artifact, its provenance, and its user update/rollback path are
verified.
