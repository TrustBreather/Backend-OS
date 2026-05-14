"""
Script để chạy Local GPT Agent server.
"""

import uvicorn
import os
from dotenv import load_dotenv

# Load .env file
load_dotenv()

if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "3210"))
    
    print(f"Starting Local GPT Agent server on http://{host}:{port}")
    print(f"API docs: http://{host}:{port}/docs")
    print(f"Health check: http://{host}:{port}/health")
    print("\nPress Ctrl+C to stop the server\n")
    
    # Reload setting: False for production/ngrok, True for development
    # Set RELOAD=true in .env to enable reload
    reload_enabled = os.getenv("RELOAD", "false").lower() == "true"
    
    uvicorn.run(
        "app:app",
        host=host,
        port=port,
        reload=reload_enabled,  # Disabled by default for stability with ngrok
        log_level="info"
    )

