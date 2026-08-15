import asyncio
import httpx
import time
import sys

API_URL = "http://127.0.0.1:3210/v1/chat/completions"
HEADERS = {"Content-Type": "application/json", "Authorization": "Bearer ElA1Q1em2SxnUQM3yupk1sCZMffq_btLQUjMI5TGAbuV2wsIt1ZNcW8A8Jes5CeA"}

# 1. Hàm test gọi 1 Endpoint đơn lẻ
async def test_single_request():
    print("=== TEST 1: SINGLE REQUEST ===")
    payload = {
        "model": "deepseek_headless",
        "messages": [{"role": "user", "content": "Hello! Trả lời bằng đúng 1 từ."}],
        "stream": False
    }
    
    t0 = time.time()
    async with httpx.AsyncClient(timeout=60) as client:
        try:
            res = await client.post(API_URL, headers=HEADERS, json=payload)
            res.raise_for_status()
            print(f"[Success] Thời gian phản hồi: {time.time() - t0:.2f}s")
            print("Response:", res.json()["choices"][0]["message"]["content"])
        except Exception as e:
            print(f"[Error] Single request failed: {e}")
            if hasattr(e, "response") and getattr(e, "response") is not None:
                print(e.response.text)
    print("\n")

# 2. Hàm gọi 1 worker cho test đồng thời
async def fetch_task(client, task_id):
    payload = {
        "model": "deepseek_headless",
        "messages": [{"role": "user", "content": f"Yêu cầu số {task_id}. Hãy đếm từ 1 đến 5."}],
        "stream": False
    }
    
    print(f"[Task {task_id}] Gửi request...")
    t0 = time.time()
    try:
        res = await client.post(API_URL, headers=HEADERS, json=payload)
        res.raise_for_status()
        time_taken = time.time() - t0
        content = res.json()["choices"][0]["message"]["content"].replace("\n", " ")
        print(f"[Task {task_id}] Xong trong {time_taken:.2f}s | Trả lời: {content[:30]}...")
        return {"id": task_id, "status": "success", "time": time_taken}
    except Exception as e:
        print(f"[Task {task_id}] Lỗi sau {time.time() - t0:.2f}s: {e}")
        return {"id": task_id, "status": "error", "error": str(e)}

# 3. Hàm test gọi đồng thời (Concurrent/Stress Test)
async def test_concurrent_requests(num_requests=3):
    print(f"=== TEST 2: CONCURRENT REQUESTS (Gửi {num_requests} request cùng lúc) ===")
    
    t0 = time.time()
    async with httpx.AsyncClient(timeout=120) as client:
        tasks = [fetch_task(client, i) for i in range(1, num_requests + 1)]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
    print(f"\n[Kết quả Test Đồng thời] Tổng thời gian: {time.time() - t0:.2f}s")
    for r in results:
        print(r)

async def main():
    await test_single_request()
    await asyncio.sleep(2)
    await test_concurrent_requests(num_requests=3)

if __name__ == "__main__":
    asyncio.run(main())
