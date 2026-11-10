"""
License verification using Ed25519 public key
Compatible with license.json format from license generator
"""
import os
import sys
import json
import base64
import hashlib
import time
import threading
from pathlib import Path
from typing import Optional, Tuple, Dict, Any

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.exceptions import InvalidSignature
    CRYPTO_AVAILABLE = True
except ImportError:
    CRYPTO_AVAILABLE = False

# Public key (Ed25519)
PUBLIC_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEA31KKCjNi0ToowbbWJm76jc7UGGctZ6o/lOp32g1WeuY=
-----END PUBLIC KEY-----"""

def get_license_path() -> Path:
    """Get path to license file (license.json format)"""
    if getattr(sys, 'frozen', False):
        # Running as exe
        base_dir = Path(sys.executable).parent
    else:
        # Running as script
        base_dir = Path(__file__).parent
    
    return base_dir / "license.json"

def canonicalize_json(data: Dict[str, Any]) -> bytes:
    """Canonicalize JSON for consistent verification (same as issuer)"""
    return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')

def load_public_key():
    """Load the immutable embedded Ed25519 trust anchor.

    The verification key is intentionally not configurable at runtime. Reading
    it from an environment variable or a neighboring file would let a process
    owner replace the trust anchor and then accept licenses signed by an
    attacker-controlled key.
    """
    if not CRYPTO_AVAILABLE:
        return None
    
    try:
        public_key = serialization.load_pem_public_key(
            PUBLIC_KEY_PEM.encode('utf-8')
        )
        if not isinstance(public_key, ed25519.Ed25519PublicKey):
            print("ERROR: Public key is not Ed25519")
            return None
        return public_key
    except Exception as e:
        print(f"Error loading public key: {e}")
        return None

def verify_signature(payload: Dict[str, Any], signature_b64: str, public_key: ed25519.Ed25519PublicKey) -> bool:
    """Verify license signature"""
    if not CRYPTO_AVAILABLE:
        return False
    
    try:
        signature = base64.b64decode(signature_b64)
        canonical = canonicalize_json(payload)
        public_key.verify(signature, canonical)
        return True
    except InvalidSignature:
        return False
    except Exception as e:
        print(f"Error verifying signature: {e}")
        return False

def read_license_file() -> Optional[Dict[str, Any]]:
    """Read license file (JSON format)"""
    license_path = get_license_path()
    
    if not license_path.exists():
        return None
    
    try:
        with open(license_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"Error reading license file: {e}")
        return None

def verify_license_file() -> Tuple[bool, Optional[str]]:
    """
    Verify license file (signature + expiry + HDID)
    Returns: (is_valid, error_message)
    """
    if not CRYPTO_AVAILABLE:
        return False, "cryptography library not available"
    
    license_data = read_license_file()
    if license_data is None:
        return False, "License file not found or invalid format"
    
    # Check structure
    if "payload" not in license_data or "sig" not in license_data:
        return False, "Invalid license format: missing payload or signature"
    
    payload = license_data["payload"]
    signature_b64 = license_data["sig"]
    
    # Load public key
    public_key = load_public_key()
    if public_key is None:
        return False, "Failed to load public key"
    
    # Verify signature
    if not verify_signature(payload, signature_b64, public_key):
        return False, "Invalid license signature"
    
    # Expiry is mandatory and must use the issuer/verifier Unix-timestamp
    # contract. Silently accepting a missing or legacy `expires` field would
    # turn a malformed license into a non-expiring license.
    expires_at = payload.get("expires_at")
    if expires_at is None:
        return False, "License missing required expires_at"
    if isinstance(expires_at, bool) or not isinstance(expires_at, int):
        return False, "License expires_at must be a Unix timestamp"

    current_time = get_trusted_time()
    if current_time >= int(expires_at):
        return False, f"License expired (expired at {expires_at})"
    
    # Check HDID; production licenses must be bound to a real machine ID.
    license_hdid = payload.get("hdid")
    if not isinstance(license_hdid, str) or not license_hdid.strip():
        return False, "License missing HDID. License phải có HDID để đảm bảo chỉ chạy trên máy đã đăng ký."

    if license_hdid.strip().upper() == "SKIP":
        # Keep an explicitly marked development workflow possible, but fail
        # closed for missing, production, staging, or any other environment.
        environment = os.getenv("ENVIRONMENT", "production").strip().lower()
        if environment != "development":
            return False, "License HDID=SKIP is only allowed in explicit development"
    else:
        try:
            current_hdid = generate_hdid()
            if license_hdid != current_hdid:
                return False, f"HDID mismatch: License không khớp với máy này.\n- Expected: {license_hdid}\n- Actual:   {current_hdid}\nLicense chỉ dùng được trên máy đã đăng ký."
        except Exception as e:
            # FIX: Make HDID check mandatory - fail verification if HDID check fails
            return False, f"HDID verification failed: {e}. License không thể verify hardware ID."
    
    # License is valid
    return True, "License verified successfully"

def get_machine_guid_windows() -> Optional[str]:
    """Get Windows Machine GUID from registry"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            if value:
                return str(value).strip()
    except Exception:
        pass
    
    # Fallback to subprocess if winreg fails
    try:
        import subprocess
        result = subprocess.run(
            ['reg', 'query', r'HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Cryptography', '/v', 'MachineGuid'],
            capture_output=True,
            text=True,
            timeout=2
        )
        if result.returncode == 0:
            for line in result.stdout.split('\n'):
                if 'MachineGuid' in line:
                    parts = line.split()
                    if len(parts) >= 3:
                        return parts[-1].strip()
    except Exception:
        pass
    return None

