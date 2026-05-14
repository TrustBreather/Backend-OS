import sys
import os
import pathlib

# Add current dir to path
sys.path.append(os.getcwd())

def test_imports():
    print("Testing modular imports...")
    try:
        from app import app
        print("✅ app.py imported successfully.")
        
        # Check routes
        routes = [route.path for route in app.routes]
        required_routes = [
            "/v1/commands/run",
            "/v1/plan/execute",
            "/v1/public/files/{ticket}",
            "/v1/fs/list",
            "/v1/jobs/{job_id}",
            "/v1/ui/snapshot"
        ]
        
        for r in required_routes:
            found = any(r in rt for rt in routes)
            if found:
                print(f"✅ Route {r} is registered.")
            else:
                print(f"❌ Route {r} is MISSING!")
                
    except Exception as e:
        print(f"❌ Import failed: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    test_imports()
