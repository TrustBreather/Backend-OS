"""Isolated public /v1/chat/completions fixture with real BackendOS routers."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

from fastapi import FastAPI
from fastapi.responses import JSONResponse

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bridge_core.settings_manager as settings_manager
import jobs.manager as jobs_manager
import openai_bridge
import swarm.endpoints as swarm_endpoints
import swarm_engine as swarm_engine_module
from api.deps import auth_dep as original_auth_dep
from jobs.manager import stream_log_path


def build_app(state_dir: pathlib.Path) -> tuple[FastAPI, object]:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "streams").mkdir(parents=True, exist_ok=True)

    os.environ["GPT_AGENT_TOKEN"] = "public-fixture-token"
    settings_file = state_dir / "bridge_settings.json"
    settings_file.write_text(
        json.dumps({
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
            "preferred_provider": "gemini",
            "auto_provision_on_missing": False,
            "backend_system_prompt_enabled": False,
            "native_context_compaction_enabled": False,
            "qa_daemon_enabled": False,
        }),
        encoding="utf-8",
    )
    settings_manager.BRIDGE_SETTINGS_FILE = str(settings_file)
    swarm_engine_module.get_swarm_persistence_path = lambda: state_dir / "swarm_state.json"
    jobs_manager.SWARM_STREAMS_DIR = state_dir / "streams"

    engine = swarm_engine_module.SwarmEngine()
    swarm_engine_module.swarm_engine = engine
    swarm_endpoints.auth_dep = lambda *_args, **_kwargs: True

    app = FastAPI(title="BackendOS isolated public chat fixture")
    app.dependency_overrides[original_auth_dep] = lambda: True
    app.include_router(openai_bridge.router)
    app.include_router(swarm_endpoints.router)

    @app.get("/fixture/stream/{task_id}")
    async def fixture_stream(task_id: str):
        path = stream_log_path(task_id)
        if not path.exists():
            return JSONResponse({"events": []})
        events = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
                events.append({
                    "kind": event.get("kind"),
                    "text_length": len(str(event.get("text") or "")),
                    "delta_length": len(str(event.get("delta") or "")),
                })
            except json.JSONDecodeError:
                continue
        return JSONResponse({"events": events})

    return app, engine


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state-dir", type=pathlib.Path, required=True)
    args = parser.parse_args()

    import uvicorn

    app, _engine = build_app(args.state_dir)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
