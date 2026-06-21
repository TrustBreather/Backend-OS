# -*- mode: python ; coding: utf-8 -*-
"""
Build spec for Windows Service EXE (windowed mode)
- Removes .py source files from datas (only bundles bytecode in exe)
- Keeps data directories (connectors/schemas/playbooks/conformance)
- Windowed mode (no console) for service
- Includes service-related hiddenimports
"""

from PyInstaller.building.datastruct import Tree

block_cipher = None

a = Analysis(
    ['service_wrapper.py'],  # Service entry point instead of launcher.py
    pathex=[],
    binaries=[],
    datas=[
        # Data files only (no .py source files)
        ('openapi_dispatch_endpoint_only.yaml', '.'),
        ('openapi_worker_only1.yaml', '.'),
        ('instruction_for_swarm.txt', '.'),
        ('instruction_for_worker.txt', '.'),
        ('extension bus', 'extension bus'),
        # Data directories required at runtime
        # NOTE: Connector .py files are bundled as bytecode in exe,
        # not as source in datas. Only manifests (.yaml/.json) and data files are in datas.
        ('./device_plane/connectors', 'connectors'),
        ('./schemas', 'schemas'),
        ('./playbooks', 'playbooks'),
        # Removed conformance/ - not needed for end-user runtime
        # Tree('./conformance', prefix='conformance'),
    ],
    hiddenimports=[
        # Core dependencies
        'uvicorn',
        'fastapi',
        'pydantic',
        'dotenv',
        'cryptography',
        'cryptography.hazmat.primitives.serialization',
        'cryptography.hazmat.primitives.asymmetric.ed25519',
        'PIL',
        # Windows API
        'win32api',
        'win32gui',
        'win32process',
        'win32con',
        # Windows Service stack (required for service mode)
        'win32serviceutil',
        'win32service',
        'win32event',
        'servicemanager',
        'pywintypes',
        # App modules (ensure they're bundled)
        'app',
        'run_server',
        # Security modules
        'anti_debugging',
        # Runtime dependencies (may be dynamically imported)
        'yaml',  # pyyaml - for YAML parsing
        'requests',  # For ngrok API calls
        'jsonpointer',  # For evidence contract validation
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
    name='gpt_agent_service',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # Windowed mode for service (no console window)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='logo_app.png',
)

