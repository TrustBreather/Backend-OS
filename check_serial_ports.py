#!/usr/bin/env python3
"""
Check serial ports to see if ESP32 is connected
"""
import sys
import pathlib

print("="*80)
print("CHECKING SERIAL PORTS FOR ESP32")
print("="*80)

try:
    import serial.tools.list_ports
    ports = serial.tools.list_ports.comports()
    
    print(f"\nFound {len(ports)} serial port(s):\n")
    
    esp32_ports = []
    for port in ports:
        description = port.description or ""
        manufacturer = port.manufacturer or ""
        hwid = port.hwid or ""
        
        is_esp32 = (
            "esp32" in description.lower() or
            "esp32" in manufacturer.lower() or
            "esp32" in hwid.lower() or
            "ch340" in description.lower() or
            "cp210" in description.lower() or
            "ftdi" in description.lower() or
            "silicon" in manufacturer.lower()
        )
        
        print(f"  Port: {port.device}")
        print(f"    Description: {description}")
        print(f"    Manufacturer: {manufacturer}")
        print(f"    VID: {port.vid:04x}" if port.vid else "    VID: N/A")
        print(f"    PID: {port.pid:04x}" if port.pid else "    PID: N/A")
        print(f"    HWID: {hwid}")
        print(f"    ESP32 Match: {'✅ YES' if is_esp32 else '❌ NO'}")
        print()
        
        if is_esp32:
            esp32_ports.append(port)
    
    if esp32_ports:
        print(f"\n✅ Found {len(esp32_ports)} potential ESP32 port(s):")
        for port in esp32_ports:
            print(f"  - {port.device}: {port.description}")
    else:
        print("\n⚠️  No ESP32 ports found")
        print("   Make sure ESP32 is connected via USB/Serial")
        print("   Common ESP32 USB-to-Serial chips:")
        print("     - CH340 (0x1a86)")
        print("     - CP210x (0x10c4)")
        print("     - FTDI (0x0403)")
        
except ImportError:
    print("\n❌ pyserial not installed")
    print("   Install with: pip install pyserial")
    print("\n   Trying alternative method...")
    
    # Try Windows COM ports
    if sys.platform == "win32":
        import subprocess
        try:
            result = subprocess.run(
                ["powershell", "-Command", "Get-WmiObject Win32_PnPEntity | Where-Object {$_.Name -like '*COM*'} | Select-Object Name, Status"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                print("\nWindows COM ports:")
                print(result.stdout)
        except:
            pass
