"""
Comprehensive System Audit Script
Automated analysis of 8k+ lines codebase
"""

import ast
import re
from pathlib import Path
from collections import defaultdict
from typing import Dict, List, Any

class ComprehensiveAuditor(ast.NodeVisitor):
    def __init__(self):
        self.issues = []
        self.stats = defaultdict(int)
        self.current_function = None
        self.current_class = None
        
    def add_issue(self, severity, category, line, message, code_snippet=""):
        self.issues.append({
            "severity": severity,
            "category": category,
            "line": line,
            "function": self.current_function,
            "class": self.current_class,
            "message": message,
            "code": code_snippet
        })
    
    def visit_FunctionDef(self, node):
        old_func = self.current_function
        self.current_function = node.name
        self.stats["functions"] += 1
        
        # Check function complexity
        if len(node.body) > 100:
            self.add_issue("MEDIUM", "Code Quality", node.lineno,
                          f"Function '{node.name}' is very long ({len(node.body)} statements)")
        
        # Check for missing docstring
        if not ast.get_docstring(node):
            if not node.name.startswith("_"):  # Ignore private functions
                self.add_issue("LOW", "Code Quality", node.lineno,
                              f"Public function '{node.name}' missing docstring")
        
        self.generic_visit(node)
        self.current_function = old_func
    
    def visit_ClassDef(self, node):
        old_class = self.current_class
        self.current_class = node.name
        self.stats["classes"] += 1
        self.generic_visit(node)
        self.current_class = old_class
    
    def visit_Try(self, node):
        self.stats["try_blocks"] += 1
        
        # Check for bare except
        for handler in node.handlers:
            if handler.type is None:
                self.add_issue("HIGH", "Error Handling", handler.lineno,
                              "Bare 'except:' clause catches all exceptions including SystemExit")
            
            # Check for silent exceptions
            if len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass):
                self.add_issue("MEDIUM", "Error Handling", handler.lineno,
                              "Silent exception (pass without logging)")
        
        self.generic_visit(node)
    
    def visit_While(self, node):
        self.stats["while_loops"] += 1
        
        # Check for potential infinite loop
        if isinstance(node.test, ast.Constant) and node.test.value is True:
            # Check if there's a break statement
            has_break = any(isinstance(n, ast.Break) for n in ast.walk(node))
            if not has_break:
                self.add_issue("CRITICAL", "Logic Bug", node.lineno,
                              "Potential infinite loop: 'while True' without break")
        
        self.generic_visit(node)
    
    def visit_Call(self, node):
        # Check for dangerous calls
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
            
            # Check for eval/exec
            if func_name in ["eval", "exec"]:
                self.add_issue("CRITICAL", "Security", node.lineno,
                              f"Dangerous function '{func_name}' used")
            
            # Check for subprocess with shell=True
            if func_name == "Popen" or (isinstance(node.func, ast.Attribute) and 
                                       node.func.attr in ["Popen", "run", "call"]):
                for keyword in node.keywords:
                    if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant):
                        if keyword.value.value is True:
                            self.add_issue("HIGH", "Security", node.lineno,
                                          "subprocess with shell=True (command injection risk)")
        
        self.generic_visit(node)
    
    def visit_Global(self, node):
        self.stats["global_usage"] += 1
        for name in node.names:
            self.add_issue("LOW", "Thread Safety", node.lineno,
                          f"Global variable '{name}' used (potential thread safety issue)")
    
    def visit_With(self, node):
        self.stats["with_statements"] += 1
        self.generic_visit(node)

def analyze_file(filepath: Path) -> Dict[str, Any]:
    """Analyze Python file for issues"""
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()
        lines = content.split('\n')
    
    try:
        tree = ast.parse(content)
    except SyntaxError as e:
        return {"error": f"Syntax error: {e}"}
    
    auditor = ComprehensiveAuditor()
    auditor.visit(tree)
    
    # Additional regex-based checks
    
    # Check for TODO/FIXME/HACK comments
    todos = []
    for i, line in enumerate(lines, 1):
        if re.search(r'#\s*(TODO|FIXME|HACK|XXX)', line, re.IGNORECASE):
            todos.append((i, line.strip()))
    
    # Check for hardcoded credentials
    secrets = []
    for i, line in enumerate(lines, 1):
        if re.search(r'(password|secret|api_key|token)\s*=\s*["\'][^"\']+["\']', line, re.IGNORECASE):
            if 'getenv' not in line and 'input' not in line:
                secrets.append((i, line.strip()))
    
    # Check for print statements (should use logging)
    prints = []
    for i, line in enumerate(lines, 1):
        if re.match(r'\s*print\s*\(', line):
            prints.append(i)
    
    return {
        "issues": auditor.issues,
        "stats": dict(auditor.stats),
        "todos": todos,
        "potential_secrets": secrets,
        "print_statements": prints,
        "total_lines": len(lines),
        "code_lines": sum(1 for l in lines if l.strip() and not l.strip().startswith('#'))
    }

