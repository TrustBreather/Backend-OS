import httpx
from typing import Any, Dict
from core.config import LOCAL_TOKEN

# Hardcode or load from config, assuming device_service runs on 32101
DEVICE_SERVICE_URL = "http://127.0.0.1:32101"

class DeviceServiceClient:
    def __init__(self):
        self.base_url = DEVICE_SERVICE_URL
        self.headers = {"Authorization": f"Bearer {LOCAL_TOKEN}"}
        # In a real app, use AsyncClient properly, but for simplicity here we just create it per request or use sync

    async def forward_request(self, method: str, path: str, json_data: dict = None, params: dict = None) -> dict:
        async with httpx.AsyncClient() as client:
            url = f"{self.base_url}{path}"
            response = await client.request(
                method, 
                url, 
                json=json_data, 
                params=params, 
                headers=self.headers,
                timeout=30.0
            )
            response.raise_for_status()
            return response.json()

device_client = DeviceServiceClient()
