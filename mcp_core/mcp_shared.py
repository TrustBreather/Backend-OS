import asyncio
import json
import os
import pathlib
import time
from typing import Any, Dict, List, Optional
import logging

logger = logging.getLogger('mcp_sse_router')

from api.models import Policy
from jobs import job_dir, append_event

_default_job_ensured = False

os_heavy_semaphore = asyncio.Semaphore(20)

def _read_resource(uri: str) -> List[Dict[str, Any]]:
    contents = []
    if uri and uri.startswith("file://"):
        try:
            import mimetypes
            path = uri[len("file://"):]
            mime_type, _ = mimetypes.guess_type(path)
            mime_type = mime_type or "application/octet-stream"
            with open(path, "rb") as f:
                data = f.read()
                try:
                    text_data = data.decode("utf-8")
                    contents.append({"uri": uri, "mimeType": "text/plain", "text": text_data})
                except UnicodeDecodeError:
                    import base64
                    b64_data = base64.b64encode(data).decode("utf-8")
                    contents.append({"uri": uri, "mimeType": mime_type, "blob": b64_data})
        except Exception as e:
            logger.warning(f"[MCP] Failed to read resource {uri}: {e}")
    return contents

def ensure_default_job() -> None:
    """
    Ensure the persistent 'mcp_default_session' context exists.
    Acts as a smart default for agents connecting without explicit job tracking.
    """
    global _default_job_ensured
    if _default_job_ensured:
        return
    jid = "mcp_default_session"
    jd = job_dir(jid)
    if not jd.exists():
        try:
            jd.mkdir(parents=True, exist_ok=True)
            
            # Read custom workspace from environment
            mcp_ws_env = os.getenv("MCP_WORKSPACE")
            if mcp_ws_env:
                if mcp_ws_env == ".":
                    ws = pathlib.Path.cwd()
                else:
                    ws = pathlib.Path(mcp_ws_env).resolve()
            else:
                ws_root = pathlib.Path(os.path.expanduser("~")) / "agent_ws"
                ws_root.mkdir(parents=True, exist_ok=True)
                ws = ws_root / jid
                ws.mkdir(parents=True, exist_ok=True)
                
            # Check if path escape is allowed
            allow_escape = os.getenv("MCP_ALLOW_PATH_ESCAPE", "false").lower() == "true"
            policy_dump = Policy().model_dump()
            if allow_escape:
                policy_dump["workspace_jail"] = False
                
            meta = {
                "job_id": jid,
                "goal": "Persistent MCP default session for agent interactions",
                "workspace_path": str(ws),
                "policy": policy_dump,
                "status": "OK",
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            (jd / "job.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            append_event(
                jid,
                {
                    "level": "info",
                    "type": "job_created",
                    "workspace": str(ws),
                    "goal": meta["goal"],
                },
            )
            logger.info(f"[MCP] Initialized default job context at {ws} (Jail: {not allow_escape})")
            _default_job_ensured = True
        except Exception as e:
            logger.warning(f"[MCP] Failed to initialize default job context: {e}")
            _default_job_ensured = True


