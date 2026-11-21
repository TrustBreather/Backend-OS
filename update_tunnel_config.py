#!/usr/bin/env python3
"""
Update the customer-facing client API document when a public tunnel starts.

The internal kernel OpenAPI documents are not part of the customer bundle.
"""
import json
import os
import re
import sys
import time
import pathlib
from pathlib import Path

try:
    import requests
except ImportError:
    print("ERROR: requests library not found. Install with: pip install requests")
    sys.exit(1)

NGROK_API = "http://127.0.0.1:4040/api/tunnels"
POLL_INTERVAL = 5  # Check every 5 seconds
MAX_RETRIES = 12  # Try for 1 minute (12 * 5s)

def get_setup_dir() -> Path:
    """Get the setup directory containing the public client API document."""
    if getattr(sys, 'frozen', False):
        # Running as exe - use exe directory
        return Path(sys.executable).parent.resolve()
    else:
        # Running as script - try to find the public client spec in the script
        # directory first.
        # FIX: Use script directory instead of cwd (cwd can be System32 for service)
        script_dir = Path(__file__).parent.resolve()
        if (script_dir / "client-openapi.yaml").exists():
            return script_dir
        
        # Fallback: try current working directory (for batch files in same dir)
        cwd = Path.cwd().resolve()
        if (cwd / "client-openapi.yaml").exists():
            return cwd
        
        # Fallback: use script directory
        return Path(__file__).parent.resolve()

def get_ngrok_url():
    """Get public HTTPS URL from ngrok API."""
    try:
        resp = requests.get(NGROK_API, timeout=2)
        resp.raise_for_status()
        data = resp.json()
        
        # Valid ngrok URL pattern to prevent injection
        valid_pattern = re.compile(r'^https?://[a-zA-Z0-9.-]+\.ngrok(-free)?\.(app|dev)$')
        
        # Find HTTPS tunnel
        for tunnel in data.get("tunnels", []):
            if tunnel.get("proto") == "https":
                url = tunnel.get("public_url")
                if url and valid_pattern.match(url):
                    return url
        
        # Fallback: any tunnel
        if data.get("tunnels"):
            url = data["tunnels"][0].get("public_url")
            if url and valid_pattern.match(url):
                return url
        
        return None
    except requests.exceptions.RequestException:
        return None
    except Exception:
        return None


