"""
Generate setup files after successful authentication
"""
import os
import sys
import json
import hashlib
import pathlib
import re
import secrets
import string
import shutil
import time
import uuid
import zipfile
from contextlib import contextmanager
from typing import Any, Optional


ENV_DEFAULTS = {
    "HOST": "127.0.0.1",
    "PORT": "3210",
    "RELOAD": "false",
    "HEADLESS_CONCURRENCY": "false",
    "ENABLE_MCP_OAUTH": "1",
    "MCP_OAUTH_PUBLIC_BASE_URL": "",
    # Normal packaged modes: ngrok or tailscale. Advanced `both` remains
    # supported by the launcher but is intentionally not advertised here.
    "TUNNEL_PROVIDER": "ngrok",
}

# Electron is an opt-in lane. These defaults make a packaged .env
# self-describing without copying developer paths, provider cookies, or other
# source-workspace state into the release artifact.
ELECTRON_ENV_DEFAULTS = {
    "BACKENDOS_ELECTRON_AUTO_START": "1",
    "BACKENDOS_ELECTRON_HOST": "127.0.0.1",
    "BACKENDOS_ELECTRON_HOST_PORT": "3220",
    "BACKENDOS_ELECTRON_PROVIDERS": "chatgpt,gemini,deepseek",
    "BACKENDOS_ELECTRON_SHOW_UI": "1",
    "BACKENDOS_ELECTRON_SHOW_PROVIDER_WINDOWS": "0",
    "BACKENDOS_ELECTRON_UPSTREAM_BROWSER_HOST": "1",
    "BACKENDOS_CODEX_CHATGPT_MANAGED": "1",
    "BACKENDOS_CODEX_CHATGPT_RUNTIME_MODE": "browser-only",
    "BACKENDOS_CODEX_CHATGPT_PORT": "17842",
    "BACKENDOS_CODEX_CHATGPT_EMBEDDED_CDP_PORT": "65355",
}

SCANNER_ENV_DEFAULTS = {
    "MCP_SCANNER_AUTO_START": "1",
    "MCP_SCANNER_HOST": "127.0.0.1",
    "MCP_SCANNER_PORT": "38450",
    "MCP_SCANNER_BASE_URL": "http://127.0.0.1:38450/api/v1",
}

# Only these documents are intended to be visible in a customer setup
# directory.  Internal repository docs and control-plane contracts remain
# source/build inputs, not user documentation.
PUBLIC_DOC_FILES = (
    "README_CLIENT.md",
    "README_MCP.md",
    "client-openapi.yaml",
)


def _sync_token_fields(value: Any, token: str) -> Any:
    """Replace credential fields in a generated client config recursively."""

    if isinstance(value, dict):
        synchronized = {}
        for key, item in value.items():
            normalized_key = str(key).lower()
            if normalized_key in {"apikey", "api_key"}:
                synchronized[key] = token
            elif normalized_key in {"authorization", "authorizationheader"}:
                synchronized[key] = f"Bearer {token}" if str(item).lower().startswith("bearer ") else token
            else:
                synchronized[key] = _sync_token_fields(item, token)
        return synchronized
    if isinstance(value, list):
        return [_sync_token_fields(item, token) for item in value]
    return value


def _synchronize_client_config(content: str, token: str) -> str:
    """Synchronize API/Bearer fields without exposing or logging the token."""

    try:
        payload = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return content.replace("YOUR_TOKEN", token)
    synchronized = _sync_token_fields(payload, token)
    return json.dumps(synchronized, indent=2, ensure_ascii=False) + "\n"


def _read_env_value(env_path: pathlib.Path, key: str) -> str:
    if not env_path.exists():
        return ""
    try:
        for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if name.strip() == key:
                return value.strip().strip('"\'')
    except OSError:
        pass
    return ""


def _ensure_env_defaults(
    env_path: pathlib.Path,
    token: str = "",
    electron_host_token: str = "",
    scanner_auth_token: str = "",
) -> bool:
    """Add missing non-secret runtime defaults while preserving existing values."""

    try:
        original = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        lines = original.splitlines()
        existing_keys = set()
        existing_values = {}
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            key = name.strip()
            existing_keys.add(key)
            existing_values[key] = value.strip().strip('"\'')

        legacy_provider = existing_values.get("MCP_OAUTH_TUNNEL_PROVIDER", "").lower()
        effective_defaults = {**ENV_DEFAULTS, **ELECTRON_ENV_DEFAULTS, **SCANNER_ENV_DEFAULTS}
        if "TUNNEL_PROVIDER" not in existing_keys and legacy_provider in {"ngrok", "tailscale"}:
            # Migrate old files without changing the provider they selected.
            effective_defaults["TUNNEL_PROVIDER"] = legacy_provider

        missing = [key for key in effective_defaults if key not in existing_keys]
        token_missing = bool(token) and not existing_values.get("GPT_AGENT_TOKEN", "")
        host_token_missing = bool(electron_host_token) and not existing_values.get(
            "BACKENDOS_ELECTRON_HOST_TOKEN", ""
        )
        scanner_token_missing = bool(scanner_auth_token) and not existing_values.get(
            "MCP_SCANNER_AUTH_TOKEN", ""
        )
        if token_missing:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append("# API Token (keep this secret!)")
            lines.append(f"GPT_AGENT_TOKEN={token}")

        tunnel_missing = [k for k in missing if k in ENV_DEFAULTS]
        if tunnel_missing:
            if lines and lines[-1].strip():
                lines.append("")
            if "TUNNEL_PROVIDER" in tunnel_missing or "ENABLE_MCP_OAUTH" in tunnel_missing:
                lines.append("# Single tunnel provider mode:")
                lines.append("#   TUNNEL_PROVIDER=ngrok     -> OAuth provider=ngrok")
                lines.append("#   TUNNEL_PROVIDER=tailscale -> OAuth provider=tailscale")
            for key in tunnel_missing:
                lines.append(f"{key}={effective_defaults[key]}")

        electron_missing = [k for k in missing if k in ELECTRON_ENV_DEFAULTS]
        if electron_missing or host_token_missing:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(
                "# Electron provider host (opt-in; source/provider paths are intentionally not"
            )
            lines.append("# copied into the packaged client).")
            for key in electron_missing:
                lines.append(f"{key}={effective_defaults[key]}")
            if host_token_missing:
                lines.append(f"BACKENDOS_ELECTRON_HOST_TOKEN={electron_host_token}")

        scanner_missing = [k for k in missing if k in SCANNER_ENV_DEFAULTS]
        if scanner_missing or scanner_token_missing:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append("# MCP Scanner sidecar (bundled and auto-started in packaged mode).")
            for key in scanner_missing:
                lines.append(f"{key}={effective_defaults[key]}")
            if scanner_token_missing:
                lines.append(f"MCP_SCANNER_AUTH_TOKEN={scanner_auth_token}")

        if legacy_provider in {"ngrok", "tailscale"}:
            # TUNNEL_PROVIDER is the only user-facing selector after migration.
            lines = [
                line
                for line in lines
                if line.strip().split("=", 1)[0].strip() != "MCP_OAUTH_TUNNEL_PROVIDER"
            ]

        updated = "\n".join(lines).rstrip("\n") + "\n"
        if updated != original:
            env_path.write_text(updated, encoding="utf-8")
            added = list(missing)
            if token_missing:
                added.insert(0, "GPT_AGENT_TOKEN")
            if host_token_missing:
                added.append("BACKENDOS_ELECTRON_HOST_TOKEN")
            if scanner_token_missing:
                added.append("MCP_SCANNER_AUTH_TOKEN")
            print(f"[OK] Ensured runtime defaults in .env: {', '.join(added)}")
        else:
            print("[INFO] .env runtime defaults already present")
        return True
    except Exception as exc:
        print(f"[FAIL] Error ensuring .env defaults: {exc}")
        return False

