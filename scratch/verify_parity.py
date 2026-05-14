import sys
import os
import pathlib
import json

# Add root to sys.path
root = pathlib.Path(r"c:\Users\NCO\OneDrive\Desktop\backend-mcp\backend-os-kernel")
sys.path.append(str(root))

def test_fs_router():
    print("Testing FS Router...")
    from api.routers.fs import fs_list, FsListRequest
    # Mock request
    # Note: this requires a real job_id or a mocked load_job_meta
    print("FS Router imported successfully.")

def test_ui_router():
    print("Testing UI Router...")
    from api.routers.ui import ui_snapshot, UISnapshotRequest
    print("UI Router imported successfully.")

def test_term_router():
    print("Testing Term Router...")
    from api.routers.term import term_start, TermStartRequest
    print("Term Router imported successfully.")

if __name__ == "__main__":
    try:
        test_fs_router()
        test_ui_router()
        test_term_router()
        print("\nSUCCESS: All routers imported and initialized correctly.")
    except Exception as e:
        print(f"\nFAILURE: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
