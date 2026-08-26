import json
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
from openai_bridge import parse_grammar_to_json

def test_parse():
    test_cases = [
        {
            "name": "Classic Explicit Assignment",
            "input": """
files[]=C:\\Project\\Frontend\\src\\index.jsx
files[]=C:\\Project\\Frontend\\src\\styles.css
""",
            "expected": '{"files": ["C:\\\\Project\\\\Frontend\\\\src\\\\index.jsx", "C:\\\\Project\\\\Frontend\\\\src\\\\styles.css"]}'
        },
        {
            "name": "Context Scope (Basic)",
            "input": """
@@ files[] = C:\\Project\\Frontend\\src\\
index.jsx
styles.css
""",
            "expected": '{"files": ["C:\\\\Project\\\\Frontend\\\\src\\\\index.jsx", "C:\\\\Project\\\\Frontend\\\\src\\\\styles.css"]}'
        },
        {
            "name": "Context Scope with Empty Prefix (Array Mode)",
            "input": """
@@ files[] = 
index.jsx
styles.css
""",
            "expected": '{"files": ["index.jsx", "styles.css"]}'
        },
        {
            "name": "Context Switching and Fallback",
            "input": """
@@ files[] = C:\\Project\\Frontend\\src\\
index.jsx
styles.css

@@ files[] = C:\\Project\\Backend\\api\\
server.js
router.js

files[]=D:\\Logs\\error.log
""",
            "expected": '{"files": ["C:\\\\Project\\\\Frontend\\\\src\\\\index.jsx", "C:\\\\Project\\\\Frontend\\\\src\\\\styles.css", "C:\\\\Project\\\\Backend\\\\api\\\\server.js", "C:\\\\Project\\\\Backend\\\\api\\\\router.js", "D:\\\\Logs\\\\error.log"]}'
        },
        {
            "name": "Context Scope with Command Spaces and explicit `=` in item",
            "input": """
@@ commands[] = cd /d C:\\Project\\ && 
npm start
set VAR=1
""",
            "expected": '{"commands": ["cd /d C:\\\\Project\\\\ && npm start", "cd /d C:\\\\Project\\\\ && set VAR=1"]}'
        },
        {
            "name": "Explicit Edge Case inside Context (Matching fallback)",
            "input": """
@@ env[] = prefix_
VAR=1
""",
            "expected": '{"VAR": 1, "env": ["prefix_"]}'
        }
    ]

    for tc in test_cases:
        print(f"Running: {tc['name']}...")
        result = parse_grammar_to_json(tc["input"])
        
        # We parse back to dict to compare independently of key ordering
        res_dict = json.loads(result)
        exp_dict = json.loads(tc["expected"])
        
        if res_dict != exp_dict:
            print(f"FAILED: {tc['name']}")
            print(f"Expected: {exp_dict}")
            print(f"Got:      {res_dict}")
            sys.exit(1)
        else:
            print(f"PASSED: {tc['name']}")

if __name__ == "__main__":
    test_parse()
    print("All tests passed!")
