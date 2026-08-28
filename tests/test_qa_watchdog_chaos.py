import asyncio
import os
import shutil
import uuid
import sys
from pathlib import Path
from dataclasses import dataclass
from typing import Optional, Dict

# Add project root to path for imports
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bridge_core.watchdog import HANDOFFS_DIR

# Mock SwarmTab matching REAL SwarmTab contract (uses `status`, not `busy`)
@dataclass
class MockSwarmTab:
    tab_id: int
    role: str = "backend-os-browser"
    last_seen: float = 0.0
    status: str = "idle"  # idle, busy, locked — matches real SwarmTab
    current_task_payload: Optional[Dict] = None
    current_mission: Optional[str] = None

class MockSwarmEngineInstance:
    """Mimics the real swarm_engine singleton's interface used by watchdog."""
    def __init__(self):
        self.tabs = {}
        self.pending_injections = {}
        self.lock = __import__('threading').Lock()
        self._injections_log = []  # For test assertions

    def _queue_injection_no_lock(self, tab_id, prompt, **kwargs):
        """Match real signature: instance method, not classmethod."""
        tab_id = int(tab_id)
        self._injections_log.append({"tab_id": str(tab_id), "msg": prompt})
        if tab_id not in self.pending_injections:
            self.pending_injections[tab_id] = []
        self.pending_injections[tab_id].append({"prompt": prompt})

    def save_state(self):
        pass

# Create mock instance
mock_engine = MockSwarmEngineInstance()

# Patch sys.modules BEFORE importing watchdog's start function
class DummySwarmEngineModule:
    swarm_engine = mock_engine  # The singleton the watchdog imports as `engine`
    SwarmEngine = type(mock_engine)  # The class (not used anymore, but safe)

sys.modules['swarm_engine'] = DummySwarmEngineModule

# Now import start_qa_watchdog (it will use our patched module)
from bridge_core.watchdog import start_qa_watchdog

