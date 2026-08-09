import sys
import time
import json
from pathlib import Path

# Add generator tools path
sys.path.insert(0, r"C:\Users\NCO\OneDrive\Desktop\tools\license-generator")

from backend.license.issuer import create_license, save_license, load_private_key

def main():
    private_key_path = r"c:\Users\NCO\OneDrive\Desktop\backend-mcp\backend-os-kernel\license_private_key.pem"
    private_key = load_private_key(private_key_path)

    # Customer HDID
    hdid = "f485405941fa5e431f21beaf6e9e72ad4235ece15948ee66c78640d3769ecbec"
    customer = "VIP Customer"
    expires_at = int(time.time()) + 365 * 24 * 3600
    license_id = "lic-vip-001"
    features = {
        "share_enabled": True,
        "pro_templates": True
    }
    max_devices = 1

    license_data = create_license(
        hdid=hdid,
        customer=customer,
        expires_at=expires_at,
        private_key=private_key,
        license_id=license_id,
        features=features,
        max_devices=max_devices,
        notes="Generated for customer f485..."
    )

    # Save to customer_license.json in the root directory
    save_path = r"c:\Users\NCO\OneDrive\Desktop\backend-mcp\backend-os-kernel\customer_license.json"
    save_license(license_data, save_path)
    print(f"Customer license generated and saved to {save_path}")
    
    # Read and print the JSON so I can show it to the user
    with open(save_path, 'r', encoding='utf-8') as f:
        print(f.read())

if __name__ == "__main__":
    main()
