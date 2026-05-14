"""
Generate license file for testing (requires private key)
This is for development/testing only. Production licenses should be generated securely.
"""
import sys
import base64
import json
from pathlib import Path
from datetime import datetime, timedelta

def generate_test_license():
    """
    Generate a test license file.
    NOTE: This requires the private key to sign the license.
    In production, licenses should be generated on a secure server.
    """
    print("=" * 60)
    print("License Generator (Test/Development)")
    print("=" * 60)
    print()
    print("WARNING: This is for testing only!")
    print("Production licenses must be generated with the private key.")
    print()
    
    # License data (can include expiration, machine ID, etc.)
    license_data = {
        "issued": datetime.now().isoformat(),
        "expires": (datetime.now() + timedelta(days=365)).isoformat(),
        "version": "1.0",
        "type": "test"
    }
    
    data_str = json.dumps(license_data, sort_keys=True)
    data_bytes = data_str.encode('utf-8')
    
    print("License data:")
    print(json.dumps(license_data, indent=2))
    print()
    
    # In production, this would be signed with the private key
    # For testing, we'll create an unsigned license (will fail verification)
    print("NOTE: This license is NOT signed and will fail verification.")
    print("You need the private key to generate a valid license.")
    print()
    
    # Create license file (unsigned - for testing structure only)
    # NOTE: Use license.json format to match auth_verifier.py
    license_path = Path("license.json")
    
    # Format: JSON with payload and sig (matching auth_verifier.py expectations)
    # For unsigned test license, signature is placeholder
    license_json = {
        "payload": license_data,
        "sig": base64.b64encode(b"UNSIGNED_TEST").decode('utf-8')
    }
    
    license_path.write_text(
        json.dumps(license_json, indent=2, ensure_ascii=False),
        encoding='utf-8'
    )
    
    print(f"Created test license file: {license_path}")
    print()
    print("This license will FAIL verification because it's not properly signed.")
    print("Contact support to get a valid license file.")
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

