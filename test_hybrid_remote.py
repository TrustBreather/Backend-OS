import requests
import json
import time

def run_test_case(case_name, payload, url, headers):
    print(f"\n{'='*50}")
    print(f"[{time.strftime('%H:%M:%S')}] RUNNING TEST CASE: {case_name}")
    print(f"{'='*50}")
    
    with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
        f.write(f"\n\n{'='*50}\n[{time.strftime('%H:%M:%S')}] RUNNING TEST CASE: {case_name}\n{'='*50}\n")
        f.write(f"Payload Stream Config: {payload.get('stream', 'OMITTED')}\n")

    start_time = time.time()
    
    is_stream = payload.get("stream") == True

    try:
        response = requests.post(url, json=payload, headers=headers, stream=is_stream)
        
        print(f"[{time.strftime('%H:%M:%S')}] HTTP Status Code: {response.status_code}")
        
        with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
             f.write(f"[{time.strftime('%H:%M:%S')}] HTTP Status Code: {response.status_code}\n")

        if response.status_code != 200:
            print(f"❌ FAILED. Response text: {response.text}")
            with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
                 f.write(f"❌ FAILED. Response text: {response.text}\n")
            return

        if is_stream:
            print("Processing SSE Stream...\n")
            first_chunk_time = None
            for line in response.iter_lines():
                if line:
                    decoded_line = line.decode('utf-8')
                    if not first_chunk_time:
                         first_chunk_time = time.time()
                         ttft = first_chunk_time - start_time
                         print(f"⏱️ Time to first token: {ttft:.2f}s")
                         with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
                             f.write(f"⏱️ Time to first token: {ttft:.2f}s\n")

                    print(f"  Received: {decoded_line}")
                    with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
                         f.write(f"  Received: {decoded_line}\n")
        else:
            print("Processing Static Response (Waiting for Harvest)...\n")
            data = response.json()
            elapsed = time.time() - start_time
            print(f"⏱️ Total harvest wait time: {elapsed:.2f}s")
            print(json.dumps(data, indent=2, ensure_ascii=False))
            
            with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
                 f.write(f"⏱️ Total harvest wait time: {elapsed:.2f}s\n")
                 f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            
        print("\n✅ TEST PASSED")
        with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
             f.write("\n✅ TEST PASSED\n")

    except Exception as e:
        print(f"❌ Python Request Exception: {e}")
        with open("hybrid_remote_test_results.log", "a", encoding="utf-8") as f:
             f.write(f"❌ Python Request Exception: {e}\n")


def main():
    # User's provided configuration
    url = "https://access-zero-by-trust-breather-support-together--trustbee.replit.app/v1/chat/completions"
    api_key = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ0YWJfaWQiOjEwNDg3NTE4MTIsInJvbGUiOiJkZWVwc2VlayIsInVzZXJfaWQiOiJjaGF0Z3B0X3VzZXIiLCJ0aWVyIjoiZnJlZSIsImlhdCI6MTc3MjYwMTgwNywiZXhwIjoxNzcyNjAyNzA3fQ.dUMjRQS3FCaDRKDuQeCStGMjuYANg8jPhBCo11uMiJo"
    model_id = "backend-os-tab-1048751812"

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}"
    }
    
    # Initialize Log file
    with open("hybrid_remote_test_results.log", "w", encoding="utf-8") as f:
        f.write(f"--- STARTING REMOTE HYBRID NON-STREAMING TESTS [{time.strftime('%Y-%m-%d %H:%M:%S')}] ---\n")

    base_payload = {
        "model": model_id,
        "messages": [
            {"role": "user", "content": "Tell me a fun fact about Python programming."}
        ]
    }

    # Case 1: stream = True
    payload_1 = base_payload.copy()
    payload_1["stream"] = True
    payload_1["messages"] = [{"role": "user", "content": "Tell me a fun fact about Python programming. (Testing stream=True)"}]
    run_test_case("1. Stream is True", payload_1, url, headers)

    # Case 2: stream = False
    payload_2 = base_payload.copy()
    payload_2["stream"] = False
    payload_2["messages"] = [{"role": "user", "content": "Tell me a fast joke about Java. (Testing stream=False)"}]
    run_test_case("2. Stream is False", payload_2, url, headers)

    # Case 3: omitted stream parameter
    payload_3 = base_payload.copy()
    payload_3["messages"] = [{"role": "user", "content": "Tell me a fact about space. (Testing omitted stream parameter)"}]
    run_test_case("3. Stream Omitted", payload_3, url, headers)
    
    print("\n\nAll tests completed. See 'hybrid_remote_test_results.log' for details.")

if __name__ == "__main__":
    main()
