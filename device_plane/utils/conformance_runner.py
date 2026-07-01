"""
Conformance Runner CLI - Run conformance tests against Backend-OS kernel
"""
import os
import sys
import json
import time
import uuid
import pathlib
import argparse
from typing import Dict, Any, List, Optional
from datetime import datetime
import requests

class ConformanceRunner:
    """Run conformance tests"""
    
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip('/')
        self.token = token
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        })
        self.run_id = str(uuid.uuid4())
        self.start_time = None
        self.test_results = []
    
    def run_suite(self, suite_path: pathlib.Path, pack_path: Optional[pathlib.Path] = None) -> Dict[str, Any]:
        """Run a test suite"""
        self.start_time = time.time()
        
        # Load suite
        with open(suite_path, 'r', encoding='utf-8') as f:
            suite = json.load(f)
        
        # Preflight
        if not self._preflight():
            return {
                "run_id": self.run_id,
                "suite_id": suite.get("suite_id", "unknown"),
                "status": "FAILED",
                "error": "Preflight failed - cannot reach kernel"
            }
        
        # Validate pack locally if provided
        if pack_path:
            validation_result = self._validate_pack(pack_path)
            if validation_result.get("status") != "PASS":
                return {
                    "run_id": self.run_id,
                    "suite_id": suite.get("suite_id", "unknown"),
                    "status": "FAILED",
                    "error": "Pack validation failed",
                    "validation": validation_result
                }
        
        # Run tests
        defaults = suite.get("defaults", {})
        for test in suite.get("tests", []):
            if test.get("requires_hardware") and not getattr(self, 'hardware_mode', False):
                continue  # Skip hardware tests if not in hardware mode
            
            result = self._run_test(test, defaults, pack_path)
            self.test_results.append(result)
        
        # Build report
        end_time = time.time()
        passed = sum(1 for r in self.test_results if r.get("status") == "PASS")
        failed = sum(1 for r in self.test_results if r.get("status") == "FAIL")
        
        return {
            "run_id": self.run_id,
            "suite_id": suite.get("suite_id", "unknown"),
            "runner_version": "1.0.0",
            "base_url": self.base_url,
            "pack_path": str(pack_path) if pack_path else None,
            "started_at": datetime.utcnow().isoformat() + "Z",
            "ended_at": datetime.utcnow().isoformat() + "Z",
            "duration_ms": int((end_time - self.start_time) * 1000),
            "summary": {
                "passed": passed,
                "failed": failed,
                "skipped": len(suite.get("tests", [])) - passed - failed
            },
            "tests": self.test_results
        }
    
    def _preflight(self) -> bool:
        """Check if kernel is reachable"""
        try:
            response = self.session.get(f"{self.base_url}/health", timeout=2)
            return response.status_code == 200
        except Exception:  # noqa: BLE001 — broad catch intentional
            return False
    
    def _validate_pack(self, pack_path: pathlib.Path) -> Dict[str, Any]:
        """Validate pack locally (schema validation)"""
        from canonical_pipeline import CanonicalPipeline
        
        try:
            pipeline = CanonicalPipeline(packs_dir=pack_path.parent)
            graph = pipeline.process_all()
            
            # Check for errors
            total_errors = sum(len(pack.errors) for pack in graph.packs)
            if total_errors > 0:
                return {
                    "status": "FAIL",
                    "errors": [e.dict() for pack in graph.packs for e in pack.errors]
                }
            
            return {
                "status": "PASS",
                "connectors_valid": sum(len(pack.connectors) for pack in graph.packs),
                "playbooks_valid": sum(len(pack.playbooks) for pack in graph.packs),
                "verbs_valid": sum(len(pack.verbs) for pack in graph.packs)
            }
        except Exception as e:
            return {
                "status": "FAIL",
                "error": str(e)
            }
    
    def _run_test(self, test: Dict[str, Any], defaults: Dict[str, Any], pack_path: Optional[pathlib.Path]) -> Dict[str, Any]:
        """Run a single test"""
        test_start = time.time()
        job_id = None
        device_id = None
        
        # Setup
        setup = test.get("setup", {})
        if setup.get("create_job"):
            job_id = self._create_job(defaults.get("job_policy", {}))
        
        if setup.get("scan_once") and job_id:
            scan_result = self._devices_scan(job_id, defaults.get("scan_filters", {}))
            if scan_result and scan_result.get("devices"):
                device_id = scan_result["devices"][0].get("device_id")
        
        # Run steps
        step_results = []
        prev_responses = {}
        
        for i, step in enumerate(test.get("steps", [])):
            step_result = self._run_step(step, job_id, device_id, defaults, prev_responses)
            step_results.append(step_result)
            prev_responses[f"prev{i}"] = step_result.get("response", {})
            prev_responses["prev"] = step_result.get("response", {})
            if i >= 1:
                prev_responses["prev2"] = prev_responses.get(f"prev{i-1}", {})
        
        # Check expectations
        status = "PASS"
        errors = []
        for step_result in step_results:
            if not self._check_expectations(step_result.get("expect", {}), step_result.get("response", {})):
                status = "FAIL"
                errors.append(f"Step {step_result.get('index')} failed expectations")
        
        test_end = time.time()
        
        return {
            "id": test.get("id"),
            "kind": test.get("kind"),
            "title": test.get("title"),
            "status": status,
            "duration_ms": int((test_end - test_start) * 1000),
            "job_id": job_id,
            "device_id": device_id,
            "steps": step_results,
            "artifacts": [],
            "evidence_checks": [],
            "errors": errors
        }
    
    def _run_step(self, step: Dict[str, Any], job_id: Optional[str], device_id: Optional[str], 
                  defaults: Dict[str, Any], prev_responses: Dict[str, Any]) -> Dict[str, Any]:
        """Run a single test step"""
        step_start = time.time()
        call = step.get("call")
        args = self._resolve_template(step.get("args", {}), job_id, device_id, defaults, prev_responses)
        
        # Select device if needed
        if step.get("select_device") == "first" and device_id:
            args["device_id"] = device_id
        
        response = None
        if call == "validate_pack":
            # Local validation
            pack_path = pathlib.Path(args.get("pack_path", ""))
            validation = self._validate_pack(pack_path)
            response = validation
        elif call == "devices_scan":
            response = self._devices_scan(args.get("job_id"), args.get("filters", {}))
        elif call == "devices_capabilities":
            response = self._devices_capabilities(args.get("job_id"), args.get("device_id"))
        elif call == "devices_exec":
            response = self._devices_exec(args.get("job_id"), args.get("device_id"), 
                                        args.get("verb_id"), args.get("params", {}), 
                                        args.get("approval_token"))
        elif call == "approve":
            response = self._approve(args.get("job_id"), args.get("approval_token"), args.get("approved", True))
        
        step_end = time.time()
        
        return {
            "index": len(prev_responses),
            "call": call,
            "status": "PASS" if response else "FAIL",
            "duration_ms": int((step_end - step_start) * 1000),
            "request": args,
            "response_excerpt": self._excerpt_response(response) if response else None,
            "response": response
        }
    
    def _resolve_template(self, obj: Any, job_id: Optional[str], device_id: Optional[str],
                          defaults: Dict[str, Any], prev_responses: Dict[str, Any]) -> Any:
        """Resolve template variables"""
        if isinstance(obj, dict):
            return {k: self._resolve_template(v, job_id, device_id, defaults, prev_responses) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._resolve_template(item, job_id, device_id, defaults, prev_responses) for item in obj]
        elif isinstance(obj, str):
            # Template resolution
            if obj == "{{job_id}}":
                return job_id
            elif obj == "{{device_id}}":
                return device_id
            elif obj.startswith("{{defaults."):
                key = obj[11:-2]
                parts = key.split(".")
                value = defaults
                for part in parts:
                    value = value.get(part, {}) if isinstance(value, dict) else None
                return value
            elif obj.startswith("{{prev"):
                # Extract path like "prev.response.approval_token" or "prev2.response.approval_token"
                inner = obj[2:-2]  # Remove {{ and }}
                if inner.startswith("prev"):
                    # Handle prev, prev2, etc.
                    if inner.startswith("prev2"):
                        ref_key = "prev2"
                        path = inner[5:].lstrip(".")
                    elif inner.startswith("prev"):
                        ref_key = "prev"
                        path = inner[4:].lstrip(".")
                    else:
                        return obj
                    
                    current = prev_responses.get(ref_key, {})
                    if path:
                        for p in path.split("."):
                            if isinstance(current, dict):
                                current = current.get(p, {})
                            else:
                                return None
                    return current
            return obj
        return obj
    
    def _check_expectations(self, expect: Dict[str, Any], response: Dict[str, Any]) -> bool:
        """Check if response matches expectations"""
        for key, expected_value in expect.items():
            if key == "response.status":
                if response.get("status") != expected_value:
                    return False
            elif key == "min_devices":
                if len(response.get("devices", [])) < expected_value:
                    return False
            elif key == "must_include_verbs":
                capabilities = response.get("capabilities", [])
                verb_ids = [c.get("verb_id") for c in capabilities]
                for verb_id in expected_value:
                    if verb_id not in verb_ids:
                        return False
            elif key == "must_have_field":
                if expected_value not in response:
                    return False
        return True
    
    def _create_job(self, policy: Dict[str, Any]) -> Optional[str]:
        """Create a job"""
        try:
            response = self.session.post(
                f"{self.base_url}/v1/jobs",
                json={"goal": "conformance_test", "policy": policy},
                timeout=5
            )
            if response.status_code == 200:
                return response.json().get("job_id")
        except Exception:  # noqa: BLE001 — broad catch intentional
            pass
        return None
    
    def _devices_scan(self, job_id: str, filters: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Scan devices"""
        try:
            response = self.session.post(
                f"{self.base_url}/v1/devices/scan",
                json={"job_id": job_id, "filters": filters},
                timeout=10
            )
            if response.status_code == 200:
                return response.json()
        except Exception:  # noqa: BLE001 — broad catch intentional
            pass
        return None
    
    def _devices_capabilities(self, job_id: str, device_id: str) -> Optional[Dict[str, Any]]:
        """Get device capabilities"""
        try:
            response = self.session.get(
                f"{self.base_url}/v1/devices/{device_id}/capabilities",
                params={"job_id": job_id},
                timeout=5
            )
            if response.status_code == 200:
                return response.json()
        except Exception:  # noqa: BLE001 — broad catch intentional
            pass
        return None
    
    def _devices_exec(self, job_id: str, device_id: str, verb_id: str, params: Dict[str, Any], 
                     approval_token: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Execute device verb"""
        try:
            payload = {
                "job_id": job_id,
                "verb_id": verb_id,
                "params": params
            }
            if approval_token:
                payload["approval_token"] = approval_token
            
            response = self.session.post(
                f"{self.base_url}/v1/devices/{device_id}/exec",
                json=payload,
                timeout=30
            )
            if response.status_code == 200:
                return response.json()
        except Exception:  # noqa: BLE001 — broad catch intentional
            pass
        return None
    
    def _approve(self, job_id: str, approval_token: str, approved: bool) -> Optional[Dict[str, Any]]:
        """Approve action"""
        try:
            response = self.session.post(
                f"{self.base_url}/v1/approve",
                json={"job_id": job_id, "approval_token": approval_token, "approved": approved},
                timeout=5
            )
            if response.status_code == 200:
                return response.json()
        except Exception:  # noqa: BLE001 — broad catch intentional
            pass
        return None
    
    def _excerpt_response(self, response: Dict[str, Any]) -> Dict[str, Any]:
        """Create excerpt of response for report"""
        excerpt = {}
        if "status" in response:
            excerpt["status"] = response["status"]
        if "devices" in response:
            excerpt["devices_count"] = len(response["devices"])
        if "capabilities" in response:
            excerpt["verbs_found"] = [c.get("verb_id") for c in response["capabilities"]]
        return excerpt

def main():
    """CLI entry point"""
    parser = argparse.ArgumentParser(description="Backend-OS Conformance Runner")
    parser.add_argument("--base-url", required=True, help="Kernel base URL")
    parser.add_argument("--token", required=True, help="Bearer token")
    parser.add_argument("--suite", required=True, help="Test suite JSON file")
    parser.add_argument("--pack", help="Pack directory path")
    parser.add_argument("--hardware", action="store_true", help="Enable hardware tests")
    parser.add_argument("--report", help="Output report JSON file")
    parser.add_argument("--junit", help="Output JUnit XML file")
    parser.add_argument("--fail-fast", action="store_true", help="Stop on first failure")
    
    args = parser.parse_args()
    
    runner = ConformanceRunner(args.base_url, args.token)
    runner.hardware_mode = args.hardware
    
    suite_path = pathlib.Path(args.suite)
    pack_path = pathlib.Path(args.pack) if args.pack else None
    
    report = runner.run_suite(suite_path, pack_path)
    
    # Write report
    if args.report:
        with open(args.report, 'w', encoding='utf-8') as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
    
    # Print summary
    summary = report.get("summary", {})
    print(f"Tests: {summary.get('passed', 0)} passed, {summary.get('failed', 0)} failed, {summary.get('skipped', 0)} skipped")
    
    # Exit code
    if summary.get("failed", 0) > 0:
        sys.exit(2)
    sys.exit(0)

if __name__ == "__main__":
    main()

