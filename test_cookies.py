import httpx
import asyncio

async def main():
    async with httpx.AsyncClient() as client:
        res = await client.post('http://127.0.0.1:3210/v1/bridge_settings/deepseek_cookies', json={"cookies": []})
        print(f"Status: {res.status_code}")
        print(f"Body: {res.text}")

asyncio.run(main())