def generate_token(length: int = 64) -> str:
    """Generate secure random token"""
    alphabet = string.ascii_letters + string.digits + "-_"
    return ''.join(secrets.choice(alphabet) for _ in range(length))

def get_setup_dir() -> pathlib.Path:
    """Get directory for setup files (same directory as exe or script)"""
    if getattr(sys, 'frozen', False):
        # Running as exe - use exe directory
        base_dir = pathlib.Path(sys.executable).parent.resolve()
    else:
        # Running as script - use script directory
        base_dir = pathlib.Path(__file__).parent.resolve()
    return base_dir

def read_template_file(filename: str) -> Optional[str]:
    """Read template file from source"""
    if getattr(sys, 'frozen', False):
        # Running as exe - try to read from bundled data
        try:
            # PyInstaller creates a temp folder and stores path in _MEIPASS
            base_dir = pathlib.Path(sys._MEIPASS)
            template_path = base_dir / filename
            if template_path.exists():
                return template_path.read_text(encoding='utf-8')
        except Exception:
            pass
        
        # Fallback: try exe directory
        base_dir = pathlib.Path(sys.executable).parent
    else:
        # Running as script
        base_dir = pathlib.Path(__file__).parent
    
    template_path = base_dir / filename
    if template_path.exists():
        return template_path.read_text(encoding='utf-8')
    return None

def create_env_file(setup_dir: pathlib.Path, token: str) -> bool:
    """Create .env file with token"""
    try:
        env_path = setup_dir / ".env"
        electron_host_token = _read_env_value(env_path, "BACKENDOS_ELECTRON_HOST_TOKEN") or generate_token(64)
        scanner_auth_token = _read_env_value(env_path, "MCP_SCANNER_AUTH_TOKEN") or generate_token(64)
        if env_path.exists():
            print(f"[INFO] .env file already exists; preserving values and adding missing defaults.")
            return _ensure_env_defaults(env_path, token, electron_host_token, scanner_auth_token)
            
        env_content = f"""# GPT Agent Configuration
# Generated automatically after license verification

# API Token (keep this secret!)
GPT_AGENT_TOKEN={token}

# Server Configuration
HOST=127.0.0.1
PORT=3210
RELOAD=false
HEADLESS_CONCURRENCY=false

# Single tunnel provider mode:
#   TUNNEL_PROVIDER=ngrok     -> OAuth provider=ngrok
#   TUNNEL_PROVIDER=tailscale -> OAuth provider=tailscale
ENABLE_MCP_OAUTH=1
MCP_OAUTH_PUBLIC_BASE_URL=
TUNNEL_PROVIDER=ngrok

# Electron provider host (opt-in; source/provider paths are intentionally not
# copied into the packaged client).
BACKENDOS_ELECTRON_AUTO_START=1
BACKENDOS_ELECTRON_HOST=127.0.0.1
BACKENDOS_ELECTRON_HOST_PORT=3220
BACKENDOS_ELECTRON_HOST_TOKEN={electron_host_token}
BACKENDOS_ELECTRON_PROVIDERS=chatgpt,gemini,deepseek
BACKENDOS_ELECTRON_SHOW_UI=1
BACKENDOS_ELECTRON_SHOW_PROVIDER_WINDOWS=0
BACKENDOS_ELECTRON_UPSTREAM_BROWSER_HOST=1
BACKENDOS_CODEX_CHATGPT_MANAGED=1
BACKENDOS_CODEX_CHATGPT_RUNTIME_MODE=browser-only
BACKENDOS_CODEX_CHATGPT_PORT=17842
BACKENDOS_CODEX_CHATGPT_EMBEDDED_CDP_PORT=65355

# MCP Scanner sidecar (bundled and auto-started in packaged mode).
MCP_SCANNER_AUTO_START=1
MCP_SCANNER_HOST=127.0.0.1
MCP_SCANNER_PORT=38450
MCP_SCANNER_AUTH_TOKEN={scanner_auth_token}
MCP_SCANNER_BASE_URL=http://127.0.0.1:38450/api/v1
"""
        env_path.write_text(env_content, encoding='utf-8')
        print(f"[OK] Created .env file: {env_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating .env file: {e}")
        return False



def create_instructions_file(setup_dir: pathlib.Path, token: str = "") -> bool:
    """Create instruction files and other setup manifests"""
    # Create instruction files and manifests
    files_to_create = [
        ("client_config.json", "client_config.template.json"),
        ("mcp_client_config.json", "mcp_client_config.template.json"),
    ]
    
    all_ok = True
    for filename, template_name in files_to_create:
        try:
            content = read_template_file(template_name)
            if content:
                if filename in ["client_config.json", "mcp_client_config.json"] and token:
                    content = _synchronize_client_config(content, token)
                
                dest_path = setup_dir / filename
                if not dest_path.exists():
                    dest_path.write_text(content, encoding='utf-8')
                    print(f"[OK] Created {filename}")
                elif filename in ["client_config.json", "mcp_client_config.json"] and token:
                    existing_content = dest_path.read_text(encoding="utf-8")
                    synchronized_content = _synchronize_client_config(existing_content, token)
                    if synchronized_content != existing_content:
                        dest_path.write_text(synchronized_content, encoding="utf-8")
                        print(f"[OK] Synchronized credential fields in {filename}")
                    else:
                        print(f"[INFO] {filename} credential fields already synchronized")
                else:
                    print(f"[INFO] {filename} already exists, skipping creation.")
            else:
                # If template missing, maybe create empty or skip
                print(f"[WARN] Template for {filename} not found.")
                # We do not fail the setup if just a template is missing
        except Exception as e:
            print(f"[FAIL] Error creating {filename}: {e}")
            all_ok = False
    return all_ok

# Note: public_key.pem is not needed - public key is embedded in exe

def create_ngrok_config(setup_dir: pathlib.Path) -> bool:
    """Create ngrok configuration template"""
    try:
        ngrok_config = """# ngrok Configuration
  # Place this file in your ngrok config directory (usually %USERPROFILE%\\AppData\\Local\\ngrok\\ngrok.yml)
# Or use ngrok command line: ngrok config add-authtoken YOUR_TOKEN

# Example ngrok.yml:
# authtoken: YOUR_NGROK_AUTHTOKEN
# tunnels:
#   gpt-agent:
#     proto: http
#     addr: 3210
#     inspect: false
"""
        
        ngrok_path = setup_dir / "ngrok_config.txt"
        ngrok_path.write_text(ngrok_config, encoding='utf-8')
        print(f"[OK] Created ngrok_config.txt: {ngrok_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating ngrok_config.txt: {e}")
        return False

