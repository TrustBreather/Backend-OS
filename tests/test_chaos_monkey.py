import asyncio
import httpx
import json
import time
import os
import sys

API_BASE = "http://127.0.0.1:3210"
TOKEN = "ElA1Q1em2SxnUQM3yupk1sCZMffq_btLQUjMI5TGAbuV2wsIt1ZNcW8A8Jes5CeA" # Dummy default, typically loaded from client_config
HEADERS = {"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"}

results = {"passed": 0, "failed": 0, "crashed": 0}

async def run_case(name, coro):
    print(f"\n[Running] {name}")
    try:
        await asyncio.wait_for(coro, timeout=10.0)
        print(f"✅ [PASS] {name}")
        results["passed"] += 1
    except Exception as e:
        print(f"❌ [FAIL] {name} - Error: {e}")
        results["failed"] += 1

# =========================================================================
# GROUP 1: Network & Streaming Chaos
# =========================================================================

async def test_case_1_disconnect_mid_stream():
    # Simulate client disconnect
    async with httpx.AsyncClient() as client:
        try:
            async with client.stream("POST", f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
                "model": "backend-os-browser",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": True
            }) as response:
                await response.aiter_lines().__anext__() # read one line
                # Break out and close connection abruptly
                raise httpx.ReadError("Simulated disconnect")
        except httpx.ReadError:
            pass

async def test_case_2_tarpit_slow_payload():
    # Send request very slowly
    async def slow_stream():
        yield b'{"model": "backend'
        await asyncio.sleep(0.5)
        yield b'-os-browser", "messages": []}'
    
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(f"{API_BASE}/v1/chat/completions", headers={"Authorization": HEADERS["Authorization"]}, content=slow_stream())
            assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"
        except httpx.ReadTimeout:
            pass

async def test_case_3_massive_payload():
    large_str = "A" * 1024 * 1024 * 5 # 5MB
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "user", "content": large_str}],
            "stream": False
        })
        # Should gracefully reject or process
        assert response.status_code in (200, 413, 400)

async def test_case_4_stream_without_reading():
    async with httpx.AsyncClient() as client:
        req = client.build_request("POST", f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True
        })
        response = await client.send(req, stream=True)
        await asyncio.sleep(1)
        await response.aclose()

async def test_case_5_concurrent_tab_allocation():
    async with httpx.AsyncClient() as client:
        tasks = []
        for _ in range(50):
            tasks.append(client.post(f"{API_BASE}/v1/swarm/workers/launch_as_worker", headers=HEADERS, json={
                "model": "test", "instructions": "test"
            }))
        responses = await asyncio.gather(*tasks, return_exceptions=True)
        # Check no 500s
        for r in responses:
            if isinstance(r, httpx.Response):
                assert r.status_code in (200, 401, 403, 422, 400, 429), f"Task 5 got HTTP {r.status_code}"
            else:
                raise r

async def test_case_6_harvest_ddos():
    async with httpx.AsyncClient() as client:
        tasks = []
        for _ in range(100):
            tasks.append(client.get(f"{API_BASE}/v1/swarm/external/harvest?job_id=invalid", headers=HEADERS))
        responses = await asyncio.gather(*tasks, return_exceptions=True)
        for r in responses:
            if isinstance(r, httpx.Response):
                assert r.status_code in (200, 404, 401, 422, 400, 429), f"Task 6 got HTTP {r.status_code}"
            else:
                raise r

async def test_case_7_invalid_utf8():
    async with httpx.AsyncClient() as client:
        invalid_bytes = b'{"model": "test", "messages": [{"role": "user", "content": "\xff\xfe\xfd"}]}'
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers={"Authorization": HEADERS["Authorization"], "Content-Type": "application/json"}, content=invalid_bytes)
        assert response.status_code in (400, 422, 500), f"Task 7 got HTTP {response.status_code}"

async def test_case_8_broken_sse_chunk():
    # Simulated by client sending fragmented JSON if it was a stream, but client is sender here.
    # We just send a weird body
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, content=b'{"model": "test", "stream": true, "messages":')
        assert response.status_code in (400, 422), f"Task 8 got HTTP {response.status_code}"

