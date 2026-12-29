"""Frozen-aware path resolution helpers for source runs and PyInstaller bundles."""

from __future__ import annotations

import sys
from pathlib import Path

__all__ = [
    "is_frozen",
    "get_bundle_root",
    "get_runtime_root",
    "get_assets_dir",
    "get_config_root",
    "get_captures_dir",
]


def is_frozen() -> bool:
    """Return True when running inside a frozen bundle (e.g. PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    """Return the read-only bundle root containing packaged `assets/`.

    - Frozen: `Path(sys._MEIPASS)` if `(Path(sys._MEIPASS) / "assets").exists()`,
      otherwise the directory containing the executable (`sys.executable`).
    - Source: walks up parents from this file until `assets/game_data` is found,
      falling back to `Path.cwd()`.
    """
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass is not None:
            meipass_path = Path(meipass)
            if (meipass_path / "assets").exists():
                return meipass_path
        return Path(sys.executable).resolve().parent

    cur = Path(__file__).resolve()
    for parent in (cur.parent, *cur.parents):
        if (parent / "assets" / "game_data").exists():
            return parent
    return Path.cwd()


def get_runtime_root() -> Path:
    """Return the writable runtime root for `config/`, `captures/`, and `logs/`.

    - Frozen: directory next to the `.exe` (`Path(sys.executable).resolve().parent`).
    - Source: same as `get_bundle_root()`.
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return get_bundle_root()


def get_assets_dir(project_root: Path | None = None) -> Path:
    """Return the `assets` directory (defaults to bundle root)."""
    base = Path(project_root) if project_root is not None else get_bundle_root()
    return base / "assets"


def get_config_root(project_root: Path | None = None) -> Path:
    """Return the writable `config` directory (defaults to runtime root)."""
    base = Path(project_root) if project_root is not None else get_runtime_root()
    return base / "config"


def get_captures_dir(project_root: Path | None = None) -> Path:
    """Return the writable `captures` directory (defaults to runtime root)."""
    base = Path(project_root) if project_root is not None else get_runtime_root()
    return base / "captures"
