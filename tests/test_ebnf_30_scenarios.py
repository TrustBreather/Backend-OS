import sys
import os
import json
import traceback

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from bridge_core.parsers import NativeGrammarError, parse_grammar_to_json


def parse_beta(payload):
    return parse_grammar_to_json(payload, syntax_version="beta")

def run_scenario(name, payload, expected_checks):
    """Run a single test scenario and check assertions."""
    print(f"Running: {name}...", end=" ")
    try:
        result = parse_beta(payload)
        parsed = json.loads(result)
        for check in expected_checks:
            assert check(parsed), f"Failed check: {check.__name__ if hasattr(check, '__name__') else 'Assertion'} on {parsed}"
        print("✅ PASS")
        return True
    except Exception as e:
        print(f"❌ FAIL: {e}")
        traceback.print_exc()
        return False

def test_30_scenarios():
    scenarios = [
        ("1. Basic scalar", "name=Alice\nage=30", [
            lambda p: p["name"] == "Alice",
            lambda p: p["age"] == 30
        ]),
        ("2. String array @@", "@@ tags[] = \n+= python\n+= go\n@@end", [
            lambda p: p["tags"] == ["python", "go"]
        ]),
        ("3. String array @@ with prefix", "@@ paths[] = /etc/\n+= hosts\n+= passwd\n@@end", [
            lambda p: p["paths"] == ["/etc/hosts", "/etc/passwd"]
        ]),
        ("4. Object array explicit index", "users[0].name=Alice\nusers[1].name=Bob", [
            lambda p: p["users"][0]["name"] == "Alice",
            lambda p: p["users"][1]["name"] == "Bob"
        ]),
        ("5. Object array deeply nested", "users[0].address.city=Hanoi\nusers[0].address.zip=10000", [
            lambda p: p["users"][0]["address"]["city"] == "Hanoi",
            lambda p: p["users"][0]["address"]["zip"] == 10000
        ]),
        ("6. CDATA basic", "code=<![CDATA[\ndef hello():\n    pass\n]]>", [
            lambda p: "def hello():" in p["code"]
        ]),
        ("7. CDATA with JSON", "data=<![CDATA[\n{\"key\": \"value\"}\n]]>", [
            lambda p: "{\"key\": \"value\"}" in p["data"]
        ]),
        ("8. Mixed Mode", "@@ files[] = \n+= 1.txt\n@@end\ncode=<![CDATA[\nhi\n]]>\ntimeout=5", [
            lambda p: p["files"] == ["1.txt"],
            lambda p: "hi" in p["code"],
            lambda p: p["timeout"] == 5
        ]),
        ("9. Factored block with explicit terminator", "@@ tags[] = \n+= a\n+= b\n@@end\n\nother=1", [
            lambda p: p["tags"] == ["a", "b"],
            lambda p: p["other"] == 1
        ]),
        ("10. Factored block before scalar", "@@ tags[] = \n+= a\n+= b\n@@end\nother=1", [
            lambda p: p["tags"] == ["a", "b"],
            lambda p: p["other"] == 1
        ]),
        ("11. Boolean true", "is_admin=true", [
            lambda p: p["is_admin"] is True
        ]),
        ("12. Boolean false", "is_admin=false", [
            lambda p: p["is_admin"] is False
        ]),
        ("13. Integer", "count=42", [
            lambda p: p["count"] == 42
        ]),
        ("14. Float", "price=19.99", [
            lambda p: p["price"] == 19.99
        ]),
        ("15. Negative number", "temp=-5", [
            lambda p: p["temp"] == -5
        ]),
        ("16. Explicit assignment after a plain value", "label=checkpoint-safe\nkey=1", [
            lambda p: p["label"] == "checkpoint-safe",
            lambda p: p["key"] == 1
        ]),
        ("17. Value with equal sign", "url=https://example.com?q=1=2", [
            lambda p: p["url"] == "https://example.com?q=1=2"
        ]),
        ("18. Array index out of order", "arr[2]=c\narr[0]=a", [
            lambda p: p["arr"][0] == "a",
            lambda p: p["arr"][2] == "c"
        ]),
        ("19. Nested array", "matrix[0][0]=1\nmatrix[0][1]=2", [
            lambda p: p["matrix"][0][0] == 1,
            lambda p: p["matrix"][0][1] == 2
        ]),
        ("20. Array inside object", "user.skills[0]=go\nuser.skills[1]=py", [
            lambda p: p["user"]["skills"] == ["go", "py"]
        ]),
        ("21. Object inside array inside object", "data.users[0].name=A", [
            lambda p: p["data"]["users"][0]["name"] == "A"
        ]),
        ("22. Empty CDATA", "text=<![CDATA[\n]]>", [
            lambda p: p["text"].strip() == ""
        ]),
        ("23. Factored block 1 item", "@@ ids[] = \n+= 123\n@@end", [
            lambda p: p["ids"] == [123]
        ]),
        ("24. Overriding keys", "key=1\nkey=2", [
            lambda p: p["key"] == 2
        ]),
        ("25. String literal looks like number", "zip=01234", [
            lambda p: p["zip"] == "01234" # Should preserve leading zero as string
        ]),
        ("26. Null value", "val=null", [
            lambda p: p["val"] is None
        ]),
        ("27. Spaces in scalar", "name=John Doe", [
            lambda p: p["name"] == "John Doe"
        ]),
        ("28. Single line CDATA", "text=<![CDATA[hello]]>", [
            lambda p: "hello" in p["text"]
        ]),
        ("29. Complex Mixed", "@@ list[] = \n+= 1\n@@end\nval=<![CDATA[\n2\n]]>\nobj[0].x=3", [
            lambda p: p["list"] == [1],
            lambda p: "2" in p["val"],
            lambda p: p["obj"][0]["x"] == 3
        ]),
        ("30. Explicit scope reset", "@@ tags[] = \n+= tag1\n+= tag2\n@@end\nkey=1", [
            lambda p: p["tags"] == ['tag1', 'tag2'],
            lambda p: p["key"] == 1,
        ]),
        ("31. ObjectArray (@@+)", "@@+ users[]\nname=Alice\nrole=admin\n@@end\n@@+ users[]\nname=Bob\n@@end", [
            lambda p: len(p["users"]) == 2,
            lambda p: p["users"][0]["name"] == "Alice",
            lambda p: p["users"][0]["role"] == "admin",
            lambda p: p["users"][1]["name"] == "Bob"
        ]),
        ("32. ObjectArray with ScalarArray", "@@+ users\nname=Alice\n@@ skills =\n+= python\n+= go\n@@end\n@@end", [
            lambda p: p["users"][0]["name"] == "Alice",
            lambda p: p["users"][0]["skills"] == ["python", "go"]
        ]),
        ("33. ObjectArray with Absolute Path Override", "@@+ users[]\nname=Alice\ntimeout=5\nusers[0].age=30\n@@end", [
            lambda p: p["users"][0]["name"] == "Alice",
            lambda p: p["users"][0]["timeout"] == 5,
            lambda p: p["users"][0]["age"] == 30
        ]),
        ("34. ObjectArray CDATA processing", "@@+ configs[]\ntype=script\ncode=<![CDATA[\nprint('hi')\n]]>\n@@end\n@@+ configs[]\ntype=text\n@@end", [
            lambda p: p["configs"][0]["type"] == "script",
            lambda p: "print('hi')" in p["configs"][0]["code"],
            lambda p: p["configs"][1]["type"] == "text"
        ]),
        ("35. FactoredObjectArray prefix reuse", "@@+ files.path = /usr/local/\n+= bin/main\n+= lib/app\n@@end", [
            lambda p: p["files"][0]["path"] == "/usr/local/bin/main",
            lambda p: p["files"][1]["path"] == "/usr/local/lib/app"
        ])
    ]

    passed = 0
    for s in scenarios:
        if run_scenario(*s):
            passed += 1

    print(f"\nResults: {passed}/{len(scenarios)} passed.")
    if passed == len(scenarios):
        print(f"🎉 ALL {len(scenarios)} SCENARIOS PASSED!")
    else:
        raise AssertionError(f"{len(scenarios) - passed} EBNF scenario(s) failed")


def test_bare_array_item_is_a_grammar_error():
    try:
        parse_beta("@@ tags[] = \ntag1\n@@end")
    except NativeGrammarError as exc:
        assert "line 2" in str(exc)
        assert "@@end" in str(exc)
    else:
        raise AssertionError("bare array item must be rejected")

if __name__ == "__main__":
    test_30_scenarios()
