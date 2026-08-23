import asyncio
import httpx
import os
import json
import time
import random

MCP_URL = "http://127.0.0.1:3210/mcp/sse"
NUM_TASKS = 100
TEST_DIR = "mcp_real_tasks"

AUTH_TOKEN = "ElA1Q1em2SxnUQM3yupk1sCZMffq_btLQUjMI5TGAbuV2wsIt1ZNcW8A8Jes5CeA"
HEADERS = {"Authorization": f"Bearer {AUTH_TOKEN}"}

async def call_tool(client: httpx.AsyncClient, name: str, args: dict, task_id: int):
    payload = {
        "jsonrpc": "2.0",
        "id": f"task_{task_id}_{name}",
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": args
        }
    }
    resp = await client.post(MCP_URL, json=payload, headers=HEADERS, timeout=30.0)
    resp.raise_for_status()
    res = resp.json()
    is_error = res.get("result", {}).get("isError", True)
    return not is_error, res

async def simulate_llm_coding_task(client: httpx.AsyncClient, i: int):
    filename = f"{TEST_DIR}/module_{i}.py"
    
    # 1. fs_write: Create a new file
    initial_code = f"def function_{i}():\n    print('Hello {i}')\n    return {i}\n"
    success, res = await call_tool(client, "fs_write", {
        "path": filename,
        "content": initial_code,
        "overwrite": True
    }, i)
    if not success: return False, "fs_write failed"

    # 2. fs_read: Read the file to verify
    success, res = await call_tool(client, "fs_read", {
        "path": filename
    }, i)
    if not success: return False, "fs_read failed"

    # 3. fs_replace: Modify the code (simulate an LLM edit)
    # Note: we use exact matching here which LLMs often get wrong (as noted in audit)
    success, res = await call_tool(client, "fs_replace", {
        "path": filename,
        "replacements": [
            {
                "old_text": f"    print('Hello {i}')\n",
                "new_text": f"    print('Updated Hello {i}')\n"
            }
        ]
    }, i)
    if not success: return False, "fs_replace failed"

    # 4. run_command: Run a python check (simulate testing the code)
    # We will just run python -c "import sys" as a safe command to verify terminal works
    success, res = await call_tool(client, "run_command", {
        "command": f"python -c \"print('Test {i}')\"",
        "timeout_sec": 5
    }, i)
    if not success: return False, "run_command failed"

    return True, "Success"

async def main():
    if not os.path.exists(TEST_DIR):
        os.makedirs(TEST_DIR)

    async with httpx.AsyncClient() as client:
        print(f"Starting {NUM_TASKS} realistic LLM coding tasks...")
        start_time = time.time()
        
        tasks = [simulate_llm_coding_task(client, i) for i in range(NUM_TASKS)]
        results = await asyncio.gather(*tasks)

        total_time = time.time() - start_time
        success_count = sum(1 for r in results if r[0])
        fail_count = NUM_TASKS - success_count

        print(f"\n--- Realistic Task Test Results ---")
        print(f"Total time: {total_time:.2f} seconds")
        print(f"Success: {success_count}/{NUM_TASKS}")
        print(f"Failed: {fail_count}/{NUM_TASKS}")
        
        if fail_count > 0:
            print("Errors encountered:")
            for i, r in enumerate(results):
                if not r[0]:
                    print(f"Task {i} failed at step: {r[1]}")

if __name__ == "__main__":
    asyncio.run(main())