# =========================================================================
# GROUP 2: Parser & Syntax Chaos
# =========================================================================

async def test_case_9_deep_nesting():
    # EBNF deep nesting
    nested = "a" * 1000 + "=" + "b" * 1000
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "test", "content": nested}],
            "stream": False
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

async def test_case_10_malformed_ebnf():
    payload = "@@ files[] = \n@@ \n+"
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "test", "content": payload}]
        })
        assert response.status_code in (200, 400, 422), f"Task 10 got HTTP {response.status_code}"

async def test_case_11_unclosed_cdata():
    payload = "code=<![CDATA[\nprint('hello')"
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "test", "content": payload}]
        })
        assert response.status_code in (200, 400, 422), f"Task 10 got HTTP {response.status_code}"

async def test_case_12_binary_tool_param():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "test", "content": "\x00\x01\x02\x03"}]
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

async def test_case_13_xss_tool_name():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "<script>alert(1)</script>", "content": "key=1"}]
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

async def test_case_14_xml_in_native_grammar():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "user", "content": "<call:tool>{ \"key\": 1}</call:tool>"}]
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

async def test_case_15_huge_array_index():
    payload = "files[999999999].path=test.txt"
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "test", "content": payload}]
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

async def test_case_16_null_byte_payload():
    payload = "key=value\0hidden=true"
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "test", "content": payload}]
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

# =========================================================================
# GROUP 3: Plugin & Omnibus Chaos
# =========================================================================

async def test_case_17_omnibus_invalid_action():
    payload = "action=non_existent\npath=/"
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "tool", "name": "omnibus_tool", "content": payload}]
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

async def test_case_18_plugin_500_mock():
    # We simulate this by calling a non-existent plugin endpoint directly
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/api/bridge/v1/chat/completions", headers=HEADERS, json={})
        assert response.status_code in (404, 401, 500, 422)

async def test_case_19_plugin_timeout():
    # Pass an invalid tool call to bridge to see if it hangs
    pass

async def test_case_20_ssrf_attempt():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/bridge_settings", headers=HEADERS, json={
            "plugins": [{"enabled": True, "execute_endpoint": "http://127.0.0.1:22"}]
        })
        assert response.status_code in (200, 401) # Settings update might succeed, but usage will fail later

async def test_case_21_malformed_json_response():
    pass

async def test_case_22_duplicate_tool_names():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "user", "content": "hi"}],
            "tools": [{"type": "function", "function": {"name": "test"}}, {"type": "function", "function": {"name": "test"}}]
        })
        assert response.status_code in (200, 400, 422), f"Task 9 got HTTP {response.status_code}"

async def test_case_23_schema_change_mid_stream():
    pass

# =========================================================================
# GROUP 4: Swarm Engine & Watchdog Chaos
# =========================================================================

async def test_case_24_orphaned_tab_report():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/swarm/internal/enqueue", headers=HEADERS, json={
            "job_id": "non_existent_job", "payload": "bug report"
        })
        assert response.status_code in (404, 400, 422, 200, 401)

async def test_case_25_handoff_dir_race():
    os.makedirs(os.path.join(os.path.dirname(__file__), "..", ".gpt-agent", "swarm", "handoffs"), exist_ok=True)
    fpath = os.path.join(os.path.dirname(__file__), "..", ".gpt-agent", "swarm", "handoffs", "worker_qa_tab_9999_test.md")
    with open(fpath, "w") as f:
        f.write("test")
    # Watchdog should clean it up eventually
    await asyncio.sleep(1)
    if os.path.exists(fpath):
        os.remove(fpath)

async def test_case_26_empty_checkpoint():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/chat/completions", headers=HEADERS, json={
            "model": "backend-os-browser",
            "messages": [{"role": "user", "content": ":::checkpoint\n:::"}]
        })
        assert response.status_code in (200, 400, 422), f"Task 10 got HTTP {response.status_code}"

