#!/usr/bin/env python3
"""
Script để force reload connector manifests trong server
"""
import requests
import os
from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.getenv("BASE_URL", "http://localhost:3210")
GPT_AGENT_TOKEN = os.getenv("GPT_AGENT_TOKEN", "")

if not GPT_AGENT_TOKEN:
    print("⚠️  GPT_AGENT_TOKEN not found")
    sys.exit(1)

HEADERS = {
    "Authorization": f"Bearer {GPT_AGENT_TOKEN}",
    "Content-Type": "application/json"
}

# Gọi scan devices - điều này sẽ trigger reload manifests trong DeviceManager
print("="*80)
print("FORCE RELOAD MANIFESTS VIA DEVICE SCAN")
print("="*80)

# Tạo job
print("\n[1] Creating job...")
response = requests.post(
    f"{BASE_URL}/v1/jobs",
    headers=HEADERS,
    json={"goal": "Force reload manifests"}
)
job_id = response.json().get("job_id")
print(f"  ✅ Job ID: {job_id}")

# Scan devices - điều này sẽ load manifests mới
print("\n[2] Scanning devices (this will reload manifests)...")
response = requests.post(
    f"{BASE_URL}/v1/devices/scan",
    headers=HEADERS,
    json={"job_id": job_id}
)

data = response.json()
devices = data.get("devices", [])

print(f"\n📊 Scan Results:")
print(f"  Status: {data.get('status')}")
print(f"  Devices found: {len(devices)}")

esp32_devices = []
for device in devices:
    device_id = device.get("device_id") or device.get("id", "")
    connector_id = device.get("connector", {}).get("id") if isinstance(device.get("connector"), dict) else device.get("connector_id", "")
    
    is_esp32 = "esp32" in device_id.lower() or "esp32" in connector_id.lower()
    
    if is_esp32:
        esp32_devices.append(device)
        print(f"\n  🎯 ESP32 Device Found:")
        print(f"    ID: {device_id}")
        print(f"    Name: {device.get('display_name') or device.get('name', 'N/A')}")
        print(f"    Connector: {connector_id}")
        print(f"    Transport: {device.get('transport', 'unknown')}")
    else:
        print(f"\n  📱 Other Device:")
        print(f"    ID: {device_id}")
        print(f"    Connector: {connector_id}")

if esp32_devices:
    print(f"\n✅ Found {len(esp32_devices)} ESP32 device(s)!")
else:
    print(f"\n⚠️  No ESP32 devices found")
    print("   Make sure:")
    print("   1. ESP32 is connected (COM5)")
    print("   2. Manifest esp32.generic.yaml exists")
    print("   3. pyserial is installed")

print("\n" + "="*80)
