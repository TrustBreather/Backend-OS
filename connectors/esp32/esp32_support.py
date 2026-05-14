"""
ESP32 Generic Connector Support
Thin connector pattern: returns plan steps for kernel to execute
Real implementation using esptool.py and pyserial
"""
import os
import sys
from typing import Dict, Any, List, Optional

def _find_serial_ports() -> Dict[str, Any]:
    """
    Find available serial ports (cross-platform)
    Returns plan to list serial ports (plan-only compliant)
    """
    if sys.platform == "win32":
        # Windows: Use PowerShell to list COM ports (via plan)
        plan = [{
            "id": "list_com_ports",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell",
                "command": "Get-PnpDevice -Class Ports | Where-Object {$_.Status -eq 'OK'} | Select-Object -ExpandProperty FriendlyName | ForEach-Object { if ($_ -match 'COM(\\d+)') { $matches[1] } } | ForEach-Object { \"COM$_\" }",
                "timeout_sec": 5
            }
        }]
    else:
        # Linux/macOS: List /dev/tty* devices (via Python script, cross-platform)
        script = r"""
import glob
import os
import sys

ports = []
# Try common serial port patterns
patterns = ["/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyS*", "/dev/cu.*"]
for pattern in patterns:
    ports.extend(glob.glob(pattern))

# Filter to existing ports
ports = [p for p in ports if os.path.exists(p)]

# Print one per line
for port in ports:
    print(port)
"""
        plan = [{
            "id": "list_serial_ports",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": 5
            }
        }]
    
    return {
        "plan": plan,
        "output": {
            "ports": []  # Will be parsed from stdout
        },
        "evidence": {},
        "suggested_next": "continue"
    }