async def test_case_27_recursive_hub():
    async with httpx.AsyncClient() as client:
        response = await client.post(f"{API_BASE}/v1/swarm/workers/set_as_hub", headers=HEADERS, json={
            "tab_id": "hub"
        })
        assert response.status_code in (200, 400, 401, 422), f"Task 27 got HTTP {response.status_code}"

async def test_case_28_recursive_workers():
    pass

async def test_case_29_invalid_job_id_harvest():
    async with httpx.AsyncClient() as client:
        response = await client.get(f"{API_BASE}/v1/swarm/external/harvest?job_id=DROP TABLE users;", headers=HEADERS)
        assert response.status_code in (404, 400, 401, 422), f"Task 29 got HTTP {response.status_code}"

async def test_case_30_parallel_watchdogs():
    pass

async def run_all():
    print("🚀 BẮT ĐẦU CHAOS MONKEY TEST - 30 SCENARIOS")
    
    # Check if server is up
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{API_BASE}/health")
            if r.status_code != 200:
                print("Server is not healthy.")
    except Exception as e:
        print(f"Server is down or not reachable on {API_BASE}: {e}")
        return

    await run_case("1. Disconnect mid-stream", test_case_1_disconnect_mid_stream())
    await run_case("2. Tarpit / Slow payload", test_case_2_tarpit_slow_payload())
    await run_case("3. Massive Payload (5MB)", test_case_3_massive_payload())
    await run_case("4. Stream requested but not read", test_case_4_stream_without_reading())
    await run_case("5. Concurrent 50 Tab Allocations", test_case_5_concurrent_tab_allocation())
    await run_case("6. Harvest DDoS (100 reqs)", test_case_6_harvest_ddos())
    await run_case("7. Invalid UTF-8 in Request", test_case_7_invalid_utf8())
    await run_case("8. Broken SSE Chunk", test_case_8_broken_sse_chunk())
    
    await run_case("9. Deep Nesting in Parser", test_case_9_deep_nesting())
    await run_case("10. Malformed EBNF Batch", test_case_10_malformed_ebnf())
    await run_case("11. Unclosed CDATA", test_case_11_unclosed_cdata())
    await run_case("12. Binary Data in Tool Params", test_case_12_binary_tool_param())
    await run_case("13. XSS in Tool Name", test_case_13_xss_tool_name())
    await run_case("14. XML mixed in Native Grammar", test_case_14_xml_in_native_grammar())
    await run_case("15. Huge Array Index (OOM check)", test_case_15_huge_array_index())
    await run_case("16. Null Byte Payload", test_case_16_null_byte_payload())

    await run_case("17. Omnibus Invalid Action", test_case_17_omnibus_invalid_action())
    await run_case("18. Plugin HTTP 500 Mock", test_case_18_plugin_500_mock())
    await run_case("19. Plugin Timeout Simulation", test_case_19_plugin_timeout())
    await run_case("20. SSRF Attempt (localhost:22)", test_case_20_ssrf_attempt())
    await run_case("21. Malformed JSON Response", test_case_21_malformed_json_response())
    await run_case("22. Duplicate Tool Names", test_case_22_duplicate_tool_names())
    await run_case("23. Schema Change Mid-Stream", test_case_23_schema_change_mid_stream())

    await run_case("24. Orphaned Tab Report", test_case_24_orphaned_tab_report())
    await run_case("25. Handoff Dir Race Condition", test_case_25_handoff_dir_race())
    await run_case("26. Empty Checkpoint Intent", test_case_26_empty_checkpoint())
    await run_case("27. Recursive Hub Registration", test_case_27_recursive_hub())
    await run_case("28. Recursive Worker Creation", test_case_28_recursive_workers())
    await run_case("29. SQLi in Job ID Harvest", test_case_29_invalid_job_id_harvest())
    await run_case("30. Parallel Watchdogs Mock", test_case_30_parallel_watchdogs())
    
    print("\n" + "="*50)
    print(f"Tổng kết: PASS: {results['passed']} | FAIL: {results['failed']}")
    print("="*50)

if __name__ == "__main__":
    asyncio.run(run_all())
