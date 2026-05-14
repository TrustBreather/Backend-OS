"""
Device/Connector Plane

This package contains all Device and Connector Plane functionality,
separated from the Kernel Plane for cleaner architecture.

Components:
- device_manager: Core device discovery and management
- connector_runtime: Connector execution engine
- connectors: Connector implementations (56 connectors)
- verbs: Verb definitions and execution
- playbooks: Playbook definitions and execution
- evidence: Evidence collection and validation
- utils: Device-specific utilities

Usage:
    from device_plane import DeviceManager
    
    manager = DeviceManager()
    devices = manager.scan()
"""

__version__ = "0.3.0"

# Re-export main components for convenience
try:
    from .device_manager import DeviceManager
    from .device_models import DeviceInfo, DeviceState
    
    __all__ = ["DeviceManager", "DeviceInfo", "DeviceState"]
except ImportError:
    # During initial setup, these may not be available yet
    __all__ = []
