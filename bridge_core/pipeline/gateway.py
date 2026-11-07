import json
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from bridge_core.auth import verify_bridge_auth
from bridge_core.settings_manager import get_bridge_settings
from bridge_core.pipeline.context import PipelineContext

class GatewayPipeline:
    @staticmethod
    async def authenticate_and_parse(request: Request) -> PipelineContext:
        auth_err = verify_bridge_auth(request)
        if auth_err:
            raise HTTPException(status_code=401, detail="Unauthorized")
            
        try:
            body = await request.json()
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {str(e)}")
            
        ctx = PipelineContext(
            request=request,
            body=body,
            messages=body.get("messages", []),
            stream=body.get("stream", False),
            model=body.get("model", "backend-os-browser")
        )
        
        tools = body.get("tools", [])
        if not isinstance(tools, list):
            tools = []
        ctx.tools = tools.copy()
        ctx.provider_tools = tools.copy()
        
        ctx.bridge_settings = get_bridge_settings()
        
        return ctx
