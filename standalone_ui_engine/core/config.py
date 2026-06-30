from __future__ import annotations

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("UI_ENGINE_DATA_DIR", str(BASE_DIR / ".standalone_data")))
JOBS_DIR = DATA_DIR / "jobs"
SWARM_STREAMS_DIR = DATA_DIR / "streams"

JOBS_DIR.mkdir(parents=True, exist_ok=True)
SWARM_STREAMS_DIR.mkdir(parents=True, exist_ok=True)
