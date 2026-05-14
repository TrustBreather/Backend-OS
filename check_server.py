#!/usr/bin/env python3
"""Quick script to check if server is running"""
import requests
import sys

ports = [8000, 8001, 8080, 3000, 5000]
base_urls = ["http://localhost", "http://127.0.0.1"]

print("Checking for FastAPI server...\n")

for base in base_urls:
    for port in ports:
        url = f"{base}:{port}"
        try:
            # Try health endpoint
            resp = requests.get(f"{url}/health", timeout=1)
            if resp.status_code == 200:
                print(f"✅ Server found at: {url}")
                print(f"   Health check: OK")
                sys.exit(0)
        except:
            pass
        
        # Try root
        try:
            resp = requests.get(f"{url}/", timeout=1)
            if resp.status_code in [200, 404]:
                print(f"✅ Server responding at: {url}")
                print(f"   Status: {resp.status_code}")
                sys.exit(0)
        except:
            pass

print("❌ No server found on common ports (8000, 8001, 8080, 3000, 5000)")
print("\nPlease start the server with:")
print("  uvicorn app:app --host 0.0.0.0 --port 8000")
sys.exit(1)
