from __future__ import annotations

import os

from fastapi import Header, HTTPException


def auth_dep(authorization: str | None = Header(default=None)) -> bool:
    """Small bearer-token auth dependency for standalone development.

    The parent kernel has a larger auth layer. The standalone UI engine keeps a
    local equivalent so REST/MCP endpoints can run without importing the kernel.
    """

    expected = os.getenv("GPT_AGENT_TOKEN", "dev-token-change-me")
    if not expected:
        return True
    prefix = "Bearer "
    if not authorization or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization[len(prefix):]
    if token != expected:
        raise HTTPException(status_code=403, detail="Invalid bearer token")
    return True
