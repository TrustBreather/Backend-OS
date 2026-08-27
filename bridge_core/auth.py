import os
from typing import Optional
from fastapi import Request
from fastapi.responses import JSONResponse

def get_base_url(req_port: int) -> str:
    # Always loopback to the same app (which is running on req_port)
    return f"http://127.0.0.1:{req_port}/v1"

def get_app_token() -> str:
    # Retrieve the token exported by app.py
    return os.environ.get("GPT_AGENT_TOKEN", "")

def verify_bridge_auth(request: Request) -> Optional[JSONResponse]:
    """Verify incoming token matching the backend token, returning OpenAI error format if failed"""
    token = get_app_token()
    authorization = request.headers.get("authorization")
    
    if not token:
        return JSONResponse(status_code=401, content={"error": {"message": "GPT_AGENT_TOKEN not configured on server", "type": "invalid_request_error", "code": "missing_token"}})
    if not authorization or not authorization.startswith("Bearer "):
        return JSONResponse(status_code=401, content={"error": {"message": "Missing or invalid Authorization header", "type": "invalid_request_error", "code": "invalid_auth"}})
    if authorization[7:].strip() != token:
        return JSONResponse(status_code=401, content={"error": {"message": "Invalid API key provided", "type": "invalid_request_error", "code": "invalid_api_key"}})
    return None
