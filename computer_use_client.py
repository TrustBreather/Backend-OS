import httpx
from fastapi import APIRouter, Request, Response
import os

router = APIRouter(tags=["UI Automation Proxy"])

async def proxy_request(request: Request, full_path: str):
    base_url = os.getenv('COMPUTER_USE_SERVICE_URL', 'http://localhost:32101')
    target_url = f"{base_url}{full_path}"
    
    headers = dict(request.headers)
    headers.pop("host", None)
    
    body = await request.body()
    
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.request(
            method=request.method,
            url=target_url,
            headers=headers,
            content=body,
            params=request.query_params
        )
    return Response(content=resp.content, status_code=resp.status_code, headers=dict(resp.headers))

@router.api_route("/v1/ui/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_ui(path: str, request: Request):
    return await proxy_request(request, f"/v1/ui/{path}")

@router.api_route("/v1/term/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_term(path: str, request: Request):
    return await proxy_request(request, f"/v1/term/{path}")

@router.api_route("/v1/screenshot/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_screenshot(path: str, request: Request):
    return await proxy_request(request, f"/v1/screenshot/{path}")
