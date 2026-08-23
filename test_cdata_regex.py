import time
import json
from openai_bridge import repair_json

def test_cdata_repair():
    # 1. Simple unquoted CDATA
    simple_cdata = '{"task": <![CDATA[ hello world ]]> }'
    repaired_simple = repair_json(simple_cdata)
    assert isinstance(repaired_simple, str)
    assert json.loads(repaired_simple)["task"] == " hello world "
    
    # 2. Malicious/Nested CDATA to test regex catastrophic backtracking and speed
    # This input is designed to be problematic for simple regexes
    malicious_content = " { " * 1000 + " } " * 1000
    malicious_cdata = '{"task": <![CDATA[' + malicious_content + ']]> }'
    
    start_time = time.perf_counter()
    repaired_malicious = repair_json(malicious_cdata)
    end_time = time.perf_counter()
    
    duration_ms = (end_time - start_time) * 1000
    print(f"Malicious CDATA test took {duration_ms:.2f} ms")
    
    assert duration_ms < 50.0, f"repair_json took too long: {duration_ms:.2f} ms > 50 ms limit"
    
    # Verify the repaired JSON is valid
    parsed = json.loads(repaired_malicious)
    assert parsed["task"] == malicious_content
    print("All tests passed!")

if __name__ == "__main__":
    test_cdata_repair()
