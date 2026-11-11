import os
from pathlib import Path
import subprocess
import sys
import textwrap


ROOT = Path(__file__).resolve().parents[2]


def test_packaged_launcher_refreshes_manual_replacement_but_fails_closed_for_update():
    script = textwrap.dedent(
        """
        import os
        import pathlib
        import sys

        import launcher
        import setup_files

        sys.frozen = True
        calls = []
        setup_files.refresh_managed_bundle_assets = lambda path: calls.append(str(path)) or False
        target = pathlib.Path(r"C:\\BackendOSClient")
        (target / ".env").unlink(missing_ok=True)

        os.environ.pop("BACKENDOS_REFRESH_MANAGED_ASSETS", None)
        os.environ.pop("BACKENDOS_ELECTRON_AUTO_START", None)
        os.environ.pop("MCP_SCANNER_AUTO_START", None)
        assert launcher.refresh_packaged_bundle_assets(target) is True
        assert calls == [str(target)]

        calls.clear()
        (target / ".env").parent.mkdir(parents=True, exist_ok=True)
        (target / ".env").write_text("BACKENDOS_ELECTRON_AUTO_START=1\\n", encoding="utf-8")
        assert launcher.refresh_packaged_bundle_assets(target) is False
        assert calls == [str(target)]

        calls.clear()
        os.environ["BACKENDOS_REFRESH_MANAGED_ASSETS"] = "1"
        assert launcher.refresh_packaged_bundle_assets(target) is False
        assert calls == [str(target)]
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
