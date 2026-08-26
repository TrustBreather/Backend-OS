
import sys

def fsa_find_safe_point(remaining: str, triggers: list[str]) -> int:
    safe_point = -1
    for i in range(len(remaining)):
        suffix = remaining[i:]
        for trigger in triggers:
            if trigger.startswith(suffix):
                safe_point = i
                break
        if safe_point != -1:
            break
    return safe_point

def simulate_stream(chunks: list[str], triggers: list[str], expected_flushes: list[str]):
    cumulative_buffer = ""
    sent_position = 0
    actual_flushes = []
    
    for chunk in chunks:
        cumulative_buffer += chunk
        
        while sent_position < len(cumulative_buffer):
            remaining = cumulative_buffer[sent_position:]
            safe_point = fsa_find_safe_point(remaining, triggers)
            flush_len = safe_point if safe_point != -1 else len(remaining)
            
            if flush_len > 0:
                text_to_flush = remaining[:flush_len]
                actual_flushes.append(text_to_flush)
                sent_position += flush_len
            else:
                break
                
    # Final flush simulating stream DONE
    if sent_position < len(cumulative_buffer):
        actual_flushes.append(cumulative_buffer[sent_position:])
        
    # Reconstruct the string to ensure no characters were lost or duplicated
    original_text = "".join(chunks)
    flushed_text = "".join(actual_flushes)
    
    assert original_text == flushed_text, f"Data loss detected! Original: {original_text!r}, Flushed: {flushed_text!r}"
    
    if expected_flushes is not None:
        assert actual_flushes == expected_flushes, f"Flush pattern mismatch! Expected: {expected_flushes}, Got: {actual_flushes}"
        
    print(f"PASS: {sys.argv[0]} - Original: {original_text!r} -> Flushed: {actual_flushes}")

# Send 100 colons then 'tool'
chunks = [":"] * 100 + ["t", "o", "o", "l"]
# The FSA should flush the first 97 colons, and buffer the last 3 + tool
expected = [':'] * 97 + [':::tool']
simulate_stream(chunks, [":::tool"], expected)