def create_readme_files(setup_dir: pathlib.Path, token: str) -> bool:
    """Create a token-free MCP guide for the customer setup directory."""
    try:
        # Keep this fallback safe even when an older launcher is run without
        # the new public_docs directory.  Never interpolate the API token into
        # documentation.
        mcp_content = read_template_file("public_docs/README_MCP.md") or """# BackendOS MCP Configuration

Use the generated `mcp_client_config.json` with an MCP-compatible client.

Local MCP endpoint:

```text
http://127.0.0.1:3210/mcp/sse
```

The bearer value is stored only in `mcp_client_config.json`. Do not copy it
into documentation, screenshots, logs, or source control.
"""
        (setup_dir / "README_MCP.md").write_text(mcp_content, encoding='utf-8')
        print(f"[OK] Created README_MCP.md")
        
        # Xóa các file README cũ nếu tồn tại
        for old_readme in ["README_HEADLESS.md", "README_DEEPSEEK_PROXY.md", "README_BACKENDOS.md"]:
            old_file = setup_dir / old_readme
            if old_file.exists():
                try:
                    old_file.unlink()
                except Exception:
                    pass
            
        return True
    except Exception as e:
        print(f"[FAIL] Error creating README files: {e}")
        return False



def create_tunnel_config_script(setup_dir: pathlib.Path) -> bool:
    """Create update_tunnel_config.py (fallback if exe is unavailable)."""
    try:
        script_path = setup_dir / "update_tunnel_config.py"
        
        # Check if exe already exists (preferred)
        exe_path = setup_dir / "update_tunnel_config.exe"
        if exe_path.exists():
            print(f"[OK] update_tunnel_config.exe already exists, skipping Python script")
            return True
        
        # Try to read from source file first (when running as script)
        if not getattr(sys, 'frozen', False):
            source_file = pathlib.Path(__file__).parent / "update_tunnel_config.py"
            if source_file.exists():
                try:
                    script_content = source_file.read_text(encoding='utf-8')
                    script_path.write_text(script_content, encoding='utf-8')
                    print(f"[OK] Created update_tunnel_config.py (fallback): {script_path}")
                    return True
                except Exception as e:
                    print(f"[WARN] Could not read source file, creating from template: {e}")
        else:
            # Running as exe - try to read from bundled data
            try:
                bundled_file = pathlib.Path(sys._MEIPASS) / "update_tunnel_config.py"
                if bundled_file.exists():
                    script_content = bundled_file.read_text(encoding='utf-8')
                    script_path.write_text(script_content, encoding='utf-8')
                    print(f"[OK] Created update_tunnel_config.py (fallback): {script_path}")
                    return True
            except Exception:
                pass
        
        # Fallback: create from template (if source file not found)
        script_content = '''#!/usr/bin/env python3
"""
Auto-update ngrok URL in OpenAPI files when ngrok starts
Monitors ngrok API and updates the public client-openapi.yaml automatically
"""
import json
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
    """Get directory containing OpenAPI files (same directory as exe or batch file)"""
    if getattr(sys, 'frozen', False):
        # Running as exe - use exe directory
        return Path(sys.executable).parent.resolve()
    else:
        # Running as script - try to find files in script directory first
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
        
        # Find HTTPS tunnel
        for tunnel in data.get("tunnels", []):
            if tunnel.get("proto") == "https":
                return tunnel.get("public_url")
        
        # Fallback: any tunnel
        if data.get("tunnels"):
            return data["tunnels"][0].get("public_url")
        
        return None
    except requests.exceptions.RequestException:
        return None
    except Exception:
        return None


def update_mcp_client_config(url, setup_dir):
    config_path = setup_dir / "mcp_client_config.json"
    if not config_path.exists():
        return False
    try:
        import json
        c = config_path.read_text(encoding='utf-8')
        config = json.loads(c)
        if "mcpServers" in config and "backend_os" in config["mcpServers"]:
            config["mcpServers"]["backend_os"]["url"] = f"{url}/mcp/sse"
            config_path.write_text(json.dumps(config, indent=2), encoding='utf-8')
            print(f"[OK] Updated mcp_client_config.json with Ngrok URL")
            return True
    except Exception as e:
        print(f"[FAIL] Error updating mcp_client_config.json: {e}")
    return False

def update_openapi(url: str, openapi_path: Path) -> bool:
    """Update openapi file with new ngrok URL."""
    if not openapi_path.exists():
        print(f"WARNING: {openapi_path.name} not found, skipping update")
        return False
    
    try:
        content = openapi_path.read_text(encoding="utf-8")
        original_content = content
        
        # Debug
        print(f"Updating {openapi_path.name}...")
        
        # Pattern: Match any line with "- url:" followed by http(s) URL
        # IMPORTANT: Use raw string to avoid escape sequence warnings
        pattern = r'(\\s*-\\s+url:\\s+)(https?://[^\\s\\n#]+)'
        
        # Use subn to count replacements
        new_content, n_replacements = re.subn(pattern, rf'\\1{url}', content, flags=re.MULTILINE)
        
        if n_replacements == 0:
            print(f"[WARN] Could not find URL pattern to replace in {openapi_path.name}")
            return False
        
        if new_content == original_content:
            print(f"[OK] {openapi_path.name} already has correct ngrok URL")
            return True
        
        # Pattern matched and content changed - write the update
        openapi_path.write_text(new_content, encoding="utf-8")
        print(f"[OK] Updated {openapi_path.name} with ngrok URL: {url}")
        return True
    except Exception as e:
        print(f"ERROR: Failed to update {openapi_path.name}: {e}")
        return False

def wait_for_ngrok_and_update():
    """Wait for ngrok to start and update OpenAPI files"""
    setup_dir = get_setup_dir()
    
    files_to_update = [setup_dir / "client-openapi.yaml"]
    
    # Log file paths for debugging
    log_file = setup_dir / "ngrok_update.log"
    
    def log(msg):
        """Log message to both console and file"""
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} - {msg}\\n")
        except:
            pass
        print(msg)
    
    log(f"Starting ngrok auto-update...")
    log(f"Setup directory: {setup_dir}")
    log(f"Monitoring: {NGROK_API}")
    
    last_url = None
    
    for attempt in range(MAX_RETRIES):
        url = get_ngrok_url()
        
        if url:
            if url != last_url:
                log(f"Found ngrok URL: {url}")
                
                any_success = False
                for file_path in files_to_update:
                    if update_openapi(url, file_path):
                        any_success = True
                
                # Update mcp_client_config.json
                if update_mcp_client_config(url, setup_dir):
                    any_success = True
                
                if any_success:
                    log("[OK] Auto-update finished")
                    return True
                else:
                    log(f"[WARN] Failed to update any files (attempt {attempt + 1})")
                
                last_url = url
            else:
                # Same URL as last time - check if files are already correct
                all_correct = True
                for file_path in files_to_update:
                    if not update_openapi(url, file_path):
                        all_correct = False
                
                if all_correct:
                    log(f"[OK] All files up-to-date")
                    return True
                
                time.sleep(POLL_INTERVAL)
        else:
            if attempt == 0:
                log("ngrok not detected yet, waiting...")
            elif attempt % 3 == 0:  # Log every 3 attempts
                log(f"Still waiting for ngrok... (attempt {attempt + 1}/{MAX_RETRIES})")
            time.sleep(POLL_INTERVAL)
    
    log(f"[WARN] ngrok not detected after {MAX_RETRIES * POLL_INTERVAL} seconds")
    return False

def main():
    """Main function"""
    if wait_for_ngrok_and_update():
        print("\\n[OK] Auto-update completed")
    else:
        print("\\n[WARN] Auto-update incomplete (ngrok may not be running)")
        print("   You can run this script manually when ngrok is ready")

if __name__ == "__main__":
    main()
'''
        script_path.write_text(script_content, encoding='utf-8')
        print(f"[OK] Created update_tunnel_config.py: {script_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating update_tunnel_config.py: {e}")
        return False