async def run_chaos_test():
    print("🚀 Starting QA Watchdog Chaos Test...")
    
    # Clean up handoffs dir
    if os.path.exists(HANDOFFS_DIR):
        shutil.rmtree(HANDOFFS_DIR)
    os.makedirs(HANDOFFS_DIR, exist_ok=True)

    # Start watchdog in background
    watchdog_task = asyncio.create_task(start_qa_watchdog())

    try:
        # =================================================================
        # Scenario 1: Happy Path (Zero Defects)
        # =================================================================
        print("\n[Scenario 1] Happy Path (Zero Defects)")
        mock_engine.tabs[101] = MockSwarmTab(tab_id=101, status="idle")
        mock_engine._injections_log.clear()
        
        file1 = os.path.join(HANDOFFS_DIR, f"worker_qa_tab_101_{uuid.uuid4().hex[:8]}.md")
        with open(file1, "w", encoding="utf-8") as f:
            f.write("[PASS]")
            
        # Wait for watchdog to process
        await asyncio.sleep(2.5)
        
        assert not os.path.exists(file1), "File should be deleted"
        assert len(mock_engine._injections_log) == 1, f"Should have 1 injection, got {len(mock_engine._injections_log)}"
        assert "auto-continue" in mock_engine._injections_log[0]["msg"].lower(), "Should be auto-continue message"
        print("✅ Scenario 1 Passed")

        # =================================================================
        # Scenario 2: QA Rejection (Bugs Found)
        # =================================================================
        print("\n[Scenario 2] QA Rejection (Bugs Found)")
        mock_engine.tabs[102] = MockSwarmTab(tab_id=102, status="idle")
        mock_engine._injections_log.clear()
        
        file2 = os.path.join(HANDOFFS_DIR, f"worker_qa_tab_102_{uuid.uuid4().hex[:8]}.md")
        with open(file2, "w", encoding="utf-8") as f:
            f.write("Found a critical SQL Injection bug in line 45.")
            
        await asyncio.sleep(2.5)
        
        assert not os.path.exists(file2), "File should be deleted"
        assert len(mock_engine._injections_log) == 1, "Should have 1 injection"
        assert "vui lòng sửa các lỗi trên" in mock_engine._injections_log[0]["msg"].lower(), "Should contain NLP anti-loop lock"
        assert "SQL Injection" in mock_engine._injections_log[0]["msg"], "Should contain the bug report"
        print("✅ Scenario 2 Passed")

        # =================================================================
        # Scenario 3: Orphaned Report Cleanup (Closed Tab)
        # =================================================================
        print("\n[Scenario 3] Orphaned Report Cleanup")
        mock_engine._injections_log.clear()
        
        # Tab 999 does not exist in mock_engine.tabs
        file3 = os.path.join(HANDOFFS_DIR, f"worker_qa_tab_999_{uuid.uuid4().hex[:8]}.md")
        with open(file3, "w", encoding="utf-8") as f:
            f.write("Some report for closed tab")
            
        await asyncio.sleep(2.5)
        
        assert not os.path.exists(file3), "File should be deleted (garbage collected)"
        assert len(mock_engine._injections_log) == 0, "No injection should occur for missing tab"
        print("✅ Scenario 3 Passed")

        # =================================================================
        # Scenario 4: Busy Tab Waiting (Smart Idle Wait)
        # =================================================================
        print("\n[Scenario 4] Busy Tab Waiting")
        mock_engine.tabs[104] = MockSwarmTab(tab_id=104, status="busy")  # Tab is BUSY
        mock_engine._injections_log.clear()
        
        file4 = os.path.join(HANDOFFS_DIR, f"worker_qa_tab_104_{uuid.uuid4().hex[:8]}.md")
        with open(file4, "w", encoding="utf-8") as f:
            f.write("Report while tab is busy")
            
        await asyncio.sleep(2.5)
        
        assert os.path.exists(file4), "File should NOT be deleted while tab is busy"
        assert len(mock_engine._injections_log) == 0, "No injection while busy"
        
        # Now make it idle
        mock_engine.tabs[104].status = "idle"
        await asyncio.sleep(2.5)
        
        assert not os.path.exists(file4), "File should be deleted now that tab is idle"
        assert len(mock_engine._injections_log) == 1, "Injection should occur now"
        print("✅ Scenario 4 Passed")

        # =================================================================
        # Scenario 5: Multi-Tab Concurrent Processing
        # =================================================================
        print("\n[Scenario 5] Multi-Tab Concurrent Processing")
        mock_engine._injections_log.clear()
        
        # Create 10 tabs and 10 files
        files = []
        for i in range(200, 210):
            mock_engine.tabs[i] = MockSwarmTab(tab_id=i, status="idle")
            fpath = os.path.join(HANDOFFS_DIR, f"worker_qa_tab_{i}_{uuid.uuid4().hex[:8]}.md")
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(f"Report for {i}")
            files.append(fpath)
            
        await asyncio.sleep(3.0) # wait a bit longer for batch
        
        for fpath in files:
            assert not os.path.exists(fpath), f"File {fpath} should be deleted"
            
        assert len(mock_engine._injections_log) == 10, f"Should have 10 injections, got {len(mock_engine._injections_log)}"
        
        # Verify no context leak (each tab got its own report)
        injected_tabs = set()
        for inj in mock_engine._injections_log:
            tab_id = inj["tab_id"]
            msg = inj["msg"]
            assert f"Report for {tab_id}" in msg, f"Context Leak: Tab {tab_id} received wrong message!"
            injected_tabs.add(tab_id)
            
        assert len(injected_tabs) == 10, "Not all tabs received injections"
        print("✅ Scenario 5 Passed")

        print("\n🎉 ALL CHAOS TESTS PASSED SUCCESSFULLY! The QA Watchdog is ROCK SOLID.")

    finally:
        watchdog_task.cancel()
        try:
            await watchdog_task
        except asyncio.CancelledError:
            pass

if __name__ == "__main__":
    asyncio.run(run_chaos_test())
