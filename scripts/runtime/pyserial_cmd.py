#!/usr/bin/env python3
"""
Serial Port Command - Send command over serial and capture response
Used by serial connector for command execution
"""
import sys
import argparse
import time
import serial
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser(description="Send command over serial and capture output")
    parser.add_argument("--port", required=True, help="Serial port (e.g., COM3, /dev/ttyUSB0)")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate (default: 115200)")
    parser.add_argument("--cmd", required=True, help="Command to send")
    parser.add_argument("--expect", help="Expected response pattern (regex)")
    parser.add_argument("--timeout", type=int, default=5, help="Timeout in seconds (default: 5)")
    parser.add_argument("--out", required=True, help="Output file path")
    
    args = parser.parse_args()
    
    try:
        # Open serial port
        ser = serial.Serial(
            port=args.port,
            baudrate=args.baud,
            timeout=1.0
        )
        
        # Clear any existing data
        ser.reset_input_buffer()
        time.sleep(0.5)
        
        output_file = Path(args.out)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        
        # Send command (add newline if not present)
        command = args.cmd
        if not command.endswith('\n'):
            command += '\n'
        
        print(f"[pyserial_cmd] Sending command: {args.cmd}", file=sys.stderr)
        ser.write(command.encode('utf-8'))
        ser.flush()
        
        # Wait for response
        start_time = time.time()
        captured_data = []
        pattern_found = False
        
        if args.expect:
            pattern = re.compile(args.expect)
        
        while time.time() - start_time < args.timeout:
            if ser.in_waiting > 0:
                data = ser.read(ser.in_waiting)
                try:
                    text = data.decode('utf-8', errors='replace')
                    captured_data.append(text)
                    
                    # Check for expected pattern
                    if args.expect and not pattern_found:
                        full_text = ''.join(captured_data)
                        if pattern.search(full_text):
                            pattern_found = True
                            print(f"[pyserial_cmd] Expected pattern found: {args.expect}", file=sys.stderr)
                            # Continue reading for a bit more after pattern match
                            time.sleep(0.5)
                            if ser.in_waiting > 0:
                                additional = ser.read(ser.in_waiting).decode('utf-8', errors='replace')
                                captured_data.append(additional)
                            break
                    
                    # If no pattern expected, read for a short duration after last data
                    if not args.expect and time.time() - start_time > 1.0:
                        # Wait for more data, but timeout if idle
                        time.sleep(0.3)
                        if ser.in_waiting == 0:
                            break
                except Exception as e:
                    print(f"[WARN] Decode error: {e}", file=sys.stderr)
                    captured_data.append(f"[BINARY_DATA:{len(data)}_bytes]\n")
            
            time.sleep(0.1)
        
        ser.close()
        
        # Write captured data to file
        output_text = ''.join(captured_data)
        with output_file.open('w', encoding='utf-8') as f:
            f.write(output_text)
        
        if args.expect and not pattern_found:
            print(f"[WARN] Expected pattern '{args.expect}' not found within timeout", file=sys.stderr)
            sys.exit(1)
        
        print(f"[pyserial_cmd] Saved {len(output_text)} characters to {args.out}", file=sys.stderr)
        sys.exit(0)
        
    except serial.SerialException as e:
        print(f"[ERROR] Serial port error: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"[ERROR] Unexpected error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
