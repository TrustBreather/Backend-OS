#!/usr/bin/env python3
"""
Analyze test logs for errors, warnings, and issues
"""
import re
import sys
from pathlib import Path
from typing import List, Dict, Any
from collections import defaultdict

def analyze_log_file(log_path: Path) -> Dict[str, Any]:
    """Analyze a single log file"""
    if not log_path.exists():
        return {"error": f"File not found: {log_path}"}
    
    content = log_path.read_text(encoding='utf-8', errors='ignore')
    
    issues = {
        "errors": [],
        "warnings": [],
        "exceptions": [],
        "failures": [],
        "invalid_manifests": [],
        "summary": {}
    }
    
    lines = content.splitlines()
    
    # Patterns to search for
    error_patterns = [
        (r'ERROR|Error|error', 'error'),
        (r'FAIL|Fail|fail', 'failure'),
        (r'Exception|Traceback', 'exception'),
        (r'WARNING|Warning|warning', 'warning'),
        (r'Invalid manifest', 'invalid_manifest'),
        (r'rejected', 'rejected'),
    ]
    
    for i, line in enumerate(lines):
        line_lower = line.lower()
        
        # Check for errors
        if any(p in line_lower for p in ['error', 'exception', 'traceback']):
            if 'traceback' in line_lower:
                # Capture full traceback
                traceback_lines = [line]
                for j in range(i+1, min(i+20, len(lines))):
                    traceback_lines.append(lines[j])
                    if lines[j].strip() == '' or not lines[j].startswith((' ', '\t', 'File', 'Traceback')):
                        break
                issues["exceptions"].append({
                    "line": i+1,
                    "content": "\n".join(traceback_lines[:10])
                })
            elif 'error' in line_lower:
                issues["errors"].append({
                    "line": i+1,
                    "content": line[:200]
                })
        
        # Check for failures
        if 'fail' in line_lower and 'pass' not in line_lower:
            issues["failures"].append({
                "line": i+1,
                "content": line[:200]
            })
        
        # Check for warnings
        if 'warning' in line_lower or 'warn' in line_lower:
            issues["warnings"].append({
                "line": i+1,
                "content": line[:200]
            })
        
        # Check for invalid manifests
        if 'invalid manifest' in line_lower:
            issues["invalid_manifests"].append({
                "line": i+1,
                "content": line[:300]
            })
    
    # Summary
    issues["summary"] = {
        "total_lines": len(lines),
        "error_count": len(issues["errors"]),
        "warning_count": len(issues["warnings"]),
        "exception_count": len(issues["exceptions"]),
        "failure_count": len(issues["failures"]),
        "invalid_manifest_count": len(issues["invalid_manifests"])
    }
    
    return issues


def main():
    """Analyze all log files"""
    print("=" * 60)
    print("LOG ANALYSIS REPORT")
    print("=" * 60)
    
    # Find all log files
    log_files = []
    log_files.extend(Path(".").glob("test_connector_plane*.log"))
    log_files.extend(Path("logs").glob("connector_plane_test_*.log"))
    
    if not log_files:
        print("No log files found")
        return 1
    
    print(f"\nFound {len(log_files)} log file(s)\n")
    
    all_issues = {}
    for log_file in sorted(log_files, key=lambda x: x.stat().st_mtime, reverse=True):
        print(f"\n{'='*60}")
        print(f"Analyzing: {log_file.name}")
        print(f"{'='*60}")
        
        issues = analyze_log_file(log_file)
        all_issues[log_file.name] = issues
        
        summary = issues.get("summary", {})
        print(f"\nSummary:")
        print(f"  Total lines: {summary.get('total_lines', 0)}")
        print(f"  Errors: {summary.get('error_count', 0)}")
        print(f"  Warnings: {summary.get('warning_count', 0)}")
        print(f"  Exceptions: {summary.get('exception_count', 0)}")
        print(f"  Failures: {summary.get('failure_count', 0)}")
        print(f"  Invalid manifests: {summary.get('invalid_manifest_count', 0)}")
        
        # Show errors
        if issues.get("errors"):
            print(f"\n⚠️ Errors found ({len(issues['errors'])}):")
            for err in issues["errors"][:5]:
                print(f"  Line {err['line']}: {err['content'][:150]}")
        
        # Show exceptions
        if issues.get("exceptions"):
            print(f"\n⚠️ Exceptions found ({len(issues['exceptions'])}):")
            for exc in issues["exceptions"][:3]:
                print(f"  Line {exc['line']}:")
                print(f"  {exc['content'][:300]}")
        
        # Show warnings
        if issues.get("warnings"):
            print(f"\n⚠️ Warnings found ({len(issues['warnings'])}):")
            for warn in issues["warnings"][:5]:
                print(f"  Line {warn['line']}: {warn['content'][:150]}")
        
        # Show invalid manifests
        if issues.get("invalid_manifests"):
            print(f"\n⚠️ Invalid manifest messages ({len(issues['invalid_manifests'])}):")
            for inv in issues["invalid_manifests"][:3]:
                print(f"  Line {inv['line']}: {inv['content'][:200]}")
    
    # Overall summary
    print(f"\n{'='*60}")
    print("OVERALL SUMMARY")
    print(f"{'='*60}")
    
    total_errors = sum(i.get("summary", {}).get("error_count", 0) for i in all_issues.values())
    total_warnings = sum(i.get("summary", {}).get("warning_count", 0) for i in all_issues.values())
    total_exceptions = sum(i.get("summary", {}).get("exception_count", 0) for i in all_issues.values())
    total_failures = sum(i.get("summary", {}).get("failure_count", 0) for i in all_issues.values())
    total_invalid = sum(i.get("summary", {}).get("invalid_manifest_count", 0) for i in all_issues.values())
    
    print(f"\nTotal across all logs:")
    print(f"  Errors: {total_errors}")
    print(f"  Warnings: {total_warnings}")
    print(f"  Exceptions: {total_exceptions}")
    print(f"  Failures: {total_failures}")
    print(f"  Invalid manifest messages: {total_invalid}")
    
    if total_errors == 0 and total_exceptions == 0 and total_failures == 0:
        print(f"\n✅ No critical errors found in logs")
        return 0
    else:
        print(f"\n⚠️ Issues found in logs - review above details")
        return 1


if __name__ == "__main__":
    sys.exit(main())
