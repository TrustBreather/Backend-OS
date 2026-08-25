#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Simple CLI tool to get HDID (Hardware ID)
For customers to generate their HDID and send to vendor
"""
import sys
import os
import hashlib
import subprocess
import platform
from pathlib import Path
from typing import Optional

def configure_windows_console_encoding():
    """Fix Windows console encoding when running as a CLI."""
    try:
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
    except:
        pass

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

def generate_hdid() -> str:
    """
    Generate HDID (Hardware ID) for Windows
    """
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
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()

def main():
    if sys.platform == 'win32':
        configure_windows_console_encoding()

    print("=" * 60)
    print("HDID Generator - GPT Agent")
    print("=" * 60)
    print()
    print("Tool này dùng để lấy HDID (Hardware ID) của máy bạn.")
    print("Gửi HDID này cho nhà cung cấp để nhận file license.json")
    print()
    print("-" * 60)
    print()
    
    try:
        hdid = generate_hdid()
        print("HDID của bạn:")
        print()
        print("  " + hdid)
        print()
        print("-" * 60)
        print()
        print("Vui lòng:")
        print("  1. Copy HDID ở trên")
        print("  2. Gửi HDID cho nhà cung cấp (email/zalo/...)")
        print("  3. Nhận file license.json từ nhà cung cấp")
        print("  4. Đặt file license.json cạnh file gpt_agent.exe (cùng thư mục)")
        print()
        
        # Pause before exit (Windows)
        if sys.platform == 'win32':
            try:
                input("Nhấn Enter để đóng...")
            except:
                import time
                time.sleep(3)
        
        return 0
    except Exception as e:
        print(f"Lỗi: Không thể tạo HDID: {e}")
        print()
        if sys.platform == 'win32':
            print("Kiểm tra quyền đọc:")
            print(r"  - Registry: HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Cryptography")
            print("  - WMI: wmic csproduct get UUID")
            print("  - Network: getmac command")
        return 1

if __name__ == '__main__':
    sys.exit(main())

