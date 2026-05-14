#!/usr/bin/env python3
"""
Auto-update ngrok URL in openapi.yaml from ngrok API.

Usage:
    python update_ngrok_url.py

This script:
1. Queries ngrok API at http://127.0.0.1:4040/api/tunnels
2. Extracts the public HTTPS URL
3. Updates openapi.yaml servers.url

Requirements:
    - ngrok running on default port 4040
    - requests library: pip install requests
"""

import json
import re
import sys
from pathlib import Path

try:
    import requests
except ImportError:
    print("ERROR: requests library not found. Install with: pip install requests")
    sys.exit(1)

NGROK_API = "http://127.0.0.1:4040/api/tunnels"

def get_openapi_path() -> Path:
    """Get path to openapi.yaml (handles frozen mode)"""
    if getattr(sys, 'frozen', False):
        # Running as exe - use exe directory
        return Path(sys.executable).parent / "openapi.yaml"
    else:
        # Running as script - use script directory
        return Path(__file__).parent / "openapi.yaml"

OPENAPI_FILE = get_openapi_path()


def get_ngrok_url():
    """Get public HTTPS URL from ngrok API."""
    try:
        resp = requests.get(NGROK_API, timeout=2)
        resp.raise_for_status()
        data = resp.json()
        
        # Find HTTPS tunnel
        for tunnel in data.get("tunnels", []):
            if tunnel.get("proto") == "https":
                return tunnel.get("public_url")
        
        # Fallback: any tunnel
        if data.get("tunnels"):
            return data["tunnels"][0].get("public_url")
        
        raise ValueError("No tunnels found")
    except requests.exceptions.RequestException as e:
        print(f"ERROR: Cannot connect to ngrok API at {NGROK_API}")
        print(f"       Make sure ngrok is running: ngrok http 3210")
        sys.exit(1)
    except Exception as e:
        print(f"ERROR: Failed to get ngrok URL: {e}")
        sys.exit(1)


def update_openapi(url: str):
    """Update openapi.yaml with new ngrok URL."""
    if not OPENAPI_FILE.exists():
        print(f"ERROR: {OPENAPI_FILE} not found")
        sys.exit(1)
    
    content = OPENAPI_FILE.read_text(encoding="utf-8")
    
    # Match: "  - url: <old_url>"
    pattern = r'(\s+-\s+url:\s+)(https?://[^\s]+)'
    replacement = rf'\1{url}'
    
    new_content = re.sub(pattern, replacement, content)
    
    if new_content == content:
        print(f"WARNING: No URL found to replace in {OPENAPI_FILE}")
        return False
    
    OPENAPI_FILE.write_text(new_content, encoding="utf-8")
    print(f"✓ Updated {OPENAPI_FILE}")
    print(f"  New URL: {url}")
    return True


def main():
    print("Fetching ngrok URL...")
    url = get_ngrok_url()
    
    if not url:
        print("ERROR: No ngrok URL found")
        sys.exit(1)
    
    print(f"Found ngrok URL: {url}")
    print(f"Updating {OPENAPI_FILE}...")
    
    if update_openapi(url):
        print("\n✓ Success! Remember to re-import openapi.yaml in ChatGPT Actions.")
    else:
        print("\n✗ Failed to update file")
        sys.exit(1)


if __name__ == "__main__":
    main()

