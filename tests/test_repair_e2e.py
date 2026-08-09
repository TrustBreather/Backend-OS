"""
E2E test: Giả lập đúng luồng sse_generator trong openai_bridge.py
Mục tiêu: Xác nhận repair_json được gọi và trả đúng cho Cline
"""
import json
import re
import sys

# === Inline lại hàm cần test ===
sys.path.insert(0, ".")
from openai_bridge import repair_json, log_to_file

PASS = "✅"
FAIL = "❌"
results = []

def check(label, actual, expected):
    try:
        parsed_actual = json.loads(actual) if isinstance(actual, str) else actual
        parsed_expected = json.loads(expected) if isinstance(expected, str) else expected
        ok = parsed_actual == parsed_expected
    except Exception as e:
        ok = False
        print(f"    [Parse Error] actual={repr(actual)}, err={e}")
    results.append(ok)
    icon = PASS if ok else FAIL
    print(f"  {icon} {label}")
    if not ok:
        print(f"      expected : {expected}")
        print(f"      got      : {actual}")

print("=" * 60)
print("E2E Test: repair_json covers all known failure modes")
print("=" * 60)

# --- Case 1: run_commands với path có dấu ngoặc (lỗi từ session log) ---
print("\n[1] run_commands - unescaped quotes in array")
raw = r'{"commands": ["dir /b "C:/Users/NCO/OneDrive/Desktop/wifi""]}'
got = repair_json(raw)
check("Escaped inner quotes", got, '{"commands": ["dir /b \\"C:/Users/NCO/OneDrive/Desktop/wifi\\""]}')

# --- Case 2: run_commands với path Windows backslash ---
print("\n[2] run_commands - Windows backslash path")
raw2 = r'{"commands": ["dir /b "C:\Users\NCO\Desktop\""]}'
got2 = repair_json(raw2)
try:
    json.loads(got2)
    print(f"  {PASS} Parsed successfully: {got2}")
    results.append(True)
except Exception as e:
    print(f"  {FAIL} Still invalid JSON: {got2} | err: {e}")
    results.append(False)

# --- Case 3: read_files với object bị wrap trong string ---
print("\n[3] read_files - array wrapped in string by LLM")
# LLM sinh ra: {"files": "[{"path":"C:/test.txt"}]"}  (invalid JSON)
raw3 = '{"files": "[{\\"path\\":\\"C:/test.txt\\"}]"}'
# Thực ra string này đã valid (files là string). Case thực tế khi LLM quên escape:
raw3_broken = '{"files": "[{"path":"C:/test.txt"}]"}'
got3 = repair_json(raw3_broken)
try:
    parsed = json.loads(got3)
    # Sau repair, files phải là array (unwrap) hoặc ít nhất là valid JSON
    print(f"  {PASS} Parsed successfully: {got3}")
    results.append(True)
except Exception as e:
    print(f"  {FAIL} Still invalid JSON: {got3} | err: {e}")
    results.append(False)

# --- Case 4: Trường hợp repair_json trả về chuỗi valid - Cline phải parse được ---
print("\n[4] Contract check: output của repair_json phải parse được bởi JSON.parse")
test_cases = [
    r'{"commands": ["dir /b "C:/Users/"]}',
    r'{"command": "echo "hello world""}',
    r'{"path": "C:\Users\NCO\file.txt"}',
    r'{"message": "It said "yes" to everything"}',
]
for tc in test_cases:
    repaired = repair_json(tc)
    try:
        json.loads(repaired)
        print(f"  {PASS} {tc[:40]}...")
        results.append(True)
    except Exception as e:
        print(f"  {FAIL} {tc[:40]}... → {repaired[:60]} | err: {e}")
        results.append(False)

# === Summary ===
print()
print("=" * 60)
ok = sum(results)
total = len(results)
print(f"Results: {ok}/{total} passed | {total - ok} failed")
if total - ok == 0:
    print("🎉 ALL PASSED — repair_json covers all known Cline failure modes")
else:
    print("⚠️  Some cases still FAIL — patch is incomplete")
print("=" * 60)
sys.exit(0 if total - ok == 0 else 1)
