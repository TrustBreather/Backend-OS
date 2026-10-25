import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "backend_update_helper.ps1"


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="PowerShell is required")
def test_helper_force_stops_only_recorded_parent_pid_and_rolls_back(tmp_path):
    old_bytes = b"old-executable"
    candidate_bytes = b"candidate-executable"
    recorded_parent = subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Start-Sleep -Seconds 20"]
    )
    try:
        target = tmp_path / "gpt_agent.exe"
        candidate = tmp_path / "candidate.exe"
        backup = tmp_path / "gpt_agent.exe.backup"
        result = tmp_path / "result.json"
        state = tmp_path / "state.json"
        stdout = tmp_path / "candidate.stdout.log"
        stderr = tmp_path / "candidate.stderr.log"
        target.write_bytes(old_bytes)
        candidate.write_bytes(candidate_bytes)
        state.write_text(json.dumps({
            "schema_version": 1,
            "parent_pid": recorded_parent.pid,
            "target_path": str(target),
            "candidate_path": str(candidate),
            "backup_path": str(backup),
            "expected_sha256": hashlib.sha256(candidate_bytes).hexdigest().upper(),
            "expected_bytes": len(candidate_bytes),
            "health_url": "http://127.0.0.1:1/health",
            "health_timeout_sec": 15,
            "parent_exit_grace_sec": 1,
            "parent_force_kill_timeout_sec": 4,
            "candidate_stdout_path": str(stdout),
            "candidate_stderr_path": str(stderr),
            "state_path": str(state),
            "result_path": str(result),
        }), encoding="utf-8")

        completed = subprocess.run([
            "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(HELPER), "-StatePath", str(state),
        ], capture_output=True, text=True, timeout=30, check=False)

        assert completed.returncode != 0
        assert recorded_parent.wait(timeout=5) is not None
        payload = json.loads(result.read_text(encoding="utf-8-sig"))
        assert payload["diagnostics"]["parent_pid"] == recorded_parent.pid
        assert payload["diagnostics"]["parent_termination"] == "forced"
        assert Path(payload["diagnostics"]["runtime_temp_dir"]).parent == state.parent
        assert Path(payload["diagnostics"]["failed_candidate_path"]).parent == state.parent
        assert payload["diagnostics"]["failed_candidate_path"].endswith("failed-candidate.exe")
        assert not list(tmp_path.glob("gpt_agent.exe.failed.*"))
        assert target.read_bytes() == old_bytes
    finally:
        if recorded_parent.poll() is None:
            recorded_parent.kill()
