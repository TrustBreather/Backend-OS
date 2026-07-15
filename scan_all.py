import os
import ast
import traceback
from comprehensive_audit import analyze_file
from pathlib import Path

def scan_all():
    total_issues = []
    base = Path('c:/Users/NCO/OneDrive/Desktop/backend-mcp/backend-os-kernel')
    for p in base.rglob('*.py'):
        if 'venv' in p.parts or '__pycache__' in p.parts or 'dist' in p.parts:
            continue
        try:
            res = analyze_file(p)
            if 'issues' in res:
                for issue in res['issues']:
                    if issue['severity'] in ['CRITICAL', 'HIGH']:
                        issue['file'] = str(p.relative_to(base))
                        total_issues.append(issue)
        except Exception:
            pass
    
    print('FOUND ISSUES:')
    for i in total_issues:
        print(f"{i['severity']} in {i['file']}:{i['line']} - {i['message']}")

if __name__ == '__main__':
    scan_all()
