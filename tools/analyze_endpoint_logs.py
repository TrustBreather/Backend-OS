#!/usr/bin/env python3
"""
Analyze endpoint test logs for errors and issues
"""
import json
import sys
from pathlib import Path
from typing import Dict, Any, List
from datetime import datetime

def analyze_json_results(json_file: Path) -> Dict[str, Any]:
    """Analyze JSON results file"""
    with open(json_file, 'r', encoding='utf-8') as f:
        data = json.load(f)
    
    analysis = {
        "summary": {
            "total": data.get("total", 0),
            "passed": data.get("passed", 0),
            "failed": data.get("failed", 0),
            "pass_rate": round(data.get("passed", 0) / max(data.get("total", 1), 1) * 100, 1)
        },
        "failed_endpoints": [],
        "errors_by_type": {},
        "recommendations": []
    }
    
    for result in data.get("results", []):
        if not result.get("success"):
            failed = {
                "name": result.get("name"),
                "method": result.get("method"),
                "url": result.get("url"),
                "status_code": result.get("status_code"),
                "error": result.get("error"),
                "response": result.get("response")
            }
            analysis["failed_endpoints"].append(failed)
            
            # Categorize errors
            error_type = "UNKNOWN"
            if result.get("status_code"):
                if result["status_code"] == 500:
                    error_type = "SERVER_ERROR"
                elif result["status_code"] == 422:
                    error_type = "VALIDATION_ERROR"
                elif result["status_code"] == 405:
                    error_type = "METHOD_NOT_ALLOWED"
                elif result["status_code"] == 404:
                    error_type = "NOT_FOUND"
            elif "timeout" in str(result.get("error", "")).lower():
                error_type = "TIMEOUT"
            elif "connection" in str(result.get("error", "")).lower():
                error_type = "CONNECTION_ERROR"
            
            if error_type not in analysis["errors_by_type"]:
                analysis["errors_by_type"][error_type] = []
            analysis["errors_by_type"][error_type].append(failed["name"])
    
    # Generate recommendations
    if "SERVER_ERROR" in analysis["errors_by_type"]:
        analysis["recommendations"].append({
            "severity": "HIGH",
            "issue": "Server errors detected",
            "action": "Check server logs for detailed error messages. Review exception handling in endpoint code."
        })
    
    if "VALIDATION_ERROR" in analysis["errors_by_type"]:
        analysis["recommendations"].append({
            "severity": "MEDIUM",
            "issue": "Validation errors",
            "action": "Review request payloads and ensure all required fields are provided with correct types."
        })
    
    if "TIMEOUT" in analysis["errors_by_type"]:
        analysis["recommendations"].append({
            "severity": "LOW",
            "issue": "Timeout errors",
            "action": "Increase timeout values or optimize endpoint performance."
        })
    
    return analysis

def main():
    """Analyze latest endpoint test results"""
    logs_dir = Path("logs")
    if not logs_dir.exists():
        print("ERROR: logs directory not found")
        return 1
    
    # Find latest results file
    results_files = list(logs_dir.glob("endpoint_test_results_*.json"))
    if not results_files:
        print("ERROR: No endpoint test results found")
        return 1
    
    latest_file = max(results_files, key=lambda p: p.stat().st_mtime)
    
    print("=" * 60)
    print("ENDPOINT LOG ANALYSIS")
    print("=" * 60)
    print(f"\nAnalyzing: {latest_file.name}")
    print(f"Modified: {datetime.fromtimestamp(latest_file.stat().st_mtime)}")
    
    analysis = analyze_json_results(latest_file)
    
    # Summary
    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    summary = analysis["summary"]
    print(f"Total endpoints: {summary['total']}")
    print(f"✅ Passed: {summary['passed']}")
    print(f"❌ Failed: {summary['failed']}")
    print(f"Pass rate: {summary['pass_rate']}%")
    
    # Failed endpoints
    if analysis["failed_endpoints"]:
        print(f"\n{'='*60}")
        print("FAILED ENDPOINTS")
        print(f"{'='*60}")
        for failed in analysis["failed_endpoints"]:
            print(f"\n❌ {failed['name']}")
            print(f"   Method: {failed['method']}")
            print(f"   URL: {failed['url']}")
            print(f"   Status: {failed['status_code']}")
            print(f"   Error: {failed['error']}")
            
            if failed.get("response"):
                resp = failed["response"]
                if isinstance(resp, dict):
                    if "detail" in resp:
                        print(f"   Detail: {resp['detail']}")
                    if "message" in resp:
                        print(f"   Message: {resp['message']}")
                else:
                    print(f"   Response: {str(resp)[:200]}")
    
    # Errors by type
    if analysis["errors_by_type"]:
        print(f"\n{'='*60}")
        print("ERRORS BY TYPE")
        print(f"{'='*60}")
        for error_type, endpoints in analysis["errors_by_type"].items():
            print(f"\n{error_type}: {len(endpoints)}")
            for endpoint in endpoints:
                print(f"  - {endpoint}")
    
    # Recommendations
    if analysis["recommendations"]:
        print(f"\n{'='*60}")
        print("RECOMMENDATIONS")
        print(f"{'='*60}")
        for rec in analysis["recommendations"]:
            print(f"\n[{rec['severity']}] {rec['issue']}")
            print(f"  Action: {rec['action']}")
    
    print(f"\n{'='*60}")
    if summary['failed'] == 0:
        print("✅ NO ERRORS FOUND - All endpoints working correctly")
        return 0
    else:
        print(f"⚠️ {summary['failed']} ERROR(S) FOUND - Review above details")
        return 1

if __name__ == "__main__":
    sys.exit(main())
