import httpx
import asyncio

async def test_bridge():
    url = "http://127.0.0.1:3210/v1/chat/completions"
    
    # Mock OpenClaw Payload with Text + Image Data
    payload = {
        "model": "swarm-local/backend-os-browser",
        "stream": False,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "What is in this image?"
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
                        }
                    }
                ]
            }
        ]
    }
    
    # Needs auth now if auth_dep is enforced, but currently it's open
    async with httpx.AsyncClient() as client:
        print("Sending Mock Image Payload to OpenAI Bridge...")
        response = await client.post(url, json=payload, timeout=30)
        print(f"Status Code: {response.status_code}")
        try:
            print("Response:", response.json())
        except Exception as e:
            print("Response text:", response.text)

if __name__ == "__main__":
    asyncio.run(test_bridge())
