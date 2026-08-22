
import asyncio
import httpx
import time

API_URL = "http://127.0.0.1:3211/v1/chat/completions"
HEADERS = {"Content-Type": "application/json", "Authorization": "Bearer ElA1Q1em2SxnUQM3yupk1sCZMffq_btLQUjMI5TGAbuV2wsIt1ZNcW8A8Jes5CeA"}

async def fetch(client, i):
    print(f"[Task {i}] Gửi request...")
    start_time = time.time()
    try:
        response = await client.post(
            API_URL,
            headers=HEADERS,
            json={
                "model": "deepseek_headless",
                "messages": [{"role": "user", "content": f"Reply only with the number {i}."}]
            },
            timeout=300.0
        )
        end_time = time.time()
        elapsed = end_time - start_time
        if response.status_code == 200:
            result = response.json()
            content = result["choices"][0]["message"]["content"]
            print(f"[Task {i}] Xong trong {elapsed:.2f}s | Trả lời: {content}")
        else:
            print(f"[Task {i}] Thất bại với HTTP {response.status_code} sau {elapsed:.2f}s")
    except Exception as e:
        print(f"[Task {i}] Lỗi: {e}")

async def main():
    print("=== BẮT ĐẦU TEST 10 REQUEST SONG SONG QUA PORT 3210 ===")
    start_time = time.time()
    
    # Cần timeout lớn vì 10 browser tabs sẽ khá nặng
    async with httpx.AsyncClient(timeout=300.0) as client:
        tasks = [fetch(client, i) for i in range(1, 11)]
        await asyncio.gather(*tasks)
        
    total_time = time.time() - start_time
    print(f"\n[Kết quả] Tổng thời gian hoàn thành 10 request: {total_time:.2f}s")

if __name__ == "__main__":
    asyncio.run(main())

