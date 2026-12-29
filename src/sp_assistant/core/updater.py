"""GitHub Releases auto-updater (BetterGI / ZZZ-OD style self-updating Windows bundle)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import requests

from sp_assistant import __version__
from sp_assistant.core.paths import get_runtime_root, is_frozen

DEFAULT_GITHUB_REPO = "zoro2777/silver-palace-assistant"


@dataclass
class ReleaseInfo:
    tag_name: str
    version: str
    name: str
    body: str
    html_url: str
    asset_name: str
    download_url: str
    asset_size: int = 0


def parse_semver(version_str: str) -> tuple[int, ...]:
    cleaned = version_str.strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    return tuple(int(n) for n in nums[:3]) if nums else (0, 0, 0)


def is_newer_version(remote_version: str, local_version: str = __version__) -> bool:
    return parse_semver(remote_version) > parse_semver(local_version)


def check_latest_release(
    repo: str = DEFAULT_GITHUB_REPO,
    timeout_sec: float = 8.0,
    token: str | None = None,
) -> ReleaseInfo | None:
    """Query GitHub Releases API for the latest release and Windows zip asset."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"SilverPalaceAssistant/{__version__}",
    }
    tok = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        headers["Authorization"] = f"Bearer {tok}"

    resp = requests.get(url, headers=headers, timeout=timeout_sec)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()

    tag = str(data.get("tag_name") or "")
    assets = data.get("assets") or []
    chosen = None
    for asset in assets:
        aname = str(asset.get("name") or "")
        if aname.lower().endswith(".zip") and ("win" in aname.lower() or "silverpalace" in aname.lower()):
            chosen = asset
            break
    if chosen is None and assets:
        for asset in assets:
            if str(asset.get("name") or "").lower().endswith(".zip"):
                chosen = asset
                break

    return ReleaseInfo(
        tag_name=tag,
        version=tag.lstrip("vV"),
        name=str(data.get("name") or tag),
        body=str(data.get("body") or ""),
        html_url=str(data.get("html_url") or f"https://github.com/{repo}/releases"),
        asset_name=str(chosen.get("name") or "") if chosen else "",
        download_url=str(chosen.get("browser_download_url") or "") if chosen else "",
        asset_size=int(chosen.get("size") or 0) if chosen else 0,
    )


def download_and_stage_update(
    release: ReleaseInfo,
    runtime_root: Path | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> Path:
    """Download the release zip and extract it into `_update_staging/new/`."""
    if not release.download_url:
        raise ValueError("该版本 Release 未包含可下载的 Windows zip 压缩包")

    root = runtime_root or get_runtime_root()
    staging = root / "_update_staging"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    zip_path = staging / (release.asset_name or "update.zip")
    with requests.get(release.download_url, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length") or release.asset_size or 0)
        done = 0
        with zip_path.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=131072):
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                if progress_cb is not None:
                    progress_cb(done, total)

    extract_dir = staging / "extracted"
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    # Unwrap single top-level folder (e.g. SilverPalaceAssistant/) if zip contains one
    children = list(extract_dir.iterdir())
    if len(children) == 1 and children[0].is_dir():
        return children[0]
    return extract_dir


def launch_self_updater_and_exit(
    staged_dir: Path,
    runtime_root: Path | None = None,
) -> Path:
    """Spawn detached PowerShell script to swap updated files (preserving config/ & logs/) and relaunch."""
    root = runtime_root or get_runtime_root()
    script_path = root / "_update_staging" / "_apply_update.ps1"
    exe_name = "SilverPalaceAssistant.exe"
    pid = os.getpid()

    ps_script = f"""
$ErrorActionPreference = 'SilentlyContinue'
$targetPid = {pid}
for ($i = 0; $i -lt 60; $i++) {{
    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 300
}}
Start-Sleep -Milliseconds 500
$src = '{str(staged_dir)}'
$dst = '{str(root)}'
Get-ChildItem -Path $src -Force | ForEach-Object {{
    if ($_.Name -in @('config', 'logs', 'captures', '_update_staging')) {{ return }}
    $destPath = Join-Path $dst $_.Name
    if (Test-Path $destPath) {{
        Remove-Item -Path $destPath -Recurse -Force -ErrorAction SilentlyContinue
    }}
    Copy-Item -Path $_.FullName -Destination $destPath -Recurse -Force
}}
$exePath = Join-Path $dst '{exe_name}'
if (Test-Path $exePath) {{
    Start-Process -FilePath $exePath -WorkingDirectory $dst
}}
Start-Sleep -Seconds 2
Remove-Item -Path (Join-Path $dst '_update_staging') -Recurse -Force -ErrorAction SilentlyContinue
"""
    script_path.write_text(ps_script.strip(), encoding="utf-8")

    if sys.platform == "win32" and is_frozen():
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            creationflags=0x00000008,  # DETACHED_PROCESS
        )
    return script_path
