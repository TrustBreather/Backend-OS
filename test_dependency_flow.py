
import sys
import os
import time
import json
import shutil
from pathlib import Path

# Setup path to import backend modules
sys.path.append(os.path.abspath("c:/Users/NCO/OneDrive/Desktop/New folder (17)/backend-os-kernel"))

# Mock persistence
TEST_DIR = Path("./test_swarm_data")
if TEST_DIR.exists():
    try:
        shutil.rmtree(TEST_DIR)
    except:
        pass
TEST_DIR.mkdir(parents=True, exist_ok=True)

def mock_get_path():
    return TEST_DIR / "swarm_state.json"

import swarm_engine as swarm_engine_mod
# Patch the function
swarm_engine_mod.get_swarm_persistence_path = mock_get_path
# Re-init singleton with new path
swarm_engine_mod.swarm_engine = swarm_engine_mod.SwarmEngine()
engine = swarm_engine_mod.swarm_engine

def test_dependency_flow():
    print("--- STARTING DEPENDENCY FLOW TEST ---")
    
    # 1. Register Tabs
    engine.register_tab(1, "poet")
    engine.register_tab(2, "critic")
    
    print("[TEST] Tabs registered.")
    
    # 2. Dispatch Mission (Tab 2 depends on Tab 1)
    assignments = {
        1: "Write a poem about rain.",
        2: {
            "instruction": "Review the poem.",
            "depends_on": [1],
            "template": "Poem: {{TAB_1}}\n\nReview it."
        }
    }
    
    res = engine.dispatch_mission("m1", "s1", assignments)
    print(f"[TEST] Dispatch Result: {json.dumps(res, indent=2)}")
    
    if res["status"] != "ok":
        print("[FAIL] Dispatch failed")
        return

    # Verify Counts
    if res["tasks_queued_immediate"] != 1:
        print(f"[FAIL] Expected 1 task created, got {res['tasks_queued_immediate']}")
        return
        
    if res["tasks_blocked"] != 1:
         print(f"[FAIL] Expected 1 task blocked, got {res['tasks_blocked']}")
         return
    
    # 3. Check Pending Tasks
    t1_task = engine.get_pending_tasks(1)
    t2_task = engine.get_pending_tasks(2)
    
    print(f"[TEST] Tab 1 Task: {t1_task.get('text')}")
    
    if t1_task.get("text") != "Write a poem about rain.":
        print("[FAIL] Tab 1 did not get correct prompt")
        return

    if t2_task.get("prompt") is not None:
        print(f"[FAIL] Tab 2 should be blocked, but got: {t2_task}")
        return
    else:
        print("[TEST] Tab 2 is correctly blocked.")
    
    # 4. Submit Result for Tab 1
    engine.submit_result(1, "The rain falls gently.", mission_id="m1", task_id="m1_s1_tab1")
    print("[TEST] Tab 1 result submitted.")
    
    # 5. Check Tab 2 Unblocked
    t2_task_new = engine.get_pending_tasks(2)
    print(f"[TEST] Tab 2 Task (After Unblock): {t2_task_new.get('text')}")
    
    expected_prompt = "Review the poem.\n\nPoem: The rain falls gently.\n\nReview it."
    if t2_task_new.get("text") == expected_prompt:
        print("[SUCCESS] Dependency Flow Verified! Context injected correctly.")
    else:
        print(f"[FAIL] Tab 2 prompt mismatch.\nExpected:\n{expected_prompt}\nGot:\n{t2_task_new.get('text')}")

    # --- TEST QUEUE MODE DEPENDENCY PERSISTENCE ---
    print("\n--- TEST QUEUE MODE PERSISTENCE ---")
    
    # Reset tabs
    engine.active_mission.status = "aggregated" # Force complete previous
    
    # Dispatch in QUEUE mode (should be queued because we haven't cleared active yet? 
    # Actually active_mission is aggregated so it might not be busy. 
    # Let's force busy state or just use queue mode directly)
    
    # Create a dummy active mission to force queue
    engine.active_mission.status = "active"
    
    q_assignments = {
        1: "Q_Poem",
        2: {
            "instruction": "Q_Review",
            "depends_on": [1],
            "template": "Q_Input: {{TAB_1}}"
        }
    }
    
    res_q = engine.dispatch_mission("m2", "s1", q_assignments, mode="queue")
    print(f"[TEST] Queue Dispatch Result: {json.dumps(res_q, indent=2)}")
    
    if res_q["status"] != "queued":
        print(f"[FAIL] Expected queued status, got {res_q['status']}")
        return

    # Now finish the active mission to trigger auto-start
    engine.active_mission.status = "aggregated" # Manually finish
    # Trigger check (usually happens on harvest, but we can call internal or just submit a result for old mission?)
    # swarm_engine._aggregate_and_dispatch_hub_no_lock calls auto-start at the end.
    # We need to simulate that call or just manually trigger queue processing if possible.
    # But _aggregate_and_dispatch_hub_no_lock is hard to trigger without full flow.
    # Let's peek into queue state directly to see if data is saved correctly.
    
    if not engine.mission_queue:
        print("[FAIL] Mission queue is empty!")
        return
        
    queued_item = engine.mission_queue[0]
    print(f"[TEST] Queued Item Assignments: {json.dumps(queued_item['assignments'], indent=2)}")
    
    # Check if depends_on is preserved
    q_assigns = queued_item["assignments"]
    # It's a list of dicts now
    t2_data = next((x for x in q_assigns if x["tab_id"] == 2), None)
    
    if not t2_data:
        print("[FAIL] Tab 2 assignment not found in queue")
        return
        
    if t2_data.get("depends_on") == [1] and t2_data.get("template") == "Q_Input: {{TAB_1}}":
        print("[SUCCESS] Queue Mode Persistence Verified! Dependencies preserved.")
    else:
        print(f"[FAIL] Queue data lost dependencies! Got: {t2_data}")



if __name__ == "__main__":
    try:
        test_dependency_flow()
    finally:
        # Cleanup
        try:
            shutil.rmtree(TEST_DIR)
        except:
            pass
