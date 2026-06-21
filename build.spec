# -*- mode: python ; coding: utf-8 -*-
"""
Default build spec (Owner mode - console)
For service mode, use build_service.spec
For optimized owner mode without .py files, use build_owner.spec
"""

from PyInstaller.building.datastruct import Tree

block_cipher = None

a = Analysis(
    ['launcher.py'],
    pathex=[],
    binaries=[],
    datas=[
        # Data files only (removed .py source files - they're bundled as bytecode in exe)
        # ('openapi.yaml', '.'),
        ('openapi_dispatch_endpoint_only.yaml', '.'),
        ('openapi_worker_only1.yaml', '.'),
        ('SWARM_AI_GUIDANCE.md', '.'),
        # ('GPT_INSTRUCTIONS.txt', '.'),
        ('instruction_for_swarm.txt', '.'),
        ('instruction_for_worker.txt', '.'),
        ('openclaw.json', '.'),
        ('extension bus', 'extension bus'),
        # Force bundle app.py if not picked up
        ('app.py', '.'),
        ('safe_mode_support.py', '.'),
        # Data directories required at runtime
        # NOTE: Connector .py files are bundled as bytecode in exe,
        # not as source in datas. Only manifests (.yaml/.json) and data files are in datas.
        # ('./device_plane/connectors', 'connectors'),
        # ('./schemas', 'schemas'),
        # ('./device_plane/playbooks', 'playbooks'),
        # ('./device_plane/verbs', 'verbs'),
    ],
    hiddenimports=[
        # Security modules
        'anti_debugging',
        # Core web framework
        'uvicorn',
        'app',
        'fastapi',
        'pydantic',
        'dotenv',
        # Cryptography (license verification)
        'cryptography',
        'cryptography.hazmat.primitives.serialization',
        'cryptography.hazmat.primitives.asymmetric.ed25519',
        # Image processing
        'PIL',
        # Windows API
        'win32api',
        'win32gui',
        'win32process',
        'win32con',
        # Runtime dependencies (may be dynamically imported)
        'yaml',  # pyyaml - for YAML parsing (connector manifests, playbooks)
        'requests',  # For ngrok API calls
        'jsonpointer',  # For evidence contract validation
        # Device discovery libraries (dynamically imported)
        'usb',  # pyusb - USB device discovery
        'usb.core',
        'usb.util',
        'serial',  # pyserial - Serial port discovery
        'serial.tools.list_ports',
        'zeroconf',  # mDNS discovery
        'zeroconf._services',
        'pybluez',  # Bluetooth discovery (Linux/Mac)
        'upnpclient',  # UPnP discovery
        # Core runtime modules (ensure they're bundled)
        'device_plane.utils.connector_manifest',
        'device_plane.device_manager',
        'device_plane.verb_executor',
        'device_plane.playbook_executor',
        'device_plane.connector_runtime',
        'device_plane.canonical_pipeline',
        'device_plane.evidence.normalize',
        'device_plane.evidence.validator',
        'device_plane.evidence.contract_validator',
        'device_plane.verb_registry',
        'device_plane.utils.playbook_loader',
        'device_plane.utils.manifest_validator',
        'device_plane.utils.connector_migrator',
        'device_plane.utils.playbook_migrator',
        'utils.auth_verifier',
        'setup_files',
        'openai_bridge',
        'ui_computer_use',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='gpt_agent',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='logo_app.png',
    version='version_info.txt',
)

