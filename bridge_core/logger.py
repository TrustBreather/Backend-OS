import logging
import os
from datetime import datetime

# Initialize log lifecycle: Overwrite log file on startup if configured via .env
if os.environ.get("BRIDGE_LOG_NEW_ON_START", "false").lower() == "true":
    try:
        with open("bridge_debug.log", "w", encoding="utf-8") as f:
            f.write(f"--- New Log Lifecycle Started at {datetime.now().isoformat()} ---\n")
    except Exception:
        pass

logger = logging.getLogger("openai_bridge")
logger.setLevel(logging.INFO)
file_handler = logging.FileHandler("bridge_debug.log", encoding="utf-8")
file_handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"))
logger.addHandler(file_handler)

def log_to_file(message: str):
    if message.startswith("[Bridge][DEBUG]"):
        message = f"\033[93m{message}\033[0m" 
    elif message.startswith("[Bridge]"):
        message = f"\033[92m{message}\033[0m"
    elif message.startswith("[Repair]"):
        message = f"\033[96m{message}\033[0m"
    
    logger.info(message)