def get_dmi_field_windows(field: str) -> Optional[str]:
    """Get DMI field using WMI on Windows"""
    try:
        import subprocess
        if field == 'product_uuid':
            result = subprocess.run(
                ['wmic', 'csproduct', 'get', 'UUID'],
                capture_output=True,
                text=True,
                timeout=2
            )
            if result.returncode == 0:
                for line in result.stdout.split('\n'):
                    line = line.strip()
                    if line and line != 'UUID' and '{' in line:
                        return line.strip('{}')
        elif field == 'board_serial':
            result = subprocess.run(
                ['wmic', 'baseboard', 'get', 'SerialNumber'],
                capture_output=True,
                text=True,
                timeout=2
            )
            if result.returncode == 0:
                for line in result.stdout.split('\n'):
                    line = line.strip()
                    if line and line != 'SerialNumber':
                        return line
    except Exception:
        pass
    return None

def get_primary_mac_windows() -> Optional[str]:
    """Get primary MAC address on Windows"""
    try:
        import csv
        import subprocess
        result = subprocess.run(
            ['getmac', '/fo', 'csv', '/nh'],
            capture_output=True,
            text=True,
            timeout=2
        )
        if result.returncode == 0:
            for line in result.stdout.split('\n'):
                if line.strip():
                    parts = next(csv.reader([line]))
                    if parts:
                        mac = parts[0].strip()
                        if mac and mac != 'N/A' and '-' in mac:
                            return mac.replace('-', ':').upper()
    except Exception:
        pass
    return None

def _update_and_get_local_time(current_time: int) -> int:
    """Read/update local time watermark to prevent clock rollback"""
    try:
        base_dir = get_license_path().parent
        time_file = base_dir / ".time_watermark"
        
        stored_time = 0
        if time_file.exists():
            try:
                stored_time = int(time_file.read_text(encoding='utf-8').strip())
            except Exception:
                pass
                
        # If current time is less than stored, clock was rolled back
        final_time = max(current_time, stored_time)
        
        # Update watermark
        if final_time > stored_time:
            try:
                time_file.write_text(str(final_time), encoding='utf-8')
            except Exception:
                pass
                
        return final_time
    except Exception:
        return current_time

def get_trusted_time() -> int:
    """
    Get trusted time from NTP server (to prevent system clock manipulation)
    Falls back to system time if NTP unavailable
    """
    try:
        # Try NTP first (most secure)
        import socket
        import struct
        
        # NTP request to pool.ntp.org
        ntp_server = 'pool.ntp.org'
        ntp_port = 123
        
        # NTP protocol (simplified - just get time)
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.settimeout(2)
        
        # NTP packet (48 bytes)
        ntp_packet = bytearray(48)
        ntp_packet[0] = 0x1b  # NTP version 3, client mode
        
        try:
            client.sendto(ntp_packet, (ntp_server, ntp_port))
            data, _ = client.recvfrom(48)
            
            # Extract timestamp from NTP response (bytes 40-43)
            ntp_time = struct.unpack('!I', data[40:44])[0]
            # NTP epoch is 1900-01-01, Unix epoch is 1970-01-01 (2208988800 seconds difference)
            unix_time = ntp_time - 2208988800
            client.close()
            return _update_and_get_local_time(int(unix_time))
        except (socket.timeout, socket.error, OSError):
            client.close()
            raise
    except Exception:
        # Fallback to online time API
        try:
            import requests
            response = requests.get('https://worldtimeapi.org/api/timezone/UTC', timeout=2)
            if response.status_code == 200:
                unix_time = response.json().get('unixtime')
                if unix_time:
                    return _update_and_get_local_time(int(unix_time))
        except Exception:
            pass
        
        # Final fallback: system time (with warning)
        system_time = int(time.time())
        # Warn if system time seems suspiciously old (before 2020)
        if system_time < 1577836800:  # 2020-01-01
            print("WARNING: System time appears incorrect. License verification may be compromised.")
        return _update_and_get_local_time(system_time)

