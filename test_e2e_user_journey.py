import requests
import json
import time
import uuid

# Configuration
GATEWAY_URL = "https://access-zero-by-trust-breather-support-together--trustbee.replit.app"
REGISTRATION_KEY = "trustbee_registration_api_key"

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}")

def run_e2e_user_journey():
    log("=== STARTING END-TO-END USER JOURNEY SIMULATION ===")
    
    # 1. Register Worker via Gateway (Simulating a real user calling the public endpoint)
    log("\nStep 1: Registering Worker via Replit Gateway...")
    reg_url = f"{GATEWAY_URL}/register-worker"
    reg_headers = {
        "Authorization": f"Bearer {REGISTRATION_KEY}",
        "Content-Type": "application/json"
    }
    reg_payload = {
        "user_id": f"test_user_{uuid.uuid4().hex[:4]}",
        "provider": "deepseek"
    }
    
    try:
        log("Sending registration request (Waiting for extension to handshake)...")
        reg_res = requests.post(reg_url, json=reg_payload, headers=reg_headers, timeout=45)
        
        if reg_res.status_code != 200:
            log(f"❌ Registration failed: {reg_res.status_code} - {reg_res.text}")
            return
            
        reg_data = reg_res.json()
        token = reg_data.get("access_token")
        model_id = reg_data.get("model_id")
        log(f"✅ Registration successful!")
        log(f"   Model ID: {model_id}")
        log(f"   Token: {token[:20]}...")
        log("\nWaiting 10 seconds for Browser Extension to initialize tab...")
        time.sleep(10)
    except Exception as e:
        log(f"❌ Error during registration: {e}")
        return

    # 2. Test Stream=False (Direct JSON Response)
    log("\nStep 2: Testing Chat Completions (stream=False)...")
    chat_url = f"{GATEWAY_URL}/v1/chat/completions"
    chat_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }
    chat_payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Return the exact word 'SYNC_TEST'"}],
        "stream": False
    }
    
    try:
        chat_res = requests.post(chat_url, json=chat_payload, headers=chat_headers, timeout=60)
        log(f"Gateway Response Status: {chat_res.status_code}")
        if chat_res.status_code == 200:
             content = chat_res.json().get('choices', [{}])[0].get('message', {}).get('content', '')
             log(f"✅ JSON Result: {content}")
        else:
             log(f"❌ JSON Failed: {chat_res.text}")
    except Exception as e:
        log(f"❌ Error during non-streaming test: {e}")

    # Delay to ensure completely clean state before next request
    time.sleep(2)

    # 3. Test Stream=True (SSE Stream)
    log("\nStep 3: Testing Chat Completions (stream=True)...")
    chat_payload_stream = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Explain briefly what SSE is."}],
        "stream": True
    }
    
    try:
        with requests.post(chat_url, json=chat_payload_stream, headers=chat_headers, stream=True, timeout=60) as response:
            log(f"Gateway Response Status: {response.status_code}")
            if response.status_code != 200:
                log(f"❌ SSE Request Failed: {response.text}")
            else:
                log("📥 Receiving SSE Chunks:")
                chunk_count = 0
                accumulated_text = ""
                for line in response.iter_lines():
                    if line:
                        decoded_line = line.decode('utf-8')
                        if decoded_line.startswith("data: "):
                            data = decoded_line[6:]
                            if data == "[DONE]":
                                log("\n✅ Received [DONE] signal.")
                                break
                            
                            try:
                                json_data = json.loads(data)
                                delta = json_data.get('choices', [{}])[0].get('delta', {}).get('content', '')
                                if delta:
                                    accumulated_text += delta
                                    # Print snippet of chunk stream exactly as it arrives
                                    if chunk_count % 5 == 0:  # Log every 5th chunk to avoid spamming terminal
                                        log(f"   [Chunk {chunk_count}] +\"{delta}\"")
                                    chunk_count += 1
                            except json.JSONDecodeError:
                                log(f"   [Parse Error on Line]: {decoded_line}")
                
                log(f"✅ Final Accumulated Text (from {chunk_count} chunks):")
                log(f"   {accumulated_text[:150]}...\n")
    except Exception as e:
        log(f"❌ Error during streaming test: {e}")

    log("\n=== END-TO-END USER JOURNEY SIMULATION COMPLETED ===")

if __name__ == "__main__":
    run_e2e_user_journey()
