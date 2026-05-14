from __future__ import annotations
import os
import sys
import json
import uuid
import time
import pathlib
import subprocess
import logging
import threading
from typing import Optional, List, Dict, Any, Tuple
from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

# Modular Routers
from api.routers import (
    devices, fs, term, artifacts, ui, jobs, commands,
    catalog, actions, playbooks, verbs, system, public
)
import openai_bridge
import swarm
import mcp_sse_router

# Integrity & Auth
import auth_verifier
from api.deps import auth_dep

app = FastAPI(title="Swarm Engine Modular")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register Routers
app.include_router(openai_bridge.router)
app.include_router(swarm.router)
app.include_router(devices.router)
app.include_router(public.router)
app.include_router(fs.router)
app.include_router(term.router)
app.include_router(artifacts.router)
app.include_router(ui.router)
app.include_router(jobs.router)
app.include_router(commands.router)
app.include_router(catalog.router)
app.include_router(actions.router)
app.include_router(playbooks.router)
app.include_router(verbs.router)
app.include_router(system.router)
app.include_router(mcp_sse_router.router)

# Startup Events
@app.on_event("startup")
async def verify_integrity():
    try:
        key = auth_verifier.get_license_key()
        if not key or not auth_verifier.verify_license_key(key):
            sys.exit(1)
    except Exception:
        sys.exit(1)

@app.on_event("startup")
async def setup_env():
    # Token generation logic preserved
    env_file = pathlib.Path(".env")
    load_dotenv(dotenv_path=env_file)
    if not os.getenv("GPT_AGENT_TOKEN"):
        import secrets
        token = secrets.token_urlsafe(48)
        with open(env_file, "a") as f:
            f.write(f"\nGPT_AGENT_TOKEN={token}\n")

# Health Check
@app.get("/health")
async def health():
    return {"status": "OK"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "3210")))
