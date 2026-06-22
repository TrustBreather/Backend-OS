import os
import json
import time
import uuid
import logging
from typing import Any, Dict
from datetime import datetime

logger = logging.getLogger(__name__)

REPLAY_DIR = os.environ.get("UI_COMPUTER_USE_REPLAY_DIR", "logs/replays")

class ReplayLogger:
    """
    Logs P1 UI Computer Use actions for replay and debugging.
    Generates a session JSON file containing an array of steps.
    """
    _session_id: str = None
    _log_path: str = None
    _steps: list = []

    @classmethod
    def _init_session(cls):
        if cls._session_id is None:
            os.makedirs(REPLAY_DIR, exist_ok=True)
            cls._session_id = datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{uuid.uuid4().hex[:6]}"
            cls._log_path = os.path.join(REPLAY_DIR, f"replay_{cls._session_id}.json")
            cls._steps = []

    @classmethod
    def log_step(cls, action_type: str, request: Any, response: Any = None, error: str = None):
        cls._init_session()
        
        # Convert Pydantic models to dict if possible (prefer model_dump for Pydantic v2)
        def to_dict(obj):
            if hasattr(obj, "model_dump"):
                return obj.model_dump()
            if hasattr(obj, "dict"):
                return obj.dict()
            return str(obj)

        step_data = {
            "timestamp": datetime.now().isoformat(),
            "action_type": action_type,
            "request": to_dict(request) if request else None,
        }

        if response:
            step_data["response"] = to_dict(response)
        if error:
            step_data["error"] = error

        cls._steps.append(step_data)
        
        try:
            with open(cls._log_path, "w", encoding="utf-8") as f:
                json.dump({"session_id": cls._session_id, "steps": cls._steps}, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"Failed to write replay log: {e}")

