# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir build spec for Silver Palace Assistant (GUI desktop app)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

PROJECT_ROOT = Path(SPECPATH).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
ICON_PATH = PROJECT_ROOT / "assets" / "icons" / "silver_palace_assistant.ico"

datas = [
    (str(PROJECT_ROOT / "assets"), "assets"),
    (str(PROJECT_ROOT / "config" / "profiles" / "default.yml"), "config/profiles"),
]

binaries = []

# Collect Fluent Widgets theme/icon/translation resources
try:
    datas += collect_data_files("qfluentwidgets")
except Exception:
    pass

# Collect optional RapidOCR models/configs and ONNX Runtime native DLLs if installed
try:
    datas += collect_data_files("rapidocr_onnxruntime")
except Exception:
    pass

try:
    binaries += collect_dynamic_libs("onnxruntime")
except Exception:
    pass

hiddenimports = [
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtSvg",
    "qfluentwidgets",
    "onnxruntime",
    "rapidocr_onnxruntime",
    "win32api",
    "win32con",
    "win32gui",
    "sp_assistant.gui.app",
    "sp_assistant.gui.overlay",
    "sp_assistant.gui.hotkeys",
]

excludes = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.Qt3DCore",
    "PySide6.QtQuick",
    "PySide6.QtQml",
    "matplotlib",
    "tkinter",
]

a = Analysis(
    [str(SRC_DIR / "sp_assistant" / "__main__.py")],
    pathex=[str(SRC_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# CRITICAL Windows fix: never bundle conda/system ICU or UCRT shims into _internal.
# Qt6Core.dll links against Windows 10/11 System32 icuuc.dll (unversioned symbols);
# bundling an old icuuc.dll (e.g. miniconda ICU 58) causes WinError 127 on QtWidgets import.
_BLOCKED_DLL_PREFIXES = (
    "icuuc",
    "icudt",
    "icuin",
    "api-ms-win-",
    "ucrtbase.dll",
)
a.binaries = [
    b for b in a.binaries
    if not Path(b[0]).name.lower().startswith(_BLOCKED_DLL_PREFIXES)
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SilverPalaceAssistant",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
    icon=str(ICON_PATH) if ICON_PATH.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SilverPalaceAssistant",
)
