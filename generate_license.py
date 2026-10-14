"""
Generate license file for testing (requires private key)
"""
import sys
import argparse
import base64
import json
import time
from pathlib import Path

LICENSE_VALIDITY_DAYS = 365


def build_test_license_payload(hdid: str, issued_at: int | None = None) -> dict:
    """Build a test payload using the same expiry contract as the verifier."""
    normalized_hdid = hdid.strip() if isinstance(hdid, str) else ""
    if not normalized_hdid or normalized_hdid.upper() == "SKIP":
        raise ValueError("A real HDID is required; SKIP is not a valid license identity")

    issued_timestamp = int(time.time()) if issued_at is None else issued_at
    if isinstance(issued_timestamp, bool) or not isinstance(issued_timestamp, int):
        raise ValueError("issued_at must be an integer Unix timestamp")

    return {
        "issued_at": issued_timestamp,
        "expires_at": issued_timestamp + LICENSE_VALIDITY_DAYS * 24 * 60 * 60,
        "version": "1.0",
        "type": "test",
        "hdid": normalized_hdid,
        "max_devices": 1,
    }


def generate_test_license(hdid: str):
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

    license_data = build_test_license_payload(hdid)
    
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
    parser = argparse.ArgumentParser(description="Generate a signed test license")
    parser.add_argument(
        "--hdid",
        required=True,
        help="Hardware ID to bind the generated license to; SKIP is rejected",
    )
    args = parser.parse_args()

    try:
        generate_test_license(args.hdid)
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
