"""
Script để chạy Local GPT Agent server.
"""

import uvicorn
import os
from dotenv import load_dotenv
from bridge_core.console_ribbon import (
    build_uvicorn_log_config,
    print_live_log_ribbon,
    print_runtime_info,
    print_section_banner,
)

# Load .env file
load_dotenv()

if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "3210"))
    
    print_section_banner("Starting Backend OS Server")
    print_runtime_info("SERVER", f"http://{host}:{port}")
    print_runtime_info("API DOCS", f"http://{host}:{port}/docs")
    print_runtime_info("HEALTH", f"http://{host}:{port}/health")
    print("\nPress Ctrl+C to stop the server\n")
    print_live_log_ribbon()
    
    # Reload setting: False for production/ngrok, True for development
    # Set RELOAD=true in .env to enable reload
    reload_enabled = os.getenv("RELOAD", "false").lower() == "true"
    
    uvicorn.run(
        "app:app",
        host=host,
        port=port,
        reload=reload_enabled,  # Disabled by default for stability with ngrok
        log_level="info",
        log_config=build_uvicorn_log_config(),
    )

