# -*- mode: python ; coding: utf-8 -*-
# Build spec for install_service.exe (standalone helper tool)

block_cipher = None

a = Analysis(
    ['install_service.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[
        'win32serviceutil',  # For service installation
        'win32service',  # Service framework
        'ctypes',  # For admin check
        'pathlib',
        'subprocess',
        'os',
        'sys',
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
    name='install_service',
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
)
