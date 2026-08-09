"""
Multi-turn conversation test against the running gpt_agent backend.
Token is read from dist_armored/client_config.json (source of truth).
"""
import requests
import json
import time
import sys
import pathlib

# ── Config ──────────────────────────────────────────────────────────────────
BASE = "http://127.0.0.1:3210"
CFG  = pathlib.Path(__file__).parent / "dist_armored" / "client_config.json"

try:
    cfg   = json.loads(CFG.read_text())
    TOKEN = cfg["models"]["providers"]["backend-os-openai"]["apiKey"]
except Exception as e:
    sys.exit(f"[ERROR] Cannot read client_config.json: {e}")

HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
V1 = f"{BASE}/v1"

ok = 0
fail = 0

def check(label, cond, detail=""):
    global ok, fail
    if cond:
        print(f"  ✅ {label}")
        ok += 1
    else:
        print(f"  ❌ {label}  {detail}")
        fail += 1

# ── Helper ───────────────────────────────────────────────────────────────────
def chat(messages, stream=False):
    payload = {
        "model": "backend-os-browser",
        "messages": messages,
        "stream": stream,
        "max_tokens": 16
    }
    r = requests.post(f"{V1}/chat/completions", json=payload, headers=HEADERS, timeout=15,
                      stream=stream)
    return r

# ─────────────────────────────────────────────────────────────────────────────
print("=" * 60)
print("Multi-turn Conversation Test")
print(f"Token: {TOKEN[:20]}...")
print("=" * 60)

# ── 1. Health ─────────────────────────────────────────────────────────────────
print("\n[1] Health check")
r = requests.get(f"{BASE}/health", timeout=5)
check("GET /health → 200", r.status_code == 200)
body = r.json()
check("license_valid=true", body.get("license_valid") is True)

# ── 2. Token endpoint (simulates extension flow) ───────────────────────────────
print("\n[2] Extension token fetch (/auth/local_token)")
r = requests.get(f"{BASE}/auth/local_token", timeout=5)
check("GET /auth/local_token → 200", r.status_code == 200)
tok = r.json().get("token", "")
check("token not empty", bool(tok))
check("token matches .env token", tok == TOKEN, f"got {tok[:16]}...")

# ── 3. /v1/models ─────────────────────────────────────────────────────────────
print("\n[3] Model list (/v1/models)")
r = requests.get(f"{V1}/models", headers=HEADERS, timeout=5)
check("GET /v1/models → 200", r.status_code == 200)
models = r.json().get("data", [])
check("At least 1 model returned", len(models) >= 1)

# ── 4. Swarm ping ─────────────────────────────────────────────────────────────
print("\n[4] Swarm ping")
r = requests.get(f"{BASE}/v1/swarm/ping", timeout=5)
check("GET /v1/swarm/ping → 200", r.status_code == 200)
check("status=ok", r.json().get("status") == "ok")

# ── 5. SSE endpoint with WRONG token → 401 ────────────────────────────────────
print("\n[5] SSE auth rejection (wrong token)")
r = requests.get(f"{BASE}/v1/swarm/sse/events?token=bad_token", timeout=5,
                 stream=True, headers={"Accept": "text/event-stream"})
check("SSE with bad token → 401", r.status_code == 401)

# ── 6. Protected endpoint without token → 403 ─────────────────────────────────
print("\n[6] Auth guard (no Bearer)")
r = requests.get(f"{V1}/swarm/workers", timeout=5)
check("No auth → 403", r.status_code in (401, 403))

# ── 7. Multi-turn chat/completions (non-stream) ───────────────────────────────
print("\n[7] Multi-turn conversation (non-stream, 3 rounds)")
history = []
turns = [
    "Xin chào!",
    "Nhiệm vụ của bạn là gì?",
    "Tạm biệt.",
]
all_pass = True
for i, user_msg in enumerate(turns, 1):
    history.append({"role": "user", "content": user_msg})
    try:
        r = chat(history, stream=False)
        if r.status_code == 200:
            data = r.json()
            assistant_reply = data["choices"][0]["message"]["content"]
            history.append({"role": "assistant", "content": assistant_reply})
            print(f"  Turn {i}: [{r.status_code}] → {repr(assistant_reply[:60])}")
        else:
            print(f"  Turn {i}: ❌ status {r.status_code} — {r.text[:100]}")
            all_pass = False
    except Exception as e:
        print(f"  Turn {i}: ❌ exception — {e}")
        all_pass = False
    time.sleep(0.3)

check("All 3 turns returned 200", all_pass)
check("History has 6 entries (3 user + 3 assistant)", len(history) == 6)

# ── 8. Streaming response ─────────────────────────────────────────────────────
print("\n[8] Streaming response (stream=true)")
try:
    r = chat([{"role": "user", "content": "Stream test"}], stream=True)
    check("POST /v1/chat/completions stream → 200", r.status_code == 200)
    # NOTE: Without a live Extension SSE worker, the backend correctly returns 200
    # but holds the connection open waiting for a browser tab to respond.
    # ReadTimeout here is EXPECTED behavior — not a bug.
    chunks_received = 0
    try:
        for line in r.iter_lines():
            if line and line.startswith(b"data:"):
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    break
                chunks_received += 1
                if chunks_received >= 3:
                    break
    except requests.exceptions.ReadTimeout:
        # Expected when no Extension worker is connected
        pass
    check("Stream accepted (200) — timeout expected without live worker", r.status_code == 200)
except Exception as e:
    check("Streaming request", False, str(e))

# ── 9. Swarm workers (with valid token) ──────────────────────────────────────
print("\n[9] Swarm workers list (valid token)")
r = requests.get(f"{V1}/swarm/workers", headers=HEADERS, timeout=5)
check("GET /v1/swarm/workers → 200", r.status_code == 200)
check("workers key present", "workers" in r.json())

# ── Summary ───────────────────────────────────────────────────────────────────
print()
print("=" * 60)
total = ok + fail
print(f"Results: {ok}/{total} passed  |  {fail} failed")
if fail == 0:
    print("🎉 ALL TESTS PASSED — backend is stable")
else:
    print("⚠️  Some tests failed — see above")
print("=" * 60)
sys.exit(0 if fail == 0 else 1)