def create_batch_files(setup_dir: pathlib.Path) -> bool:
    """Create neutral tunnel launcher batch files."""
    try:
        # Prefer the maintained source launchers. The legacy embedded templates
        # below remain only as a frozen-build fallback for older packaging.
        source_tunnel = pathlib.Path(__file__).parent / "start_tunnel.bat"
        source_all = pathlib.Path(__file__).parent / "start_all.bat"
        source_backend = pathlib.Path(__file__).parent / "start_backend.bat"
        source_status = pathlib.Path(__file__).parent / "tunnel_status.bat"
        source_terminal_profile = pathlib.Path(__file__).parent / "provision_backendos_terminal.ps1"
        source_terminal_setup = pathlib.Path(__file__).parent / "setup_backendos.bat"
        source_terminal_asset = pathlib.Path(__file__).parent / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif"
        if (
            source_tunnel.exists()
            and source_all.exists()
            and source_backend.exists()
            and source_status.exists()
            and source_terminal_profile.exists()
            and source_terminal_setup.exists()
        ):
            (setup_dir / "start_backend.bat").write_text(
                source_backend.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (setup_dir / "start_tunnel.bat").write_text(
                source_tunnel.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (setup_dir / "start_all.bat").write_text(
                source_all.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (setup_dir / "tunnel_status.bat").write_text(
                source_status.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (setup_dir / "provision_backendos_terminal.ps1").write_text(
                source_terminal_profile.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (setup_dir / "setup_backendos.bat").write_text(
                source_terminal_setup.read_text(encoding="utf-8"), encoding="utf-8"
            )
            if source_terminal_asset.exists():
                target_terminal_asset = setup_dir / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif"
                target_terminal_asset.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_terminal_asset, target_terminal_asset)
            print(f"[OK] Copied maintained neutral tunnel launchers to {setup_dir}")
            return True

        # start_tunnel.bat
        start_tunnel_content = """@echo off
REM Start ngrok tunnel for GPT Agent and auto-update the public client API spec
cd /d "%~dp0"

REM Read PORT from .env
set PORT=3210
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Check if ngrok is available (silent check)
ngrok version >nul 2>&1
if errorlevel 1 (
    echo ERROR: ngrok is not installed or not in PATH
    echo Please install ngrok from https://ngrok.com/download
    pause
    exit /b 1
)

REM Stop any existing ngrok processes silently
tasklist /FI "IMAGENAME eq ngrok.exe" 2>nul | find /I /N "ngrok.exe">nul
if "%ERRORLEVEL%"=="0" (
    taskkill /IM ngrok.exe /F >nul 2>&1
    timeout /t 2 /nobreak >nul
)

REM Start ngrok tunnel in new window immediately
echo Starting ngrok on port %PORT%...
start "ngrok Tunnel" cmd /k "ngrok http %PORT%"

REM Wait a bit for ngrok to initialize
timeout /t 8 /nobreak >nul

REM Auto-update OpenAPI files (prefer exe, fallback to Python script)
if exist "update_tunnel_config.exe" (
    update_tunnel_config.exe
) else if exist "update_tunnel_config.py" (
    python update_tunnel_config.py
) else (
    echo WARNING: update_tunnel_config.exe or update_tunnel_config.py not found
    echo Please update client-openapi.yaml manually with ngrok URL
)

exit
"""
        
        # start_all.bat - Source launcher plus configured tunnel provider(s)
        start_all_content = """@echo off
REM Start GPT Agent and ngrok (launcher)
echo ========================================
echo Starting GPT Agent with ngrok
echo ========================================
echo.

cd /d "%~dp0"

REM Read PORT from .env
set PORT=3210
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Check if ngrok is available
ngrok version >nul 2>&1
if errorlevel 1 (
    echo ERROR: ngrok is not installed or not in PATH
    echo.
    echo Please install ngrok:
    echo 1. Download from https://ngrok.com/download
    echo 2. Extract ngrok.exe to a folder in PATH
    echo 3. Or place ngrok.exe in this directory
    echo.
    pause
    exit /b 1
)

REM Stop any existing processes to avoid conflicts
tasklist /FI "IMAGENAME eq gpt_agent.exe" 2>nul | find /I /N "gpt_agent.exe">nul
if "%ERRORLEVEL%"=="0" (
    echo Stopping existing gpt_agent.exe...
    taskkill /IM gpt_agent.exe /F >nul 2>&1
    timeout /t 1 /nobreak >nul
)

tasklist /FI "IMAGENAME eq ngrok.exe" 2>nul | find /I /N "ngrok.exe">nul
if "%ERRORLEVEL%"=="0" (
    echo Stopping existing ngrok...
    taskkill /IM ngrok.exe /F >nul 2>&1
    timeout /t 1 /nobreak >nul
)

REM Start backend in minimized window
echo Starting backend server on port %PORT%...
start /min "GPT Agent Backend" cmd /k "gpt_agent.exe"

REM Wait a bit for server to start
timeout /t 5 /nobreak >nul

REM Start ngrok in minimized window
echo Starting ngrok tunnel on port %PORT%...
start /min "ngrok Tunnel" cmd /k "ngrok http %PORT%"

REM Wait a bit for ngrok to initialize
timeout /t 3 /nobreak >nul

REM Auto-update OpenAPI files (prefer exe, fallback to Python script)
echo.
echo Updating OpenAPI files with ngrok URL...
if exist "update_tunnel_config.exe" (
    update_tunnel_config.exe
) else if exist "update_tunnel_config.py" (
    python update_tunnel_config.py
) else (
    echo WARNING: update_tunnel_config.exe or update_tunnel_config.py not found
    echo Please update OpenAPI files manually with ngrok URL
)

echo.
echo ========================================
echo Both services started!
echo ========================================
echo.
echo Backend: http://127.0.0.1:3210
echo MCP SSE Endpoint: http://127.0.0.1:3210/mcp/sse
echo ngrok: Check the ngrok window for public URL
echo OpenAPI files: Auto-updated with ngrok URL
echo.
echo Services are running in minimized windows.
echo To stop services, close the minimized windows or run:
echo   taskkill /IM gpt_agent.exe /F
echo   taskkill /IM ngrok.exe /F
echo.
echo Closing this window in 3 seconds...
timeout /t 3 /nobreak >nul
"""
        
        # Write batch files
        start_tunnel_path = setup_dir / "start_tunnel.bat"
        start_all_path = setup_dir / "start_all.bat"
        
        start_tunnel_path.write_text(start_tunnel_content, encoding='utf-8')
        start_all_path.write_text(start_all_content, encoding='utf-8')
        
        print(f"[OK] Created start_tunnel.bat: {start_tunnel_path}")
        print(f"[OK] Created start_all.bat: {start_all_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating batch files: {e}")
        return False

def _bundle_root() -> pathlib.Path:
    """Return the candidate bundle root without consulting user-owned state."""
    if getattr(sys, "frozen", False):
        return pathlib.Path(sys._MEIPASS)
    return pathlib.Path(__file__).parent


def _sidecars_present(setup_dir: pathlib.Path) -> bool:
    return all(
        (setup_dir / name / "bundle_manifest.json").is_file()
        for name in ("external_electron", "MCP-Scanner")
    )


def _sidecars_are_executable(setup_dir: pathlib.Path) -> bool:
    """Return true only when both managed sidecars use the executable layout."""

    for name in ("external_electron", "MCP-Scanner"):
        marker = _read_sidecar_manifest(setup_dir / name, "bundle_manifest.json")
        if not isinstance(marker, dict) or marker.get("artifact_kind") != "executable-sidecar":
            return False
    return True


def _embedded_executable_payload_hash() -> str:
    """Return the SHA-256 identity of the lazy sidecar payload embedded in this build."""

    try:
        import managed_sidecar_payload as payload

        digest = str(getattr(payload, "PAYLOAD_SHA256", "")).lower()
        if re.fullmatch(r"[0-9a-f]{64}", digest):
            return digest
    except ImportError:
        pass
    return ""


def _embedded_sidecar_tree_hash(sidecar_name: str) -> str:
    """Return the immutable tree SHA-256 for this sidecar embedded in the binary."""

    try:
        import managed_sidecar_payload as payload

        if sidecar_name == "external_electron":
            digest = str(getattr(payload, "ELECTRON_TREE_SHA256", "") or "").lower()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
        elif sidecar_name == "MCP-Scanner":
            digest = str(getattr(payload, "SCANNER_TREE_SHA256", "") or "").lower()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
    except ImportError:
        pass
    return ""


def _embedded_executable_payload_available() -> bool:
    """Detect the new payload without treating an old folder bundle as fresh."""

    return bool(_embedded_executable_payload_hash())


def _installed_sidecar_payload_hash(setup_dir: pathlib.Path) -> str:
    """Return the payload SHA-256 recorded in the local attestation file."""

    attestation = _read_sidecar_attestation(setup_dir)
    return str(attestation.get("payload_sha256", "")).lower()


def _sidecars_need_extraction(setup_dir: pathlib.Path) -> bool:
    """Determine whether the embedded sidecar payload must be extracted or refreshed.

    Extraction is triggered when:
    1. An embedded executable payload is available in this build, AND
    2. Any of the following is true:
       - Managed sidecars are missing from the setup directory.
       - The installed sidecars use a legacy folder layout (not executable-sidecar).
       - An explicit update refresh was requested (BACKENDOS_REFRESH_MANAGED_ASSETS=1).
       - The embedded payload SHA-256 does not match the installed payload SHA-256
         (indicating the user updated to a newer gpt_agent.exe).
    """

    embedded_hash = _embedded_executable_payload_hash()
    if not embedded_hash:
        return False

    if not _sidecars_present(setup_dir):
        return True

    if not _sidecars_are_executable(setup_dir):
        return True

    if os.getenv("BACKENDOS_REFRESH_MANAGED_ASSETS", "") == "1":
        return True

    installed_hash = _installed_sidecar_payload_hash(setup_dir)
    if not installed_hash or installed_hash != embedded_hash:
        return True

    for name in ("external_electron", "MCP-Scanner"):
        embedded_tree = _embedded_sidecar_tree_hash(name)
        if embedded_tree:
            manifest = _read_sidecar_manifest(setup_dir / name, "bundle_manifest.json")
            if not isinstance(manifest, dict) or str(manifest.get("tree_sha256", "") or "").lower() != embedded_tree:
                return True

    return False


def _extract_embedded_sidecars(setup_dir: pathlib.Path) -> bool:
    """Lazy-extract the one-EXE payload only on a fresh/missing setup."""

    try:
        import managed_sidecar_payload as payload
    except ImportError:
        print("[FAIL] Lazy sidecar payload is not present in this packaged build")
        return False

    payload_hash = str(getattr(payload, "PAYLOAD_SHA256", "")).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", payload_hash):
        print("[FAIL] Lazy sidecar payload has no valid SHA-256 identity")
        return False

    incoming = setup_dir / f".managed-sidecars.incoming-{uuid.uuid4().hex}"
    try:
        incoming.mkdir(parents=True, exist_ok=False)
        archive_path = incoming / "sidecars.zip"
        digest = hashlib.sha256()
        with archive_path.open("wb") as stream:
            chunks = getattr(payload, "iter_payload_chunks", None)
            if chunks is None:
                chunks = lambda: (getattr(payload, "payload_bytes")(),)
            for chunk in chunks():
                digest.update(chunk)
                stream.write(chunk)
        if digest.hexdigest().lower() != payload_hash:
            print("[FAIL] Lazy sidecar payload SHA-256 verification failed")
            return False

        extract_root = incoming / "payload"
        extract_root.mkdir()
        with zipfile.ZipFile(archive_path) as archive:
            for info in archive.infolist():
                normalized = pathlib.PurePosixPath(info.filename)
                if normalized.is_absolute() or ".." in normalized.parts:
                    print(f"[FAIL] Lazy sidecar payload contains an unsafe path: {info.filename}")
                    return False
                if normalized.parts[:1] not in (("external_electron",), ("MCP-Scanner",)):
                    print(f"[FAIL] Lazy sidecar payload contains an unexpected root: {info.filename}")
                    return False
                if info.is_dir():
                    continue
                archive.extract(info, extract_root)

        for name in ("external_electron", "MCP-Scanner"):
            source = extract_root / name
            destination = setup_dir / name
            if not (source / "bundle_manifest.json").is_file():
                print(f"[FAIL] Lazy sidecar payload is missing {name} manifest")
                return False
            if not _install_staged_managed_tree(source, destination):
                return False
        attestations = _read_sidecar_attestation(setup_dir).get("bundles", {})
        _write_sidecar_attestation(setup_dir, attestations, payload_sha256=payload_hash)
        print("[OK] Lazy sidecar payload extracted beside the EXE.")
        return True
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"[FAIL] Could not extract lazy sidecar payload: {exc}")
        return False
    finally:
        shutil.rmtree(incoming, ignore_errors=True)


def _replace_managed_tree(source_path: pathlib.Path, dest_path: pathlib.Path) -> bool:
    """Replace a BackendOS-owned tree while restoring it if the swap fails."""
    if not source_path.is_dir():
        print(f"[WARN] Managed bundle source not found: {source_path}")
        return False

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    nonce = uuid.uuid4().hex
    incoming = dest_path.parent / f".{dest_path.name}.incoming-{nonce}"
    try:
        shutil.copytree(source_path, incoming)
        return _install_staged_managed_tree(incoming, dest_path)
    except Exception as exc:
        print(f"[FAIL] Could not refresh managed bundle {dest_path.name}: {exc}")
        return False
    finally:
        if incoming.exists():
            shutil.rmtree(incoming, ignore_errors=True)


def _remove_managed_path(path: pathlib.Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _terminate_processes_in_directory(target_dir: pathlib.Path) -> None:
    """Terminate running processes within a directory before replacing it (avoiding WinError 32)."""
    try:
        import psutil
    except ImportError:
        return

    target_resolved = target_dir.resolve()
    target_str = str(target_resolved).lower()
    matched_procs = []

    for proc in psutil.process_iter(["pid", "exe", "cmdline"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            cmdline = " ".join(proc.info.get("cmdline") or []).lower()
            if (exe and (exe == target_str or exe.startswith(target_str + os.sep) or exe.startswith(target_str + "/"))) or target_str in cmdline:
                matched_procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not matched_procs:
        return

    for proc in matched_procs:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    _, still_alive = psutil.wait_procs(matched_procs, timeout=3.0)
    for proc in still_alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


def _atomic_replace_with_retry(src: pathlib.Path, dst: pathlib.Path, max_retries: int = 5, delay: float = 0.2) -> None:
    """Replace path with retry to accommodate transient Windows file release delays."""
    for attempt in range(max_retries):
        try:
            os.replace(src, dst)
            return
        except OSError:
            if attempt == max_retries - 1:
                raise
            time.sleep(delay)


def _install_staged_managed_tree(source_path: pathlib.Path, dest_path: pathlib.Path) -> bool:
    """Install a staged tree and preserve the Scanner's mutable ``.data``."""

    if not source_path.is_dir():
        print(f"[WARN] Managed bundle source not found: {source_path}")
        return False

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    backup = dest_path.parent / f".{dest_path.name}.backup-{uuid.uuid4().hex}"
    moved_old = False
    try:
        if dest_path.exists():
            _terminate_processes_in_directory(dest_path)
            _atomic_replace_with_retry(dest_path, backup)
            moved_old = True
        _atomic_replace_with_retry(source_path, dest_path)

        # Scanner writes its registry under .data after startup.  It is
        # mutable user/runtime state, not part of the executable manifest.
        old_state = backup / ".data"
        new_state = dest_path / ".data"
        if moved_old and old_state.exists() and not new_state.exists():
            os.replace(old_state, new_state)

        if moved_old:
            _remove_managed_path(backup)
            moved_old = False
        print(f"[OK] Refreshed managed bundle: {dest_path.name}")
        return True
    except Exception as exc:
        try:
            if moved_old and backup.exists():
                if dest_path.exists():
                    _remove_managed_path(dest_path)
                os.replace(backup, dest_path)
                moved_old = False
        except OSError:
            pass
        print(f"[FAIL] Could not install managed bundle {dest_path.name}: {exc}")
        return False
    finally:
        if source_path.exists():
            shutil.rmtree(source_path, ignore_errors=True)
        if backup.exists() and not moved_old:
            shutil.rmtree(backup, ignore_errors=True)


SIDECAR_ATTESTATION_FILE = pathlib.Path(".gpt-agent") / "managed-sidecar-attestation.json"
MANAGED_REFRESH_LOCK_FILE = pathlib.Path(".managed-sidecar-refresh.lock")
MANAGED_REFRESH_LOCK_TIMEOUT_SECONDS = 60.0


@contextmanager
def _managed_sidecar_refresh_lock(
    setup_dir: pathlib.Path,
    *,
    timeout: float = MANAGED_REFRESH_LOCK_TIMEOUT_SECONDS,
):
    """Serialize packaged refreshes without leaving a stale process lock.

    The lock is an OS file lock, so a crashed launcher releases it.  The lock
    file itself is deliberately outside ``.gpt-agent`` and is not user state.
    """

    lock_path = pathlib.Path(setup_dir).resolve() / MANAGED_REFRESH_LOCK_FILE
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout))
    with lock_path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        acquired = False
        try:
            while not acquired:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                except (BlockingIOError, OSError) as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"timed out waiting for managed bundle refresh lock: {lock_path}"
                        ) from exc
                    time.sleep(0.1)
            yield
        finally:
            if acquired:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass


def _read_sidecar_manifest(sidecar_root: pathlib.Path, marker_name: str) -> dict | None:
    marker_path = sidecar_root / marker_name
    if not marker_path.is_file():
        return None
    try:
        payload = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _sidecar_inventory(sidecar_name: str, sidecar_root: pathlib.Path) -> dict[str, object]:
    """Build a fast metadata fingerprint without reading bundle contents."""

    sidecar_root = pathlib.Path(sidecar_root).resolve()
    marker = _read_sidecar_manifest(sidecar_root, "bundle_manifest.json")
    if isinstance(marker, dict) and marker.get("artifact_kind") == "executable-sidecar":
        from utils.managed_sidecar_bundle import iter_artifact_files

        files = tuple(iter_artifact_files(sidecar_root))
    elif sidecar_name == "external_electron":
        from utils.electron_bundle_contract import iter_runtime_files

        files = tuple(iter_runtime_files(sidecar_root))
    elif sidecar_name == "MCP-Scanner":
        from utils.mcp_scanner_bundle_contract import iter_runtime_files

        files = tuple(iter_runtime_files(sidecar_root, sidecar_root / "runtime" / "node.exe"))
    else:  # pragma: no cover - internal call contract
        raise ValueError(f"Unsupported managed sidecar: {sidecar_name}")

    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.relative_to(sidecar_root).as_posix()):
        relative = path.relative_to(sidecar_root).as_posix()
        stat = path.stat()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(stat.st_size).encode("ascii"))
        digest.update(b"\0")
        digest.update(str(stat.st_mtime_ns).encode("ascii"))
        digest.update(b"\n")
    return {"file_count": len(files), "inventory_sha256": digest.hexdigest()}


def _read_sidecar_attestation(setup_dir: pathlib.Path) -> dict:
    path = setup_dir / SIDECAR_ATTESTATION_FILE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_sidecar_attestation(
    setup_dir: pathlib.Path,
    attestations: dict[str, dict],
    payload_sha256: str = "",
) -> None:
    path = setup_dir / SIDECAR_ATTESTATION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    current = _read_sidecar_attestation(setup_dir)
    effective_payload_sha = (
        payload_sha256
        or current.get("payload_sha256")
        or _embedded_executable_payload_hash()
    )
    payload_data: dict[str, object] = {
        "schema_version": 1,
        "bundles": attestations,
    }
    if effective_payload_sha:
        payload_data["payload_sha256"] = str(effective_payload_sha).lower()
    temporary = path.with_name(f".{path.name}.incoming-{uuid.uuid4().hex}")
    temporary.write_text(
        json.dumps(payload_data, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _verify_or_use_cached_sidecar(
    setup_dir: pathlib.Path,
    sidecar_name: str,
    sidecar_root: pathlib.Path,
    expected_manifest: dict,
    *,
    strict: bool,
) -> bool:
    """Use a metadata cache on normal starts; full-hash on first/update starts."""

    embedded_tree = _embedded_sidecar_tree_hash(sidecar_name)
    if embedded_tree:
        manifest_tree = str(expected_manifest.get("tree_sha256", "") or "").lower()
        if manifest_tree != embedded_tree:
            print(
                f"[FAIL] Managed sidecar manifest tree_sha256 mismatch with embedded binary trust anchor: "
                f"{sidecar_name} (manifest={manifest_tree!r}, embedded={embedded_tree!r})"
            )
            return False

    attestations = _read_sidecar_attestation(setup_dir).get("bundles", {})
    current_inventory = _sidecar_inventory(sidecar_name, sidecar_root)
    cached = attestations.get(sidecar_name, {}) if isinstance(attestations, dict) else {}
    if (
        not strict
        and isinstance(cached, dict)
        and cached.get("tree_sha256") == expected_manifest.get("tree_sha256")
        and cached.get("file_count") == current_inventory.get("file_count")
        and cached.get("inventory_sha256") == current_inventory.get("inventory_sha256")
    ):
        print(f"[OK] Reused cached managed sidecar: {sidecar_name}")
        return True

    if sidecar_name == "external_electron":
        from utils.electron_bundle_contract import verify_materialized_bundle
    else:
        from utils.mcp_scanner_bundle_contract import verify_materialized_bundle
    if not verify_materialized_bundle(sidecar_root, expected_manifest):
        print(
            f"[FAIL] Managed sidecar verification failed: {sidecar_name} "
            f"at {sidecar_root} (manifest tree_sha256={expected_manifest.get('tree_sha256')!r})"
        )
        return False

    attestations = dict(attestations) if isinstance(attestations, dict) else {}
    attestations[sidecar_name] = {
        "tree_sha256": expected_manifest.get("tree_sha256"),
        **_sidecar_inventory(sidecar_name, sidecar_root),
    }
    _write_sidecar_attestation(setup_dir, attestations)
    print(f"[OK] Fully verified managed sidecar: {sidecar_name}")
    return True


def _managed_sidecar_source(
    setup_dir: pathlib.Path,
    sidecar_name: str,
    marker_name: str,
) -> tuple[pathlib.Path | None, pathlib.Path]:
    """Resolve a source only from an adjacent cache or a source-mode tree.

    Frozen releases must materialize executable sidecars from the attested
    embedded payload.  They never fall back to a legacy source tree hidden in
    the PyInstaller extraction directory.
    """

    destination = setup_dir / sidecar_name
    if _read_sidecar_manifest(destination, marker_name) is not None:
        return destination, destination
    if getattr(sys, "frozen", False):
        return None, destination
    embedded = _bundle_root() / sidecar_name
    if _read_sidecar_manifest(embedded, marker_name) is not None:
        return embedded, destination
    return None, destination


def _refresh_managed_sidecar(
    setup_dir: pathlib.Path,
    sidecar_name: str,
    marker_name: str,
    *,
    strict: bool,
) -> bool:
    source, destination = _managed_sidecar_source(setup_dir, sidecar_name, marker_name)
    if source is None:
        print(f"[FAIL] Managed sidecar is missing: {sidecar_name} at {setup_dir / sidecar_name}")
        return False
    expected = _read_sidecar_manifest(source, marker_name)
    if expected is None:
        print(f"[FAIL] Managed sidecar manifest is invalid: {sidecar_name} at {source / marker_name}")
        return False

    if source != destination:
        if not _replace_managed_tree(source, destination):
            return False
        return _verify_or_use_cached_sidecar(
            setup_dir,
            sidecar_name,
            destination,
            expected,
            strict=True,
        )

    if _verify_or_use_cached_sidecar(
        setup_dir,
        sidecar_name,
        destination,
        expected,
        strict=strict,
    ):
        return True

    # A source-mode build can repair an adjacent managed folder from its
    # checked-out bundle. Frozen releases have no source-tree fallback.
    if getattr(sys, "frozen", False):
        return False
    embedded = _bundle_root() / sidecar_name
    embedded_manifest = _read_sidecar_manifest(embedded, marker_name)
    if embedded_manifest is None or embedded == destination:
        return False
    if not _replace_managed_tree(embedded, destination):
        return False
    return _verify_or_use_cached_sidecar(
        setup_dir,
        sidecar_name,
        destination,
        embedded_manifest,
        strict=True,
    )


def extract_external_electron(setup_dir: pathlib.Path, *, force_refresh: bool = False) -> bool:
    """Verify the adjacent Electron folder, with legacy embedded fallback."""

    try:
        strict = os.getenv("BACKENDOS_REFRESH_MANAGED_ASSETS", "") == "1"
        return _refresh_managed_sidecar(
            setup_dir,
            "external_electron",
            "bundle_manifest.json",
            strict=strict,
        )
    except Exception as exc:
        print(
            f"[FAIL] Error refreshing managed sidecar external_electron at "
            f"{pathlib.Path(setup_dir).resolve() / 'external_electron'}: "
            f"{type(exc).__name__}: {exc}"
        )
        return False


def extract_mcp_scanner(setup_dir: pathlib.Path, *, force_refresh: bool = False) -> bool:
    """Verify the adjacent MCP Scanner folder, with legacy embedded fallback."""

    try:
        strict = os.getenv("BACKENDOS_REFRESH_MANAGED_ASSETS", "") == "1"
        return _refresh_managed_sidecar(
            setup_dir,
            "MCP-Scanner",
            "bundle_manifest.json",
            strict=strict,
        )
    except Exception as exc:
        print(
            f"[FAIL] Error refreshing managed sidecar MCP-Scanner at "
            f"{pathlib.Path(setup_dir).resolve() / 'MCP-Scanner'}: "
            f"{type(exc).__name__}: {exc}"
        )
        return False


def _replace_managed_file(source_path: pathlib.Path, dest_path: pathlib.Path) -> bool:
    """Atomically overwrite one BackendOS-owned runtime file."""
    if not source_path.is_file():
        return True
    temporary = dest_path.with_name(f".{dest_path.name}.incoming-{uuid.uuid4().hex}")
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, temporary)
        os.replace(temporary, dest_path)
        return True
    except OSError as exc:
        print(f"[FAIL] Could not refresh managed file {dest_path.name}: {exc}")
        return False
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def extract_extension_bus(setup_dir: pathlib.Path, *, force_refresh: bool = False) -> bool:
    """Extract the BackendOS-owned Extension bundle to the setup directory."""
    try:
        dest_path = setup_dir / "extension bus"
        if dest_path.exists() and not force_refresh:
            print(f"[INFO] 'extension bus' directory already exists, skipping extraction.")
            return True
        
        # Determine source path
        source_path = _bundle_root() / "extension bus"

        if source_path.exists():
            if force_refresh:
                return _replace_managed_tree(source_path, dest_path)
            shutil.copytree(source_path, dest_path)
            print(f"[OK] Extracted 'extension bus' to: {dest_path}")
            return True
        else:
            print(f"[WARN] 'extension bus' source not found at: {source_path}")
            return False
            
    except Exception as e:
        print(f"[FAIL] Error extracting 'extension bus': {e}")
        return False


def extract_public_docs(setup_dir: pathlib.Path, *, force_refresh: bool = False) -> bool:
    """Extract only the allowlisted customer-facing documentation files."""
    source_root = _bundle_root() / "public_docs"
    if not source_root.is_dir():
        print(f"[FAIL] Public docs source not found at: {source_root}")
        return False

    success = True
    for filename in PUBLIC_DOC_FILES:
        source_path = source_root / filename
        dest_path = setup_dir / filename
        if not source_path.is_file():
            print(f"[FAIL] Required public doc not found: {source_path}")
            success = False
            continue
        if dest_path.exists() and not force_refresh:
            print(f"[INFO] Public doc already exists, skipping: {dest_path.name}")
            continue
        success &= _replace_managed_file(source_path, dest_path)

    if success:
        print("[OK] Extracted public customer documentation.")
    return bool(success)


MANAGED_RUNTIME_FILES = (
    # Build-time global settings baseline; user bridge_settings.json still wins
    # and remains outside this managed replacement list.
    "bridge_settings.default.json",
    "start_backend.bat",
    "start_tunnel.bat",
    "tunnel_status.bat",
    "start_all.bat",
    "stop_all.bat",
    "backend_instance_guard.py",
    "update_tunnel_config.py",
    "update_tailscale_env.py",
    "backend_update_helper.ps1",
    "update_backend.ps1",
    "update_backend.bat",
    "provision_backendos_terminal.ps1",
    "setup_backendos.bat",
    "backend_os_supervisor.py",
    "start_external_electron.bat",
)


def refresh_managed_bundle_assets(setup_dir: pathlib.Path) -> bool:
    """Refresh only files owned by the shipped bundle during an EXE update.

    User-owned config/state such as ``.env``, ``license.json``,
    ``bridge_settings.json``, ``.gpt-agent`` and examples are deliberately not
    part of this transaction.
    """
    setup_dir = pathlib.Path(setup_dir).resolve()
    try:
        with _managed_sidecar_refresh_lock(setup_dir):
            bundle_root = _bundle_root()
            success = True
            # An updated, legacy, or unmaterialized EXE must extract its embedded executable payload.
            # This triggers on:
            # 1. First run (sidecars missing).
            # 2. Legacy bundle migration (folder not executable-sidecar).
            # 3. New EXE version (embedded payload hash differs from installed attestation).
            # 4. Explicit update request (BACKENDOS_REFRESH_MANAGED_ASSETS=1).
            if _sidecars_need_extraction(setup_dir):
                success &= _extract_embedded_sidecars(setup_dir)
            success &= extract_mcp_scanner(setup_dir, force_refresh=True)
            success &= extract_external_electron(setup_dir, force_refresh=True)
            success &= extract_extension_bus(setup_dir, force_refresh=True)
            success &= extract_public_docs(setup_dir, force_refresh=True)
            for relative_name in MANAGED_RUNTIME_FILES:
                success &= _replace_managed_file(bundle_root / relative_name, setup_dir / relative_name)
            success &= _replace_managed_file(
                bundle_root / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif",
                setup_dir / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif",
            )
            if success:
                print("[OK] Refreshed BackendOS-managed bundle assets.")
            else:
                print("[FAIL] Managed bundle refresh completed with one or more failed components.")
            return bool(success)
    except TimeoutError as exc:
        print(f"[FAIL] Managed bundle refresh lock unavailable: {exc}")
        return False


def extract_third_party_examples(setup_dir: pathlib.Path) -> bool:
    """Extract safe third-party plugin/Extension examples for a fresh client."""
    try:
        dest_path = setup_dir / "examples" / "third_party"
        if getattr(sys, "frozen", False):
            source_path = pathlib.Path(sys._MEIPASS) / "examples" / "third_party"
        else:
            source_path = pathlib.Path(__file__).parent / "examples" / "third_party"

        if not source_path.is_dir():
            print(f"[WARN] Third-party examples source not found at: {source_path}")
            return False

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if not dest_path.exists():
            shutil.copytree(source_path, dest_path)
            print(f"[OK] Extracted third-party examples to: {dest_path}")
            return True

        # Preserve user-owned edits while repairing a partial setup directory
        # by copying only sample files that are not present yet.
        added_files = []
        for source_file in source_path.rglob("*"):
            if not source_file.is_file():
                continue
            target_file = dest_path / source_file.relative_to(source_path)
            if target_file.exists():
                continue
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, target_file)
            added_files.append(str(target_file.relative_to(dest_path)))
        if added_files:
            print(f"[OK] Added missing third-party examples to: {dest_path}")
        else:
            print(f"[INFO] Third-party examples already exist: {dest_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error extracting third-party examples: {e}")
        return False

def setup_all_files() -> bool:
    """Generate all setup files"""
    print("=" * 60)
    print("Generating Setup Files")
    print("=" * 60)
    print()
    
    setup_dir = get_setup_dir()
    print(f"Setup directory: {setup_dir}")
    print()
    
    # Reuse the persisted token when verifying/re-running a packaged EXE.
    # Generate a token only for a genuinely new setup directory so .env and
    # client configs always share the same credential.
    token = _read_env_value(setup_dir / ".env", "GPT_AGENT_TOKEN") or generate_token(64)
    if _read_env_value(setup_dir / ".env", "GPT_AGENT_TOKEN"):
        print("Using existing API token from .env.")
    else:
        print("Generated a new API token for this setup directory.")
    print()
    
    # Create files
    success = True
    success &= create_env_file(setup_dir, token)
    # create_openapi_yaml removed
    success &= create_instructions_file(setup_dir, token)
    # Note: public_key.pem not needed - public key is embedded in exe
    success &= create_ngrok_config(setup_dir)
    success &= create_readme_files(setup_dir, token)
    success &= extract_public_docs(setup_dir, force_refresh=True)
    
    # Create batch files
    success &= create_batch_files(setup_dir)
    
    # Create update_tunnel_config.py script
    success &= create_tunnel_config_script(setup_dir)
    
    # Extract extension bus (non-blocking — server works without it)
    ext_ok = extract_extension_bus(setup_dir)
    if not ext_ok:
        print("[INFO] Extension bus sẽ không có trong dist lần này.")
        print("[INFO] Để cài thủ công: load unpacked từ Chrome_Extension repo vào Chrome.")
        # Không set success = False — server vẫn chạy được không cần extension

    examples_ok = extract_third_party_examples(setup_dir)
    if not examples_ok:
        print("[WARN] Third-party examples sẽ không có trong setup directory lần này.")

    print()
    if success:
        print("=" * 60)
        print("[OK] All setup files created successfully!")
        print("=" * 60)
        return True
    else:
        print("=" * 60)
        print("[FAIL] Some files failed to create")
        print("=" * 60)
        return False

if __name__ == "__main__":
    success = setup_all_files()
    sys.exit(0 if success else 1)

