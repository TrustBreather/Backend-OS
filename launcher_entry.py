"""Small PyInstaller entrypoint for the Nuitka-compiled launcher module."""

import sys


def _dispatch_submodule() -> bool:
    if len(sys.argv) >= 3 and sys.argv[1] == "-m":
        module_name = sys.argv[2]
        sys.argv = [sys.argv[0]] + sys.argv[3:]
        if module_name == "mcp_core.mcp_stdio":
            from mcp_core.mcp_stdio import main as mcp_main

            sys.exit(mcp_main())
        import runpy

        runpy.run_module(module_name, run_name="__main__", alter_sys=True)
        return True
    return False


if __name__ == "__main__":
    if not _dispatch_submodule():
        from launcher import main

        main()