def _detect_esp32_port(ports: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Detect ESP32 port from available serial ports
    Returns plan to detect ESP32 port (plan-only compliant, cross-platform)
    """
    # Cross-platform Python script to detect ESP32 port
    # Uses pyserial to list ports and esptool to detect ESP32
    script = r"""
import sys
import re
import subprocess
try:
    from serial.tools import list_ports
    ports = [p.device for p in list_ports.comports()]
except ImportError:
    # Fallback: try to list ports manually
    import os
    ports = []
    if sys.platform == "win32":
        # Windows: try COM ports
        import glob
        ports = glob.glob("COM*")
    else:
        # Linux/macOS: try /dev/tty*
        import glob
        ports = glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyS*")
    
    # Filter valid ports
    ports = [p for p in ports if os.path.exists(p)]

# Try each port with esptool
for port in ports:
    try:
        # Use python -m esptool to avoid PATH issues
        result = subprocess.run(
            [sys.executable, "-m", "esptool", "--port", port, "chip_id"],
            capture_output=True,
            text=True,
            timeout=6
        )
        output = (result.stdout or "") + (result.stderr or "")
        if re.search(r"Chip is", output, re.IGNORECASE):
            print(port)
            sys.exit(0)
    except (subprocess.TimeoutExpired, FileNotFoundError, Exception):
        continue

# No ESP32 found
print("")
"""
    
    return {
        "plan": [{
            "id": "detect_esp32_port",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": 15
            }
        }],
        "output": {
            "port": None  # Will be parsed from stdout
        },
        "evidence": {},
        "suggested_next": "continue"
    }

def read_info(port: Optional[str] = None) -> Dict[str, Any]:
    """
    Read ESP32 device information using esptool.py
    Returns plan with esptool commands to read chip info
    
    Args:
        port: Serial port (e.g., 'COM5', '/dev/ttyUSB0'). If None, auto-detect.
    
    Returns:
        Dict with plan steps and output structure
    """
    # Auto-detect port if not provided (plan-only compliant)
    if not port:
        # Get detection plan from helper
        detect_plan_result = _detect_esp32_port()
        port_detection_plan = detect_plan_result.get("plan", [])
        
        # Add read info steps after port detection (use ${port} template)
        read_plan = [
            {
                "id": "read_chip_id",
                "kind": "cmd_run",
                "spec": {
                    "shell": "powershell" if os.name == "nt" else "bash",
                    "command": "esptool.py --port ${port} chip_id",
                    "timeout_sec": 10
                }
            },
            {
                "id": "read_flash_id",
                "kind": "cmd_run",
                "spec": {
                    "shell": "powershell" if os.name == "nt" else "bash",
                    "command": "esptool.py --port ${port} flash_id",
                    "timeout_sec": 10
                }
            }
        ]
        
        return {
            "plan": port_detection_plan + read_plan,
            "output": {
                "port": None,  # Will be parsed from detection plan
                "chip_model": "ESP32",  # Will be parsed from esptool output
                "chip_revision": None,  # Will be parsed from esptool output
                "free_heap": None  # Requires serial monitor or AT command
            },
            "evidence": {},
            "suggested_next": "continue"
        }
    
    # Real implementation: Use esptool.py to read chip info
    plan = [
        {
            "id": "read_chip_id",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": f"esptool.py --port {port} chip_id",
                "timeout_sec": 10
            }
        },
        {
            "id": "read_flash_id",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": f"esptool.py --port {port} flash_id",
                "timeout_sec": 10
            }
        }
    ]
    
    return {
        "plan": plan,
        "output": {
            "port": port,
            "chip_model": "ESP32",  # Will be parsed from esptool output
            "chip_revision": None,  # Will be parsed from esptool output
            "free_heap": None  # Requires serial monitor or AT command
        },
        "evidence": {},
        "suggested_next": "continue"
    }

def send_command(command: str, port: Optional[str] = None, timeout_sec: int = 5, baud: int = 115200) -> Dict[str, Any]:
    """
    Send command to ESP32 via serial using pyserial or direct serial access
    Returns plan with serial command
    
    Args:
        command: Command to send (e.g., AT command)
        port: Serial port (e.g., 'COM5', '/dev/ttyUSB0'). If None, auto-detect.
        timeout_sec: Timeout in seconds
        baud: Baud rate (default: 115200)
    
    Returns:
        Dict with plan steps and output structure
    """
    # Auto-detect port if not provided (plan-only compliant)
    if not port:
        # Get detection plan from helper
        detect_plan_result = _detect_esp32_port()
        port_detection_plan = detect_plan_result.get("plan", [])
        
        # Add send command step after port detection (use ${port} template)
        send_plan = [{
            "id": "send_esp32_command",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": f"""
import serial
import sys
port = '${{port}}'
baud = {baud}
cmd = '{command}'
try:
    ser = serial.Serial(port, baud, timeout={timeout_sec})
    ser.write(cmd.encode() + b'\\r\\n')
    response = ser.read(1024).decode('utf-8', errors='ignore')
    ser.close()
    print(response)
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
""",
                "timeout_sec": timeout_sec + 2
            }
        }]
        
        return {
            "plan": port_detection_plan + send_plan,
            "output": {
                "command": command,
                "port": None,  # Will be parsed from detection plan
                "baud": baud,
                "response": "",  # Will be captured from stdout
                "success": True
            },
            "evidence": {},
            "suggested_next": "continue"
        }
    
    # Real implementation: Use pyserial or direct serial access
    # For cross-platform, use Python script with pyserial
    if sys.platform == "win32":
        # Windows: Use PowerShell with .NET SerialPort or Python script
        script = f"""
import serial
import sys
port = '{port}'
baud = {baud}
cmd = '{command}'
try:
    ser = serial.Serial(port, baud, timeout={timeout_sec})
    ser.write(cmd.encode() + b'\\r\\n')
    response = ser.read(1024).decode('utf-8', errors='ignore')
    ser.close()
    print(response)
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "send_esp32_command",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": timeout_sec + 2
            }
        }]
    else:
        # Linux/macOS: Use Python script with pyserial
        script = f"""
import serial
import sys
port = '{port}'
baud = {baud}
cmd = '{command}'
try:
    ser = serial.Serial(port, baud, timeout={timeout_sec})
    ser.write(cmd.encode() + b'\\r\\n')
    response = ser.read(1024).decode('utf-8', errors='ignore')
    ser.close()
    print(response)
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "send_esp32_command",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": timeout_sec + 2
            }
        }]
    
    return {
        "plan": plan,
        "output": {
            "command": command,
            "port": port,
            "baud": baud,
            "response": "",  # Will be captured from stdout
            "success": True
        },
        "evidence": {},
        "suggested_next": "continue"
    }

def flash_firmware(port: str, file_path: str, baud: int = 115200, chip_type: str = "esp32") -> Dict[str, Any]:
    """
    Flash firmware binary to ESP32 using esptool.py
    Returns plan with esptool flash command
    
    Args:
        port: Serial port (e.g., 'COM5', '/dev/ttyUSB0')
        file_path: Path to firmware binary (.bin file)
        baud: Baud rate for flashing (default: 115200)
        chip_type: Chip type (esp32, esp8266, arduino)
    
    Returns:
        Dict with plan steps and output structure
    """
    # Real implementation: Use esptool.py to flash firmware
    plan = [
        {
            "id": "erase_flash",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": f"esptool.py --port {port} --baud {baud} erase_flash",
                "timeout_sec": 30
            }
        },
        {
            "id": "flash_firmware",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": f"esptool.py --port {port} --baud {baud} --chip {chip_type} write_flash 0x1000 {file_path}",
                "timeout_sec": 60
            }
        },
        {
            "id": "verify_flash",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": f"esptool.py --port {port} --baud {baud} --chip {chip_type} verify_flash 0x1000 {file_path}",
                "timeout_sec": 60
            }
        }
    ]
    
    return {
        "plan": plan,
        "output": {
            "flashed": True,  # Will be determined from exit codes
            "port": port,
            "file_path": file_path,
            "baud": baud,
            "chip_type": chip_type
        },
        "evidence": {
            "flash_stdout": "Will be captured from esptool output"
        },
        "suggested_next": "continue"
    }

def monitor_serial(port: str, baud: int = 115200, seconds: int = 10, output_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Monitor serial port output and save to artifact
    Returns plan with serial monitor command
    
    Args:
        port: Serial port (e.g., 'COM5', '/dev/ttyUSB0')
        baud: Baud rate (default: 115200)
        seconds: Duration to monitor in seconds (default: 10)
        output_path: Path to save serial log (default: workspace/artifacts/serial_log.txt)
    
    Returns:
        Dict with plan steps and output structure
    """
    if not output_path:
        output_path = "workspace/artifacts/serial_log.txt"
    
    # Real implementation: Use pyserial to monitor serial output
    if sys.platform == "win32":
        script = f"""
import serial
import time
import sys
port = '{port}'
baud = {baud}
duration = {seconds}
output_path = '{output_path}'
try:
    ser = serial.Serial(port, baud, timeout=1)
    lines = []
    start_time = time.time()
    while time.time() - start_time < duration:
        if ser.in_waiting:
            line = ser.readline().decode('utf-8', errors='ignore')
            lines.append(line)
            print(line, end='')
        time.sleep(0.1)
    ser.close()
    # Write to file
    with open(output_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f'\\nSaved {{len(lines)}} lines to {{output_path}}')
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "monitor_serial",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": seconds + 5
            }
        }]
    else:
        script = f"""
