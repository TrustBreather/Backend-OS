import json
from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from bridge_core.auth import verify_bridge_auth
from bridge_core.settings_manager import get_bridge_settings
from bridge_core.pipeline.context import PipelineContext
from bridge_core.profile_routing import request_route_selector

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
            
        header_profile_id, requested_provider = request_route_selector(request)
        auth_profile_id = getattr(
            getattr(request, "state", None),
            "backendos_profile_id",
            None,
        )
        if auth_profile_id and header_profile_id and auth_profile_id != header_profile_id:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "profile_token_route_conflict",
                    "message": "The profile API key does not match X-BackendOS-Profile-ID.",
                    "token_profile_id": auth_profile_id,
                    "header_profile_id": header_profile_id,
                },
            )
        requested_profile_id = header_profile_id or auth_profile_id
        ctx = PipelineContext(
            request=request,
            body=body,
            messages=body.get("messages", []),
            stream=body.get("stream", False),
            model=body.get("model", "backend-os-browser"),
            requested_profile_id=requested_profile_id,
            requested_provider=requested_provider,
        )
        
        tools = body.get("tools", [])
        if not isinstance(tools, list):
            tools = []
        ctx.tools = tools.copy()
        ctx.provider_tools = tools.copy()
        
        ctx.bridge_settings = get_bridge_settings()
        
        return ctx
