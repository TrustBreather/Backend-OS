"""Standalone UI-engine router package.

Only the UI router is included here. The larger Backend-OS kernel routers
for filesystem, terminal, devices, commands, and jobs are intentionally not
part of this snapshot.
"""

from . import ui

__all__ = ["ui"]
