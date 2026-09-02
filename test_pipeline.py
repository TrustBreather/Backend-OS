import asyncio
import json
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer

def test_single_tool_call_aecon():
    print("--- Testing MessageNormalizer with a single tool call ---")
    
    # Simulate a single tool call from a 3rd party UI
    class MockRequest:
        def __init__(self):
            self.url = type('URL', (), {'port': 3210})()

    ctx = PipelineContext(request=MockRequest())
    ctx.bridge_settings = {
        "use_output_compression": True,
        "aecon_compress_result": True,
        "aecon_compress_error": True
    }
    
    # We want a path that can be compressed
    tool_output = {
        "items": [
            {
                "path": "C:\\Users\\NCO\\Desktop\\TestFolder\\file1.txt",
                "result": "content 1"
            },
            {
                "path": "C:\\Users\\NCO\\Desktop\\TestFolder\\file2.txt",
                "result": "content 2"
            }
        ]
    }
    
    ctx.messages = [
        {"role": "user", "content": "Please read these files."},
        {"role": "tool", "name": "read_files", "content": json.dumps(tool_output)}
    ]
    
    # Execute normalizer
    ctx = MessageNormalizer.format_chat_history(ctx)
    
    # Check if last_raw contains @@ aliases which indicates AECON ran
    last_raw = ctx.last_raw
    print("Resulting last_raw:")
    print(last_raw)
    
    if "@@common_prefix" in last_raw or "@@" in last_raw:
        print("\n[!] SUCCESS: AECON was applied to the single tool call!")
    else:
        print("\n[x] FAILED: AECON was NOT applied!")

if __name__ == "__main__":
    test_single_tool_call_aecon()
