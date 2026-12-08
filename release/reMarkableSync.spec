# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for RemarkableSync Unified Tool
This creates a standalone executable for the unified backup and conversion tool.
"""

import sys
from pathlib import Path

block_cipher = None

# Determine platform-specific settings
if sys.platform == 'darwin':
    # macOS specific settings
    icon_file = None  # Can add .icns file here
elif sys.platform == 'win32':
    # Windows specific settings
    icon_file = None  # Can add .ico file here
else:
    icon_file = None

a = Analysis(
    ['../reMarkableSync.py'],
    pathex=['..'],
    binaries=[],
    datas=[
        ('../remarkablesync/logo.png', 'remarkablesync'),
        ('../remarkablesync/_vendor/rmc/LICENSE', 'remarkablesync/_vendor/rmc'),
        ('../remarkablesync/_vendor/rmc/README.md', 'remarkablesync/_vendor/rmc'),
        ('../remarkablesync/_vendor/rmscene/LICENSE', 'remarkablesync/_vendor/rmscene'),
        ('../remarkablesync/_vendor/rmscene/README.md', 'remarkablesync/_vendor/rmscene'),
    ],
    hiddenimports=[
        'remarkablesync',
        'remarkablesync.__version__',
        'remarkablesync.backup',
        'remarkablesync.backup.backup_manager',
        'remarkablesync.backup.connection',
        'remarkablesync.backup.metadata',
        'remarkablesync.converters',
        'remarkablesync.converters.base_converter',
        'remarkablesync.converters.v4_converter',
        'remarkablesync.converters.v5_converter',
        'remarkablesync.converters.v6_converter',
        'remarkablesync._vendor.rmc.exporters.svg',
        'remarkablesync.template_renderer',
        'remarkablesync.hybrid_converter',
        'remarkablesync.commands',
        'remarkablesync.commands.backup_command',
        'remarkablesync.commands.convert_command',
        'remarkablesync.commands.sync_command',
        'remarkablesync.utils',
        'remarkablesync.utils.logging',
        'paramiko',
        'scp',
        'click',
        'cryptography',
        'requests',
        'keyring',
        # PDF conversion dependencies
        'pypdf',
        'svglib',
        'reportlab',
        'reportlab.pdfgen',
        'reportlab.lib',
        'reportlab.lib.utils',
        # PIL/Pillow - required by reportlab
        'PIL',
        'PIL.Image',
        'PIL.ImageDraw',
        'PIL.ImageFont',
        'PIL.ImageColor',
        'PIL._imaging',
        'PIL.ImageTk',
        'tkinter',
        'tkinter.ttk',
        # Additional hidden imports for paramiko/cryptography
        'cryptography.hazmat.backends.openssl',
        'cryptography.hazmat.bindings._openssl',
        '_cffi_backend',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib',
        'numpy',
        'pandas',
        'scipy',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='RemarkableSync',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='RemarkableSync',
)
