import os
import sys
import pathlib
import secrets
import string
import re
import logging
from dotenv import load_dotenv

logger = logging.getLogger("config")

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

import auth_verifier


def safe_print(message: str):
    """Log a startup message via structured logger.
    Retained for backward compatibility with callers that expect safe_print.
    """
    # Replace platform-specific emoji for log compatibility
    if sys.platform == "win32":
        message = message.replace("⚠️", "[WARNING]")
        message = message.replace("✅", "[OK]")
        message = message.replace("❌", "[ERROR]")
        message = message.replace("🔒", "[SECURITY]")
    logger.info(message)


def get_base_dir() -> pathlib.Path:
    """Get base directory for storing logs and job data.

    - If running as exe: use exe directory (logs next to exe)
    - If running as script: use home directory
    - Falls back to home if exe directory is not writable
    """
    if getattr(sys, 'frozen', False):
        exe_dir = pathlib.Path(sys.executable).parent.resolve()
        base_dir = exe_dir / ".gpt-agent"
        try:
            base_dir.mkdir(parents=True, exist_ok=True)
            test_file = base_dir / ".test_write"
            test_file.write_text("test")
            test_file.unlink()
            return base_dir
        except (PermissionError, OSError):
            home = pathlib.Path(os.path.expanduser("~"))
            return home / ".gpt-agent"
    else:
        return pathlib.Path().cwd() / ".gpt-agent"


BASE_DIR = get_base_dir()
JOBS_DIR = BASE_DIR / "jobs"
OVERFLOW_DIR = BASE_DIR / "overflow_cache"
SWARM_STREAMS_DIR = BASE_DIR / "swarm" / "streams"

BASE_DIR.mkdir(parents=True, exist_ok=True)
JOBS_DIR.mkdir(parents=True, exist_ok=True)
OVERFLOW_DIR.mkdir(parents=True, exist_ok=True)
SWARM_STREAMS_DIR.mkdir(parents=True, exist_ok=True)

env_file = pathlib.Path.cwd() / ".env"
if not env_file.exists():
    env_file = BASE_DIR / ".env"

load_dotenv(dotenv_path=env_file)

DEFAULT_TOKEN = "dev-token-change-me"
LOCAL_TOKEN = os.environ.get("GPT_AGENT_TOKEN", None)

if LOCAL_TOKEN is None or LOCAL_TOKEN == DEFAULT_TOKEN:
    alphabet = string.ascii_letters + string.digits + "-_"
    LOCAL_TOKEN = ''.join(secrets.choice(alphabet) for _ in range(64))

    try:
        if not env_file.exists():
            env_file.write_text("", encoding='utf-8')

        content = env_file.read_text(encoding='utf-8', errors='ignore')
        if "GPT_AGENT_TOKEN=" not in content:
            if content and not content.endswith("\n"):
                content += "\n"
            content += f"GPT_AGENT_TOKEN={LOCAL_TOKEN}\n"
            content += "# (You can change this token in .env file to anything you want)\n"
        else:
            content = re.sub(r'GPT_AGENT_TOKEN=.*', f'GPT_AGENT_TOKEN={LOCAL_TOKEN}', content)
            if "# (You can change this token" not in content:
                content = content.replace(
                    f'GPT_AGENT_TOKEN={LOCAL_TOKEN}',
                    f'GPT_AGENT_TOKEN={LOCAL_TOKEN}\n# (You can change this token in .env file to anything you want)'
                )
            if not content.endswith("\n"):
                content += "\n"

        env_file.write_text(content, encoding='utf-8')

        load_dotenv(dotenv_path=env_file, override=True)
        LOCAL_TOKEN = os.environ.get("GPT_AGENT_TOKEN", LOCAL_TOKEN)

        # Log token generation — do NOT log token value
        logger.warning(
            "[SECURITY] Generated new random token and saved to %s (length=%d). "
            "Update ChatGPT Actions configuration with the new token.",
            env_file, len(LOCAL_TOKEN)
        )
    except Exception as e:  # noqa: BLE001 — broad catch intentional
        logger.warning(
            "[SECURITY] Using in-memory generated token (not saved to .env): %s. "
            "Set GPT_AGENT_TOKEN environment variable manually.",
            e
        )
else:
    # Token loaded from env — log presence only, never the value
    logger.info(
        "[OK] SECURITY: Token loaded from .env (length=%d)",
        len(LOCAL_TOKEN)
    )

# Synchronize session token with obfuscated auth module
auth_verifier.set_session_token(LOCAL_TOKEN)

# Final confirmation — masked, never full token
masked_token_log = LOCAL_TOKEN[:4] + "***" + LOCAL_TOKEN[-4:] if len(LOCAL_TOKEN) > 8 else "***"
logger.info("SERVER TOKEN LOADED: %s (length=%d)", masked_token_log, len(LOCAL_TOKEN))