def update_oauth_env(
    url: str,
    setup_dir: Path,
    *,
    update_public_url: bool = True,
    tunnel_provider: str | None = None,
) -> bool:
    """Persist the current public origin and enable MCP OAuth idempotently.

    The write is atomic so a running backend that reloads these two settings
    never observes a partially-written ``.env`` file.  Existing secrets and
    unrelated settings are preserved byte-for-byte apart from normalizing the
    final newline.
    """
    env_path = setup_dir / ".env"
    try:
        content = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        lines = content.splitlines()

        updates = {"ENABLE_MCP_OAUTH": "1"}
        if update_public_url:
            updates["MCP_OAUTH_PUBLIC_BASE_URL"] = url.rstrip("/")
        if tunnel_provider is not None:
            normalized_provider = str(tunnel_provider).strip().lower()
            if normalized_provider not in {"ngrok", "tailscale", "both"}:
                raise ValueError("tunnel_provider must be ngrok, tailscale, or both")
            updates["TUNNEL_PROVIDER"] = normalized_provider
        found = set()
        has_canonical_tunnel_selector = "TUNNEL_PROVIDER" in updates
        for index, line in enumerate(lines):
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key = stripped.split("=", 1)[0].strip()
            if key == "TUNNEL_PROVIDER":
                has_canonical_tunnel_selector = True
            if key in updates:
                lines[index] = f"{key}={updates[key]}"
                found.add(key)

        # TUNNEL_PROVIDER is now the single authoritative selector. Remove the
        # old OAuth-only override once the canonical selector exists, while
        # leaving legacy-only files readable until setup adds that selector.
        if has_canonical_tunnel_selector:
            lines = [
                line
                for line in lines
                if not line.lstrip().startswith("MCP_OAUTH_TUNNEL_PROVIDER=")
            ]

        for key, value in updates.items():
            if key not in found:
                lines.append(f"{key}={value}")

        new_content = "\n".join(lines).rstrip("\n") + "\n"
        if new_content == content:
            if update_public_url:
                print(f"[OK] .env already has MCP OAuth enabled for {url}")
            else:
                print("[OK] .env already has MCP OAuth enabled; preserving non-ngrok OAuth origin")
            return True

        temporary = env_path.with_name(f".{env_path.name}.{os.getpid()}.tmp")
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            handle.write(new_content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(env_path)
        if update_public_url:
            print(f"[OK] Updated .env: ENABLE_MCP_OAUTH=1, MCP_OAUTH_PUBLIC_BASE_URL={url}")
        else:
            print("[OK] Updated .env: ENABLE_MCP_OAUTH=1; preserved non-ngrok OAuth origin")
        return True
    except Exception as exc:
        print(f"[FAIL] Error updating OAuth settings in .env: {exc}")
        return False


def update_mcp_client_config(url, setup_dir):
    config_path = setup_dir / "mcp_client_config.json"
    env_path = setup_dir / ".env"
    
    # Extract token from .env to keep it synced
    token = None
    if env_path.exists():
        for line in env_path.read_text(encoding='utf-8').splitlines():
            if line.startswith("GPT_AGENT_TOKEN="):
                token = line.split("=", 1)[1].strip()
                break

    if not config_path.exists():
        return False
    try:
        content = config_path.read_text(encoding='utf-8')
        config = json.loads(content)
        if "mcpServers" in config and "backend_os" in config["mcpServers"]:
            # 1. Update URL
            config["mcpServers"]["backend_os"]["url"] = f"{url}/mcp/sse"
            # 2. Sync Token if available
            if token:
                if "env" not in config["mcpServers"]["backend_os"]:
                    config["mcpServers"]["backend_os"]["env"] = {}
                config["mcpServers"]["backend_os"]["env"]["Authorization"] = f"Bearer {token}"
            
            config_path.write_text(json.dumps(config, indent=2), encoding='utf-8')
            print(f"[OK] Updated mcp_client_config.json with Ngrok URL and synced Token")
            return True
    except Exception as e:
        print(f"[FAIL] Error updating mcp_client_config.json: {e}")
    return False


def get_env_setting(setup_dir: Path, key: str, default: str = "") -> str:
    env_path = setup_dir / ".env"
    if not env_path.exists():
        return default
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            return value.strip().strip('"\'')
    return default


def get_oauth_tunnel_provider(setup_dir: Path) -> str:
    """Derive the OAuth provider from the single public tunnel selector.

    TUNNEL_PROVIDER is authoritative. The old MCP_OAUTH_TUNNEL_PROVIDER key
    remains a read-only compatibility fallback for legacy files that do not
    yet contain TUNNEL_PROVIDER.
    """

    selected = get_env_setting(setup_dir, "TUNNEL_PROVIDER", "").lower()
    if selected in {"ngrok", "tailscale"}:
        return selected
    if selected == "both":
        # Advanced dual-provider mode keeps Tailscale as the OAuth origin by
        # default; ngrok remains available for legacy traffic.
        return "tailscale"

    legacy = get_env_setting(setup_dir, "MCP_OAUTH_TUNNEL_PROVIDER", "").lower()
    if legacy in {"ngrok", "tailscale"}:
        return legacy
    return "ngrok"


def get_openapi_paths(setup_dir: Path) -> list[Path]:
    """Return the single public API document exposed to customers."""
    path = setup_dir / "client-openapi.yaml"
    return [path] if path.is_file() else []

def update_openapi(url: str, openapi_path: Path) -> bool:
    """Update a customer-facing API document with the new public URL."""
    if not openapi_path.exists():
        print(f"WARNING: {openapi_path} not found, skipping update")
        return False
    
    try:
        content = openapi_path.read_text(encoding="utf-8")
        original_content = content
        
        # Debug: Find all lines with "url:" to see what we're working with
        url_lines = [line for line in content.split('\n') if 'url:' in line.lower()]
        if url_lines:
            print(f"   Found {len(url_lines)} line(s) with 'url:'")
            for i, line in enumerate(url_lines[:3]):  # Show first 3
                print(f"   Line {i+1}: {repr(line)}")
        
        # Pattern: Match any line with "- url:" followed by http(s) URL
        # Captures leading whitespace (if any) to preserve formatting
        # This handles: "  - url: ...", " - url: ...", "- url: ..."
        pattern = r'(\s*-\s+url:\s+)(https?://[^\s\n#]+)'
        
        # Use subn to count replacements - distinguishes "no match" from "already correct"
        new_content, n_replacements = re.subn(pattern, rf'\1{url}', content, flags=re.MULTILINE)
        
        if n_replacements == 0:
            # No pattern matched - this is a real error
            print(f"[WARN] Could not find URL pattern to replace in {openapi_path.name}")
            print(f"   File path: {openapi_path}")
            if url_lines:
                problem_line = url_lines[0]
                print(f"   Current URL line: {repr(problem_line)}")
                print(f"   Looking for pattern: '  - url: <url>' or ' - url: <url>'")
            else:
                print(f"   No URL line found in file")
            return False
        
        if new_content == original_content:
            # Pattern matched but URL already correct - this is success, not error
            print(f"[OK] {openapi_path.name} already has correct URL: {url} (no update needed)")
            return True
        
        # Pattern matched and content changed - write the update
        openapi_path.write_text(new_content, encoding="utf-8")
        print(f"[OK] Updated {openapi_path.name} with public URL: {url}")
        return True
    except Exception as e:
        print(f"ERROR: Failed to update {openapi_path.name}: {e}")
        import traceback
        traceback.print_exc()
        return False

def wait_for_ngrok_and_update():
    """Wait for ngrok to start and update the public client spec."""
    setup_dir = get_setup_dir()
    openapi_paths = get_openapi_paths(setup_dir)
    
    # Log file paths for debugging
    import os
    log_file = setup_dir / "ngrok_update.log"
    
    def log(msg):
        """Log message to both console and file"""
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} - {msg}\n")
        except:
            pass
        print(msg)
    
    log(f"Starting ngrok auto-update...")
    log(f"Setup directory: {setup_dir}")
    log(f"Public API files: {', '.join(str(path) for path in openapi_paths) or 'none'}")
    log(f"Monitoring: {NGROK_API}")
    log("")
    
    last_url = None
    
    for attempt in range(MAX_RETRIES):
        url = get_ngrok_url()
        
        if url:
            if url != last_url:
                log(f"Found ngrok URL: {url}")
                any_success = False
                if not openapi_paths:
                    log("[WARN] No public client API document found; skipping URL update")
                for openapi_path in openapi_paths:
                    if update_openapi(url, openapi_path):
                        log(f"[OK] {openapi_path.name} is up-to-date")
                        any_success = True
                    else:
                        log(
                            f"[WARN] Failed to update {openapi_path.name} "
                            f"(attempt {attempt + 1})"
                        )

                # Update OAuth before a launcher starts the backend.  The
                # runtime adapter also reloads these values if ngrok is
                # started separately after the backend is already running.
                oauth_provider = get_oauth_tunnel_provider(setup_dir)
                if update_oauth_env(
                    url,
                    setup_dir,
                    update_public_url=oauth_provider == "ngrok",
                ):
                    any_success = True

                # Update mcp_client_config.json
                if update_mcp_client_config(url, setup_dir):
                    any_success = True
                
                if any_success:
                    return True
                last_url = url
            else:
                # Same URL as last time - check if file is already correct
                if openapi_paths and all(
                    update_openapi(url, openapi_path) for openapi_path in openapi_paths
                ):
                    log(f"[OK] Public client API document already has correct URL: {url}")
                    return True
                # If update failed, continue waiting
                time.sleep(POLL_INTERVAL)
        else:
            if attempt == 0:
                log("ngrok not detected yet, waiting...")
            elif attempt % 3 == 0:  # Log every 3 attempts
                log(f"Still waiting for ngrok... (attempt {attempt + 1}/{MAX_RETRIES})")
            time.sleep(POLL_INTERVAL)
    
    log(f"[WARN] ngrok not detected after {MAX_RETRIES * POLL_INTERVAL} seconds")
    log("   You can manually update client-openapi.yaml or run the updater again later")
    return False

def main():
    """Main function"""
    if wait_for_ngrok_and_update():
        print("\n[OK] Auto-update completed")
    else:
        print("\n[WARN] Auto-update incomplete (ngrok may not be running)")
        print("   You can run update_ngrok_url.py manually when ngrok is ready")

if __name__ == "__main__":
    main()

