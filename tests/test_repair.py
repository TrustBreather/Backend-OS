import openai_bridge
import json

bad_json_1 = r'{"commands": ["dir /b "C:/Users/NCO/OneDrive/Desktop/wifi""]}'
bad_json_2 = r'{"error":"Tool call run_commands emitted invalid JSON arguments: Tool call arguments could not be parsed as JSON."}'
bad_json_3 = r'{"files": "[{\"path\":\"C:/test.txt\"}]"}'

print("Testing bad_json_1:")
print(openai_bridge.repair_json(bad_json_1))

print("\nTesting bad_json_3 (wrapped in string by LLM):")
print(openai_bridge.repair_json(bad_json_3))
