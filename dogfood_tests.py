import time
import asyncio
from ui_computer_use.models import (
    UIObserveRequest, UIClickElementRequest, UITypeTextRequest, 
    UIVerifyRequest, UIErrorCode
)
from ui_computer_use.perception import build_observation
from ui_computer_use.snapshot_store import SNAPSHOT_STORE
from ui_computer_use.window_adapter import get_active_window
from api.routers.ui import (
    ui_observe, ui_click_element, ui_type_text, ui_verify
)

async def test_session_a_notepad():
    print("=== Phiên A: Notepad ===")
    import subprocess
    proc = subprocess.Popen(["notepad.exe"])
    time.sleep(2) # Đợi Notepad mở

    job_id = "dogfood_1"
    
    # 1. Observe
    print("[1] Observing...")
    obs_req = UIObserveRequest(job_id=job_id, mode="active_window")
    obs_resp = ui_observe(obs_req)
    print(f"  -> Snapshot: {obs_resp.snapshot_id}, Elements: {obs_resp.element_count}")
    
    # Tìm textbox hoặc edit pane để gõ (Notepad edit control)
    target_ref = None
    for e in obs_resp.elements:
        if e.role in ["textbox", "document"]:
            target_ref = e.ref_id
            break
            
    if not target_ref:
        print("  -> Lỗi: Không tìm thấy Document/Textbox của Notepad.")
    else:
        # 2. Type Text (Xin chào)
        print(f"[2] Typing text vào {target_ref}...")
        type_req = UITypeTextRequest(
            job_id=job_id,
            text="xin chào, tôi đang kiểm thử UI Computer Use",
            strategy="clipboard_paste",
            snapshot_id=obs_resp.snapshot_id,
            ref_id=target_ref,
            verify=False
        )
        type_resp = ui_type_text(type_req)
        print(f"  -> Typed: {type_resp.typed}, Status: {type_resp.status}")
        
        # 3. Verify
        print("[3] Verifying text present...")
        ver_req = UIVerifyRequest(
            job_id=job_id,
            mode="text_present",
            text="kiểm thử",
            snapshot_id_before=obs_resp.snapshot_id
        )
        ver_resp = ui_verify(ver_req)
        print(f"  -> Verify passed: {ver_resp.passed}, Status: {ver_resp.status}")

    # Dọn dẹp
    print("[4] Đóng Notepad không lưu...")
    proc.kill()
    time.sleep(1)

def main():
    try:
        asyncio.run(test_session_a_notepad())
    except Exception as e:
        print(f"Test failed with error: {e}")

if __name__ == "__main__":
    main()
