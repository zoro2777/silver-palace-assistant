# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir build spec for Silver Palace Assistant (GUI desktop app)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

PROJECT_ROOT = Path(SPECPATH).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"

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
