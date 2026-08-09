"""
Generate license file for testing (requires private key)
"""
import sys
import base64
import json
from pathlib import Path
from datetime import datetime, timedelta

def generate_test_license():
    """
    Generate a test license file signed by the real private key.
    """
    print("=" * 60)
    print("License Generator (Test/Development)")
    print("=" * 60)
    print()
    
    # Load private key
    try:
        from cryptography.hazmat.primitives import serialization
        key_path = Path(__file__).parent / "license_private_key.pem"
        with open(key_path, "rb") as f:
            private_key = serialization.load_pem_private_key(f.read(), password=None)
    except Exception as e:
        print(f"Error loading private key: {e}. Please ensure license_private_key.pem exists.")
        return None

    # License data (can include expiration, machine ID, etc.)
    license_data = {
        "issued": datetime.now().isoformat(),
        "expires": (datetime.now() + timedelta(days=365)).isoformat(),
        "version": "1.0",
        "type": "test",
        "hdid": "SKIP",  # Bỏ qua check HDID cho mục đích test nội bộ
        "max_devices": 99
    }
    
    print("License payload:")
    print(json.dumps(license_data, indent=2))
    print()
    
    # Canonicalize and sign exactly like the verifier expects
    canonical = json.dumps(license_data, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    signature = private_key.sign(canonical)
    
    license_path = Path("license.json")
    
    # Format: JSON with payload and sig (matching auth_verifier.py expectations)
    license_json = {
        "payload": license_data,
        "sig": base64.b64encode(signature).decode('utf-8')
    }
    
    license_path.write_text(
        json.dumps(license_json, indent=2, ensure_ascii=False),
        encoding='utf-8'
    )
    
    print(f"Created signed test license file: {license_path}")
    print()
    return license_path

if __name__ == "__main__":
    try:
        generate_test_license()
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
