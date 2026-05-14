#!/usr/bin/env python3
"""
Sync openapi.yaml from root to dist/
Ensures dist/openapi.yaml is always in sync with root openapi.yaml
Preserves ngrok URL from dist if it's newer than root
"""
import pathlib
import re
import sys
from typing import Optional

ROOT_DIR = pathlib.Path(__file__).parent
ROOT_OPENAPI = ROOT_DIR / "openapi.yaml"
DIST_OPENAPI = ROOT_DIR / "dist" / "openapi.yaml"


def get_ngrok_url(openapi_path: pathlib.Path) -> Optional[str]:
    """Extract ngrok URL from openapi.yaml"""
    try:
        content = openapi_path.read_text(encoding='utf-8')
        # Match: "  - url: https://..."
        pattern = r'(\s+-\s+url:\s+)(https?://[^\s\n#]+)'
        match = re.search(pattern, content)
        if match:
            return match.group(2)
    except:
        pass
    return None


def get_version(openapi_path: pathlib.Path) -> Optional[str]:
    """Extract version from openapi.yaml"""
    try:
        content = openapi_path.read_text(encoding='utf-8')
        # Match: "  version: ..."
        pattern = r'^\s+version:\s+(.+)$'
        match = re.search(pattern, content, re.MULTILINE)
        if match:
            return match.group(1).strip().strip('"').strip("'")
    except:
        pass
    return None


def sync_openapi(preserve_dist_url: bool = True) -> bool:
    """Sync root openapi.yaml to dist/, optionally preserving dist ngrok URL"""
    if not ROOT_OPENAPI.exists():
        print(f"ERROR: {ROOT_OPENAPI} not found")
        return False
    
    # Read root openapi.yaml
    root_content = ROOT_OPENAPI.read_text(encoding='utf-8')
    root_version = get_version(ROOT_OPENAPI)
    
    # Check if dist exists and has newer ngrok URL
    dist_ngrok_url = None
    if DIST_OPENAPI.exists() and preserve_dist_url:
        dist_ngrok_url = get_ngrok_url(DIST_OPENAPI)
        root_ngrok_url = get_ngrok_url(ROOT_OPENAPI)
        
        # If dist has URL and root doesn't, preserve dist URL
        if dist_ngrok_url and not root_ngrok_url:
            print(f"[INFO] Preserving ngrok URL from dist: {dist_ngrok_url}")
            # Replace root URL (if any) with dist URL
            pattern = r'(\s+-\s+url:\s+)(https?://[^\s\n#]+)'
            root_content = re.sub(pattern, rf'\1{dist_ngrok_url}', root_content)
    
    # Ensure dist directory exists
    DIST_OPENAPI.parent.mkdir(parents=True, exist_ok=True)
    
    # Write to dist
    DIST_OPENAPI.write_text(root_content, encoding='utf-8')
    
    # Verify sync
    dist_version = get_version(DIST_OPENAPI)
    
    if root_version == dist_version:
        print(f"[OK] Synced openapi.yaml: {root_version}")
        print(f"   Root: {ROOT_OPENAPI}")
        print(f"   Dist: {DIST_OPENAPI}")
        return True
    else:
        print(f"[FAIL] Version mismatch after sync:")
        print(f"   Root: {root_version}")
        print(f"   Dist: {dist_version}")
        return False


def main():
    """Main entry point"""
    import argparse
    
    parser = argparse.ArgumentParser(description="Sync openapi.yaml from root to dist/")
    parser.add_argument(
        "--no-preserve-url",
        action="store_true",
        help="Don't preserve ngrok URL from dist (default: preserve if dist has URL)"
    )
    
    args = parser.parse_args()
    
    success = sync_openapi(preserve_dist_url=not args.no_preserve_url)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()

