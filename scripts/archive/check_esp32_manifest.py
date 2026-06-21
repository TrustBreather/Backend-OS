#!/usr/bin/env python3
"""
Quick script to check if ESP32 manifest is loaded
"""
import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))

from device_plane.utils.connector_manifest import get_manifest_loader

loader = get_manifest_loader()
manifests = loader.list_manifests(eligible_only=True)

print("="*80)
print("CONNECTOR MANIFESTS LOADED")
print("="*80)
print(f"\nTotal manifests: {len(manifests)}")
print("\nManifest IDs:")
for manifest_id in sorted(manifests):
    manifest = loader.get_manifest(manifest_id, eligible_only=True)
    if manifest:
        rejected = manifest.get("_rejected", False)
        status = "❌ REJECTED" if rejected else "✅ ELIGIBLE"
        print(f"  {status}: {manifest_id}")
        if rejected:
            reason = manifest.get("_rejection_reason", "Unknown")
            print(f"    Reason: {reason}")

# Check specifically for ESP32
esp32_manifests = [m for m in manifests if "esp32" in m.lower()]
print(f"\nESP32 manifests: {len(esp32_manifests)}")
for m in esp32_manifests:
    print(f"  - {m}")
