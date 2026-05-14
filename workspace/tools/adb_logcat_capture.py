#!/usr/bin/env python3
"""
ADB Logcat Capture - Capture Android logcat for N seconds
Used by ADB connector for log capture
"""
import sys
import argparse
import subprocess
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Capture Android logcat")
    parser.add_argument("--serial", help="Device serial number (optional, if multiple devices)")
    parser.add_argument("--seconds", type=int, default=10, help="Capture duration in seconds (default: 10)")
    parser.add_argument("--out", required=True, help="Output file path")
    parser.add_argument("--clear", action="store_true", help="Clear logcat buffer before capture")
    
    args = parser.parse_args()
    
    try:
        # Build adb command
        adb_cmd = ["adb"]
        if args.serial:
            adb_cmd.extend(["-s", args.serial])
        
        # Check if device is connected
        check_cmd = adb_cmd + ["devices"]
        result = subprocess.run(check_cmd, capture_output=True, text=True, timeout=5)
        if result.returncode != 0:
            print(f"[ERROR] ADB not available or failed: {result.stderr}", file=sys.stderr)
            sys.exit(1)
        
        if args.serial:
            if args.serial not in result.stdout:
                print(f"[ERROR] Device {args.serial} not found", file=sys.stderr)
                sys.exit(1)
        else:
            # Check if at least one device is connected
            lines = [l for l in result.stdout.strip().split('\n') if '\tdevice' in l]
            if not lines:
                print("[ERROR] No Android devices connected", file=sys.stderr)
                sys.exit(1)
        
        output_file = Path(args.out)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        
        # Clear buffer if requested
        if args.clear:
            print("[adb_logcat_capture] Clearing logcat buffer...", file=sys.stderr)
            clear_cmd = adb_cmd + ["logcat", "-c"]
            subprocess.run(clear_cmd, capture_output=True, timeout=5)
        
        # Start logcat capture
        print(f"[adb_logcat_capture] Capturing logcat for {args.seconds} seconds...", file=sys.stderr)
        
        logcat_cmd = adb_cmd + ["logcat", "-v", "time"]
        
        start_time = time.time()
        with output_file.open('w', encoding='utf-8', errors='replace') as f:
            process = subprocess.Popen(
                logcat_cmd,
                stdout=f,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1
            )
            
            # Wait for specified duration
            try:
                process.wait(timeout=args.seconds)
            except subprocess.TimeoutExpired:
                # Timeout is expected - kill process after duration
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        
        elapsed = time.time() - start_time
        print(f"[adb_logcat_capture] Captured {elapsed:.1f} seconds of logcat to {args.out}", file=sys.stderr)
        
        if process.returncode and process.returncode != -15:  # -15 is SIGTERM (expected)
            print(f"[WARN] Logcat process exited with code {process.returncode}", file=sys.stderr)
            if process.stderr:
                print(f"[WARN] stderr: {process.stderr.read()}", file=sys.stderr)
        
        sys.exit(0)
        
    except FileNotFoundError:
        print("[ERROR] ADB command not found. Make sure Android SDK platform-tools is in PATH", file=sys.stderr)
        sys.exit(1)
    except subprocess.TimeoutExpired:
        print("[ERROR] ADB command timed out", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"[ERROR] Unexpected error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
