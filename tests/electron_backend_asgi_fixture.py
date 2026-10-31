"""Isolated HTTP fixture using the real BackendOS Swarm endpoints.

This deliberately does not import app.py or run the production lifespan/license
path. It uses the actual swarm router, Pydantic request models, SwarmEngine,
stream append ordering, terminal fence and complete_stream_task implementation
with a temporary persistence/stream directory.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import threading
import time
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import jobs.manager as jobs_manager
import swarm.endpoints as swarm_endpoints
import swarm_engine as swarm_engine_module
from api.deps import auth_dep as original_auth_dep
from jobs.manager import stream_log_path


def build_app(state_dir: pathlib.Path) -> tuple[FastAPI, Any, dict[str, dict[str, Any]]]:
    state_dir.mkdir(parents=True, exist_ok=True)
    streams_dir = state_dir / "streams"
    streams_dir.mkdir(parents=True, exist_ok=True)

    # Redirect only this fixture's imported persistence owners. The production
    # workspace .gpt-agent state and stream directory are never touched.
    swarm_engine_module.get_swarm_persistence_path = lambda: state_dir / "swarm_state.json"
    jobs_manager.SWARM_STREAMS_DIR = streams_dir
    engine = swarm_engine_module.SwarmEngine()
    swarm_engine_module.swarm_engine = engine

    # The fixture's purpose is endpoint/task/stream behavior, not auth/license.
    # Override both direct calls inside endpoints and FastAPI dependency calls.
    swarm_endpoints.auth_dep = lambda *_args, **_kwargs: True

    tasks: dict[str, dict[str, Any]] = {
        "fixture-gemini-task": {
            "tab_id": 910001,
            "provider": "gemini",
            "prompt": "fixture Gemini prompt",
            "mission_id": "fixture:gemini",
            "queued": False,
        },
        "fixture-deepseek-task": {
            "tab_id": 910002,
            "provider": "deepseek",
            "prompt": "fixture DeepSeek prompt",
            "mission_id": "fixture:deepseek",
            "queued": False,
        },
    }

    app = FastAPI(title="BackendOS isolated Electron endpoint fixture")
    app.dependency_overrides[original_auth_dep] = lambda: True
    app.include_router(swarm_endpoints.router)

    @app.get("/fixture/status")
    async def fixture_status():
        result = {}
        for task_id, metadata in tasks.items():
            path = stream_log_path(task_id)
            events = []
            if path.exists():
                for line in path.read_text(encoding="utf-8").splitlines():
                    try:
                        event = json.loads(line)
                        events.append({
                            "kind": event.get("kind"),
                            "text_length": len(str(event.get("text") or "")),
                            "delta_length": len(str(event.get("delta") or "")),
                            "stream_id": event.get("stream_id"),
                        })
                    except json.JSONDecodeError:
                        continue
            result[task_id] = {
                "provider": metadata["provider"],
                "events": events,
                "complete": any(event.get("kind") == "done" for event in events),
            }
        return JSONResponse(result)

    def queue_registered_tasks() -> None:
        while True:
            with engine.lock:
                for task_id, metadata in tasks.items():
                    tab_id = metadata["tab_id"]
                    tab = engine.tabs.get(tab_id)
                    if not tab or metadata["queued"]:
                        continue
                    engine._queue_injection_no_lock(
                        tab_id=tab_id,
                        prompt=metadata["prompt"],
                        mission_id=metadata["mission_id"],
                        step_id="electron_fixture",
                        task_id=task_id,
                        submit_enabled=False,
                    )
                    metadata["queued"] = True
                if all(metadata["queued"] for metadata in tasks.values()):
                    engine.save_state()
                    return
            time.sleep(0.05)

    threading.Thread(target=queue_registered_tasks, daemon=True).start()
    return app, engine, tasks


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state-dir", type=pathlib.Path, required=True)
    args = parser.parse_args()

    import uvicorn

    app, _engine, _tasks = build_app(args.state_dir)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