import serial
import time
import sys
port = '{port}'
baud = {baud}
duration = {seconds}
output_path = '{output_path}'
try:
    ser = serial.Serial(port, baud, timeout=1)
    lines = []
    start_time = time.time()
    while time.time() - start_time < duration:
        if ser.in_waiting:
            line = ser.readline().decode('utf-8', errors='ignore')
            lines.append(line)
            print(line, end='')
        time.sleep(0.1)
    ser.close()
    # Write to file
    with open(output_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f'\\nSaved {{len(lines)}} lines to {{output_path}}')
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "monitor_serial",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": seconds + 5
            }
        }]
    
    return {
        "plan": plan,
        "output": {
            "log_path": output_path,
            "port": port,
            "baud": baud,
            "seconds": seconds,
            "lines_collected": 0  # Will be parsed from output
        },
        "evidence": {
            "serial_log_file": output_path
        },
        "suggested_next": "continue"
    }

def enter_bootloader(port: str) -> Dict[str, Any]:
    """
    Put ESP32 into bootloader mode using DTR/RTS control
    Returns plan with bootloader entry command
    
    Args:
        port: Serial port (e.g., 'COM5', '/dev/ttyUSB0')
    
    Returns:
        Dict with plan steps and output structure
    """
    # Real implementation: Use pyserial to control DTR/RTS
    if sys.platform == "win32":
        script = f"""
import serial
import time
import sys
port = '{port}'
try:
    ser = serial.Serial(port, 115200)
    # Enter bootloader: Set DTR low, RTS low
    ser.dtr = False
    ser.rts = False
    time.sleep(0.1)
    ser.dtr = True
    ser.rts = True
    ser.close()
    print('Bootloader mode entered')
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "enter_bootloader",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": 5
            }
        }]
    else:
        script = f"""
import serial
import time
import sys
port = '{port}'
try:
    ser = serial.Serial(port, 115200)
    # Enter bootloader: Set DTR low, RTS low
    ser.dtr = False
    ser.rts = False
    time.sleep(0.1)
    ser.dtr = True
    ser.rts = True
    ser.close()
    print('Bootloader mode entered')
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "enter_bootloader",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": 5
            }
        }]
    
    return {
        "plan": plan,
        "output": {
            "entered": True,
            "port": port
        },
        "evidence": {},
        "suggested_next": "continue"
    }

def reset_board(port: str) -> Dict[str, Any]:
    """
    Reset ESP32 board using DTR/RTS control
    Returns plan with reset command
    
    Args:
        port: Serial port (e.g., 'COM5', '/dev/ttyUSB0')
    
    Returns:
        Dict with plan steps and output structure
    """
    # Real implementation: Use pyserial to reset board
    if sys.platform == "win32":
        script = f"""
import serial
import time
import sys
port = '{port}'
try:
    ser = serial.Serial(port, 115200)
    # Reset: Toggle DTR
    ser.dtr = False
    time.sleep(0.1)
    ser.dtr = True
    ser.close()
    print('Board reset')
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "reset_board",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": 5
            }
        }]
    else:
        script = f"""
import serial
import time
import sys
port = '{port}'
try:
    ser = serial.Serial(port, 115200)
    # Reset: Toggle DTR
    ser.dtr = False
    time.sleep(0.1)
    ser.dtr = True
    ser.close()
    print('Board reset')
except Exception as e:
    print(f'ERROR: {{e}}', file=sys.stderr)
    sys.exit(1)
"""
        plan = [{
            "id": "reset_board",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "command": script,
                "timeout_sec": 5
            }
        }]
    
    return {
        "plan": plan,
        "output": {
            "reset": True,
            "port": port
        },
        "evidence": {},
        "suggested_next": "continue"
    }