def main():
    filepath = Path("app.py")
    
    print("="*60)
    print("🔍 COMPREHENSIVE SYSTEM AUDIT")
    print("="*60)
    print(f"File: {filepath}")
    print(f"Analyzing...")
    
    results = analyze_file(filepath)
    
    if "error" in results:
        print(f"\n❌ Error: {results['error']}")
        return
    
    # Print statistics
    print(f"\n📊 CODE STATISTICS:")
    print(f"   Total lines: {results['total_lines']}")
    print(f"   Code lines: {results['code_lines']}")
    print(f"   Functions: {results['stats'].get('functions', 0)}")
    print(f"   Classes: {results['stats'].get('classes', 0)}")
    print(f"   Try blocks: {results['stats'].get('try_blocks', 0)}")
    print(f"   While loops: {results['stats'].get('while_loops', 0)}")
    print(f"   With statements: {results['stats'].get('with_statements', 0)}")
    print(f"   Global usage: {results['stats'].get('global_usage', 0)}")
    
    # Group issues by severity
    issues_by_severity = defaultdict(list)
    for issue in results['issues']:
        issues_by_severity[issue['severity']].append(issue)
    
    print(f"\n🐛 ISSUES FOUND:")
    total_issues = len(results['issues'])
    print(f"   Total: {total_issues}")
    print(f"   CRITICAL: {len(issues_by_severity['CRITICAL'])}")
    print(f"   HIGH: {len(issues_by_severity['HIGH'])}")
    print(f"   MEDIUM: {len(issues_by_severity['MEDIUM'])}")
    print(f"   LOW: {len(issues_by_severity['LOW'])}")
    
    # Print critical issues
    if issues_by_severity['CRITICAL']:
        print(f"\n🚨 CRITICAL ISSUES:")
        for issue in issues_by_severity['CRITICAL'][:10]:  # Top 10
            print(f"   Line {issue['line']}: {issue['message']}")
            if issue['function']:
                print(f"      in function: {issue['function']}")
    
    # Print high severity issues
    if issues_by_severity['HIGH']:
        print(f"\n⚠️ HIGH SEVERITY ISSUES:")
        for issue in issues_by_severity['HIGH'][:10]:  # Top 10
            print(f"   Line {issue['line']}: {issue['message']}")
    
    # Check for potential secrets
    if results['potential_secrets']:
        print(f"\n🔐 POTENTIAL HARDCODED SECRETS: {len(results['potential_secrets'])}")
        for line, code in results['potential_secrets'][:5]:
            print(f"   Line {line}: {code[:60]}...")
    
    # Check for TODOs
    if results['todos']:
        print(f"\n📝 TODO/FIXME COMMENTS: {len(results['todos'])}")
        for line, code in results['todos'][:5]:
            print(f"   Line {line}: {code[:60]}...")
    
    # Check for print statements
    if results['print_statements']:
        print(f"\n🖨️ PRINT STATEMENTS: {len(results['print_statements'])}")
        print(f"   (Should use logging instead)")
        print(f"   Lines: {results['print_statements'][:10]}")
    
    # Write detailed report
    with open("comprehensive_audit_report.txt", "w", encoding="utf-8") as f:
        f.write("COMPREHENSIVE SYSTEM AUDIT REPORT\n")
        f.write("="*60 + "\n\n")
        
        f.write("STATISTICS:\n")
        f.write(f"Total lines: {results['total_lines']}\n")
        f.write(f"Code lines: {results['code_lines']}\n")
        for key, value in results['stats'].items():
            f.write(f"{key}: {value}\n")
        
        f.write(f"\n\nISSUES ({total_issues} total):\n")
        f.write("="*60 + "\n\n")
        
        for severity in ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW']:
            issues = issues_by_severity[severity]
            if issues:
                f.write(f"\n{severity} SEVERITY ({len(issues)} issues):\n")
                f.write("-"*60 + "\n")
                for issue in issues:
                    f.write(f"\nLine {issue['line']}: {issue['message']}\n")
                    if issue['function']:
                        f.write(f"  Function: {issue['function']}\n")
                    if issue['class']:
                        f.write(f"  Class: {issue['class']}\n")
                    f.write(f"  Category: {issue['category']}\n")
    
    print(f"\n✅ Detailed report written to: comprehensive_audit_report.txt")

if __name__ == "__main__":
    main()