# CACHE FOR PERFORMANCE
_CACHED_HDID = None

def generate_hdid() -> str:
    """
    Generate HDID (Hardware ID) for Windows
    Uses same method as extracted_codebase_21/backend/license/hdid.py
    (CACHED for performance)
    """
    global _CACHED_HDID
    if _CACHED_HDID:
        return _CACHED_HDID

    import platform
    components = []
    
    if platform.system() == 'Windows':
        # Machine GUID is the primary Windows identity. Keep fallback probes out
        # of the normal path so slow WMI/getmac calls cannot change the HDID.
        machine_guid = get_machine_guid_windows()
        if machine_guid:
            components.append(f"machine_id:{machine_guid}")
        else:
            # Fallback hardware probes for unusual Windows environments.
            product_uuid = get_dmi_field_windows('product_uuid')
            if product_uuid:
                components.append(f"product_uuid:{product_uuid}")

            board_serial = get_dmi_field_windows('board_serial')
            if board_serial:
                components.append(f"board_serial:{board_serial}")

            primary_mac = get_primary_mac_windows()
            if primary_mac:
                components.append(f"mac:{primary_mac}")
    
    if not components:
        # Fallback to basic machine info
        try:
            import uuid
            node = uuid.getnode()
            components.append(f"fallback_mac:{node:012x}")
        except:
            raise RuntimeError("Could not collect any hardware identifiers for HDID generation")
    
    # Normalize: sort and join
    normalized = '|'.join(sorted(components))
    
    # Hash to 64 hex characters
    _CACHED_HDID = hashlib.sha256(normalized.encode('utf-8')).hexdigest()
    return _CACHED_HDID

# SESSION STATE (Protected by obfuscation)
_SESSION_TOKEN = None
_SESSION_VERIFY_LOCK = threading.Lock()
_SESSION_VERIFY_CACHE = None


def _session_verify_cache_ttl_seconds() -> float:
    """Return a bounded session-auth lease, disabled when explicitly zero."""

    try:
        configured = float(os.getenv("BACKENDOS_SESSION_VERIFY_CACHE_SECONDS", "60"))
    except (TypeError, ValueError):
        configured = 60.0
    return max(0.0, min(60.0, configured))


def _license_file_fingerprint():
    """Return a cheap change fence without caching license verification itself."""

    try:
        stat = get_license_path().stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def _clear_session_verify_cache() -> None:
    global _SESSION_VERIFY_CACHE
    with _SESSION_VERIFY_LOCK:
        _SESSION_VERIFY_CACHE = None

def set_session_token(token: str):
    """Set the authoritative session token (called by app.py on startup)"""
    global _SESSION_TOKEN
    _SESSION_TOKEN = token
    _clear_session_verify_cache()

def verify_session(incoming_token: str) -> Tuple[bool, str]:
    """
    Multi-layered verification:
    1. Token match
    2. License signature
    3. Expiry
    4. Hardware ID (HDID) binding
    """
    # Layer 1: Token verification
    if not _SESSION_TOKEN:
        return False, "System integrity error: Session token not initialized"
    
    if incoming_token != _SESSION_TOKEN:
        return False, "Invalid authentication token (Layer 1 Fail)"
    
    # Layer 2-4: License verification. Keep verify_license_file() uncached for
    # direct license checks, but coalesce the high-frequency request boundary
    # behind a short, fingerprinted lease. Electron polls/heartbeats several
    # workers concurrently; without this single-flight boundary every request
    # performed blocking NTP/HTTPS trusted-time work and accumulated threads.
    global _SESSION_VERIFY_CACHE
    fingerprint = _license_file_fingerprint()
    now = time.monotonic()
    ttl = _session_verify_cache_ttl_seconds()
    with _SESSION_VERIFY_LOCK:
        cached = _SESSION_VERIFY_CACHE
        if (
            ttl > 0
            and cached is not None
            and cached[0] == incoming_token
            and cached[1] == fingerprint
            and now - cached[2] < ttl
        ):
            is_valid, message = cached[3], cached[4]
        else:
            is_valid, message = verify_license_file()
            if ttl > 0:
                _SESSION_VERIFY_CACHE = (incoming_token, fingerprint, now, is_valid, message)
    if not is_valid:
        return False, f"License integrity error: {message} (Layer 2-4 Fail)"
    
    return True, "Session and License verified successfully"

def check_license() -> Tuple[bool, str]:
    """
    Check license validity
    Returns: (is_valid, message)
    """
    return verify_license_file()

if __name__ == "__main__":
    # Test license verification
    is_valid, message = check_license()
    print(f"License check: {message}")
    sys.exit(0 if is_valid else 1)

