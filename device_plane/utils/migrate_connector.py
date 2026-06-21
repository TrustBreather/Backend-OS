#!/usr/bin/env python3
"""Migrate connector manifest from v0.0 to v0.1"""
import sys
import pathlib
import yaml
from device_plane.utils.connector_migrator import ManifestMigrator

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python migrate_connector.py <input_file> [output_file]")
        sys.exit(1)
    
    input_file = pathlib.Path(sys.argv[1])
    if not input_file.exists():
        print(f"Error: File not found: {input_file}")
        sys.exit(1)
    
    # Load input
    with open(input_file, 'r', encoding='utf-8') as f:
        data = yaml.safe_load(f)
    
    # Detect and migrate
    version = ManifestMigrator.detect_version(data)
    print(f"Detected version: {version}")
    
    if version == "v0.0":
        migrated = ManifestMigrator.migrate_v0_to_v1(data)
        print("Migrated to v0.1")
    elif version == "v0.1":
        migrated = data
        print("Already v0.1")
    else:
        print(f"Error: Unknown version format")
        sys.exit(1)
    
    # Output
    if len(sys.argv) >= 3:
        output_file = pathlib.Path(sys.argv[2])
    else:
        output_file = input_file.parent / f"{input_file.stem}.v1.yaml"
    
    with open(output_file, 'w', encoding='utf-8') as f:
        yaml.dump(migrated, f, default_flow_style=False, sort_keys=False, allow_unicode=True)
    
    print(f"Output written to: {output_file}")

