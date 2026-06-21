#!/usr/bin/env python3
"""
Serial Port Monitor - Capture serial port output for N seconds
Used by serial connector for log capture
"""
import sys
import argparse
import time
import serial
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Monitor serial port and save output")
    parser.add_argument("--port", required=True, help="Serial port (e.g., COM3, /dev/ttyUSB0)")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate (default: 115200)")
    parser.add_argument("--seconds", type=int, default=10, help="Capture duration in seconds (default: 10)")
    parser.add_argument("--out", required=True, help="Output file path")
    
    args = parser.parse_args()
    
    try:
        # Open serial port
        ser = serial.Serial(
            port=args.port,
            baudrate=args.baud,
            timeout=1.0
        )
        
        output_file = Path(args.out)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        
        start_time = time.time()
        captured_data = []
        
        print(f"[pyserial_monitor] Capturing from {args.port} at {args.baud} baud for {args.seconds} seconds...", file=sys.stderr)
        
        while time.time() - start_time < args.seconds:
            if ser.in_waiting > 0:
                data = ser.read(ser.in_waiting)
                try:
                    text = data.decode('utf-8', errors='replace')
                    captured_data.append(text)
                except Exception:
                    captured_data.append(f"[BINARY_DATA:{len(data)}_bytes]\n")
            
            time.sleep(0.1)  # Small delay to avoid CPU spin
        
        ser.close()
        
        # Write captured data to file
        with output_file.open('w', encoding='utf-8') as f:
            f.write(''.join(captured_data))
        
        print(f"[pyserial_monitor] Saved {len(''.join(captured_data))} characters to {args.out}", file=sys.stderr)
        sys.exit(0)
        
    except serial.SerialException as e:
        print(f"[ERROR] Serial port error: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"[ERROR] Unexpected error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
