#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Chaos Peripheral Runner - Parallel devices/scan + /health stress test
Tests that kernel survives concurrent peripheral operations
"""
import os
import sys
import time
import threading
import requests
import argparse
import pathlib
from typing import List, Dict, Any
from dotenv import load_dotenv

# Fix encoding
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

load_dotenv()


def get_base_dir() -> pathlib.Path:
    """Get base directory (same logic as app.py)"""
    if getattr(sys, 'frozen', False):
        exe_dir = pathlib.Path(sys.executable).parent.resolve()
        base_dir = exe_dir / ".gpt-agent"
        try:
            base_dir.mkdir(parents=True, exist_ok=True)
            test_file = base_dir / ".test_write"
            test_file.write_text("test")
            test_file.unlink()
            return base_dir
        except (PermissionError, OSError):
            home = pathlib.Path(os.path.expanduser("~"))
            return home / ".gpt-agent"
    else:
        home = pathlib.Path(os.path.expanduser("~"))
        return home / ".gpt-agent"


def get_token() -> str:
    """Get token from env var, local .env, BASE_DIR/.env, or default"""
    # 1. Check env var first (but skip if it's the default token)
    token = os.getenv("GPT_AGENT_TOKEN")
    if token and token != "dev-token-change-me":
        return token
    
    # 2. Check local .env file (project root) - dotenv already loaded, but check explicitly
    local_env = pathlib.Path(".env")
    if local_env.exists():
        try:
            content = local_env.read_text(encoding='utf-8')
            for line in content.split('\n'):
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    if key.strip() == 'GPT_AGENT_TOKEN':
                        token_value = value.strip().strip('"').strip("'")
                        if token_value and token_value != "dev-token-change-me":
                            return token_value
        except Exception:
            pass
    
    # 3. Check BASE_DIR/.env (where server saves generated token)
    base_dir = get_base_dir()
    env_file = base_dir / ".env"
    if env_file.exists():
        try:
            content = env_file.read_text(encoding='utf-8')
            for line in content.split('\n'):
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    if key.strip() == 'GPT_AGENT_TOKEN':
                        token_value = value.strip().strip('"').strip("'")
                        if token_value and token_value != "dev-token-change-me":
                            return token_value
        except Exception:
            pass
    
    # 4. Fallback to default (may fail if server generated new token)
    return os.getenv("GPT_AGENT_TOKEN", "dev-token-change-me")

# Global variables (will be set in main)
BASE_URL = None
TOKEN = None
HEADERS = None


class ChaosResult:
    """Result of chaos test"""
    def __init__(self):
        self.scan_success = 0
        self.scan_failed = 0
        self.health_success = 0
        self.health_failed = 0
        self.errors = []


def run_scan_loop(count: int, result: ChaosResult, job_id: str, base_url: str, headers: dict, 
                  timeout_sec: int = 5, retries: int = 1):
    """Run devices/scan in loop with retry"""
    current_timeout = timeout_sec
    for i in range(count):
        success = False
        for retry in range(retries + 1):
            try:
                resp = requests.post(
                    f"{base_url}/v1/devices/scan",
                    json={"job_id": job_id, "timeout_sec": 2, "max_devices": 10},
                    headers=headers,
                    timeout=current_timeout
                )
                if resp.status_code == 200:
                    result.scan_success += 1
                    success = True
                    break
                else:
                    if retry < retries:
                        time.sleep(0.1 * (retry + 1))  # Backoff
                        continue
                    result.scan_failed += 1
                    if len(result.errors) < 10:  # Limit error list size
                        result.errors.append(f"Scan {i}: HTTP {resp.status_code}")
            except Exception as e:
                if retry < retries:
                    time.sleep(0.1 * (retry + 1))  # Backoff
                    continue
                result.scan_failed += 1
                if len(result.errors) < 10:  # Limit error list size
                    result.errors.append(f"Scan {i}: {str(e)[:100]}")
        
        # Progress reporting every 25% or every 5 requests (whichever is more frequent)
        if (i + 1) % max(1, count // 4) == 0 or (i + 1) % 5 == 0:
            print(f"  Scan progress: {i+1}/{count} ({result.scan_success} success, {result.scan_failed} failed)", flush=True)
        
        # Adaptive: if we're failing a lot, increase timeout slightly (but don't exceed 15s)
        if not success and i > 0 and i % 10 == 0:
            current_timeout = min(current_timeout + 1, 15)


def run_health_loop(count: int, result: ChaosResult, base_url: str, timeout_sec: int = 2, retries: int = 1):
    """Run /health in loop with retry"""
    for i in range(count):
        success = False
        for retry in range(retries + 1):
            try:
                resp = requests.get(f"{base_url}/health", timeout=timeout_sec)
                if resp.status_code == 200:
                    result.health_success += 1
                    success = True
                    break
                else:
                    if retry < retries:
                        time.sleep(0.05 * (retry + 1))  # Short backoff for health
                        continue
                    result.health_failed += 1
                    if len(result.errors) < 10:  # Limit error list size
                        result.errors.append(f"Health {i}: HTTP {resp.status_code}")
            except Exception as e:
                if retry < retries:
                    time.sleep(0.05 * (retry + 1))  # Short backoff
                    continue
                result.health_failed += 1
                if len(result.errors) < 10:  # Limit error list size
                    result.errors.append(f"Health {i}: {str(e)[:100]}")
        
        # Progress reporting every 25% or every 50 requests (whichever is more frequent)
        if (i + 1) % max(1, count // 4) == 0 or (i + 1) % 50 == 0:
            print(f"  Health progress: {i+1}/{count} ({result.health_success} success, {result.health_failed} failed)", flush=True)


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(description="Chaos test: parallel devices/scan + /health")
    parser.add_argument("--scan", type=int, default=20, help="Number of scan requests")
    parser.add_argument("--health", type=int, default=500, help="Number of health requests")
    parser.add_argument("--base-url", default=BASE_URL, help="Base URL")
    parser.add_argument("--token", default=TOKEN, help="Auth token")
    parser.add_argument("--scan-timeout", type=int, default=5, help="Timeout for scan requests (seconds)")
    parser.add_argument("--health-timeout", type=int, default=2, help="Timeout for health requests (seconds)")
    parser.add_argument("--retries", type=int, default=1, help="Number of retries per request")
    parser.add_argument("--threshold", type=float, default=90.0, help="Success rate threshold (percent)")
    
    args = parser.parse_args()
    
    base_url = args.base_url or os.getenv("GPT_AGENT_URL", "http://localhost:3210")
    token = args.token or get_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    
    print("=" * 70)
    print("CHAOS PERIPHERAL TEST")
    print("=" * 70)
    print(f"Base URL: {base_url}")
    print(f"Scan requests: {args.scan}")
    print(f"Health requests: {args.health}")
    print()
    
    # Create job for scan
    try:
        resp = requests.post(
            f"{base_url}/v1/jobs",
            json={"goal": "chaos_peripheral_test"},
            headers=headers,
            timeout=5
        )
        if resp.status_code != 200:
            print(f"[FAIL] Failed to create job: HTTP {resp.status_code}")
            sys.exit(1)
        job_id = resp.json()["job_id"]
    except Exception as e:
        print(f"[FAIL] Failed to create job: {e}")
        sys.exit(1)
    
    result = ChaosResult()
    start = time.time()
    
    # Run in parallel with retry support
    scan_thread = threading.Thread(target=run_scan_loop, 
                                   args=(args.scan, result, job_id, base_url, headers, 
                                         args.scan_timeout, args.retries))
    health_thread = threading.Thread(target=run_health_loop, 
                                     args=(args.health, result, base_url, 
                                           args.health_timeout, args.retries))
    
    scan_thread.start()
    health_thread.start()
    
    # Wait with timeout protection
    max_duration = 300  # 5 minutes max
    scan_thread.join(timeout=max_duration)
    health_thread.join(timeout=max_duration)
    
    # Check if threads are still alive (timeout occurred)
    if scan_thread.is_alive() or health_thread.is_alive():
        print(f"\n[WARN] Test exceeded {max_duration}s, stopping threads...")
        # Threads will finish naturally, but we report what we have
    
    duration_ms = int((time.time() - start) * 1000)
    
    # Results
    print("Results:")
    print(f"  Scan: {result.scan_success} success, {result.scan_failed} failed")
    print(f"  Health: {result.health_success} success, {result.health_failed} failed")
    print(f"  Duration: {duration_ms}ms")
    
    if result.errors:
        print(f"\nSample errors (first 5):")
        for err in result.errors[:5]:
            print(f"  - {err}")
    
    # Calculate success rates
    scan_total = result.scan_success + result.scan_failed
    health_total = result.health_success + result.health_failed
    
    scan_rate = (result.scan_success / scan_total * 100) if scan_total > 0 else 0
    health_rate = (result.health_success / health_total * 100) if health_total > 0 else 0
    
    print(f"\nSuccess rates:")
    print(f"  Scan: {scan_rate:.1f}%")
    print(f"  Health: {health_rate:.1f}%")
    
    # Pass if both >= threshold (adaptive based on environment)
    passed = scan_rate >= args.threshold and health_rate >= args.threshold
    
    if passed:
        print(f"\n[OK] Chaos test passed (scan: {scan_rate:.1f}%, health: {health_rate:.1f}%)")
        sys.exit(0)
    else:
        print(f"\n[FAIL] Chaos test failed (scan: {scan_rate:.1f}%, health: {health_rate:.1f}%, threshold: {args.threshold}%)")
        sys.exit(1)


if __name__ == "__main__":
    main()

