import sys
import os

# Add current directory to path
sys.path.append(os.getcwd())

print("Attempting to import app...")
try:
    from app import app
    print("SUCCESS: app imported successfully without circular dependencies.")
    
    print("Checking routers...")
    routes = sorted(list(set([route.path for route in app.routes])))
    print(f"Total unique routes registered: {len(routes)}")
    
    checks = {
        "MCP SSE": "/mcp/sse",
        "GPT Actions": "/v1/actions/ingest_files",
        "Job Creation": "/v1/jobs",
        "System Recover": "/v1/system/recover",
        "OpenAI Bridge Chat": "/v1/chat/completions",
        "Terminal Start": "/v1/term/start",
        "Swarm Ping": "/v1/swarm/ping"
    }
    
    all_pass = True
    for name, path in checks.items():
        if path in routes:
            print(f"[PASS] {name} router registered ({path}).")
        else:
            print(f"[FAIL] {name} router NOT found ({path}).")
            all_pass = False
            
    if not all_pass:
        print("\nRegistered routes for debugging:")
        for r in routes:
            print(f"  - {r}")
        print("\nINTEGRITY FAILED: Some critical routers are missing.")
        sys.exit(1)
    else:
        print("\nINTEGRITY VERIFIED: All critical modular routers are correctly linked.")
        
except Exception as e:
    print(f"FAILED: Import error: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)
