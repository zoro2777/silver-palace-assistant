"""GitHub Releases auto-updater (BetterGI / ZZZ-OD style self-updating Windows bundle)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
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


def cleanup_stale_update_staging(runtime_root: Path | None = None) -> bool:
    """Remove any leftover `_update_staging` folder from a completed/interrupted update."""
    root = runtime_root or get_runtime_root()
    staging = root / "_update_staging"
    if not staging.exists():
        return False
    shutil.rmtree(staging, ignore_errors=True)
    return not staging.exists()


def _ps_quote(value: str) -> str:
    """Escape a string for single-quoted PowerShell literals."""
    return "'" + value.replace("'", "''") + "'"


def _resolve_powershell_exe() -> str:
    """Return the full path to Windows PowerShell 5.1 (fallback to PATH)."""
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.exists() else "powershell.exe"


def _spawn_updater_script(script_path: Path, cwd: Path) -> subprocess.Popen:
    """Spawn PowerShell hidden from a Windows GUI (--windowed) process without DETACHED_PROCESS.

    IMPORTANT: On Windows, combining DETACHED_PROCESS (0x08) with CREATE_NO_WINDOW (0x08000000)
    from a GUI-subsystem process (PyInstaller --windowed / pythonw.exe) causes powershell.exe's
    ConsoleHost to exit immediately with code 0 before executing a single line of `-File`.
    Using CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP with DEVNULL stdio gives PowerShell a
    hidden console host so it runs reliably, survives parent os._exit(0), and shows no window.
    """
    flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(
        [
            _resolve_powershell_exe(),
            "-NoProfile",
            "-NonInteractive",
            "-InputFormat",
            "None",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ],
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )


def _append_python_updater_log(log_path: Path, message: str) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        from datetime import datetime

        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] [python] {message}\n")
    except Exception:
        pass


def launch_self_updater_and_exit(
    staged_dir: Path,
    runtime_root: Path | None = None,
    *,
    relaunch: bool = True,
    target_pid: int | None = None,
    script_dir: Path | None = None,
    force_spawn: bool = False,
) -> Path:
    """Spawn detached PowerShell script (in %TEMP%, UTF-8 BOM) to mirror updated files & clean staging.

    Fixes key Windows self-update pitfalls:
    - Script is written to %TEMP% with UTF-8 BOM (`utf-8-sig`) so PowerShell 5.1 handles Chinese paths
      and never locks `_update_staging` while deleting it.
    - Uses `robocopy /MIR` for directories like `_internal` (prevents PowerShell `Copy-Item` nesting
      `_internal\\_internal` and automatically retries locked DLLs).
    - Preserves user `config/`, `logs/`, and `captures/` untouched.
    - Deletes `_update_staging` (zip + extracted files) and self-deletes the temp `.ps1` cleanly.
    """
    root = (runtime_root or get_runtime_root()).resolve()
    staging_dir = root / "_update_staging"
    staged_resolved = staged_dir.resolve()
    exe_name = "SilverPalaceAssistant.exe"
    pid = os.getpid() if target_pid is None else int(target_pid)

    tmp_dir = (script_dir or Path(tempfile.gettempdir())).resolve()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    script_path = tmp_dir / f"sp_assistant_apply_update_{pid}.ps1"
    log_path = root / "logs" / "updater.log"

    ps_script = f"""
$ErrorActionPreference = 'Continue'
$targetPid = {pid}
$src = {_ps_quote(str(staged_resolved))}
$dst = {_ps_quote(str(root))}
$stagingDir = {_ps_quote(str(staging_dir))}
$exePath = Join-Path $dst {_ps_quote(exe_name)}
$logPath = {_ps_quote(str(log_path))}
$shouldRelaunch = {'$true' if relaunch else '$false'}

function Write-UpdateLog([string]$msg) {{
    try {{
        $logDir = Split-Path -Parent $logPath
        if ($logDir -and -not (Test-Path -LiteralPath $logDir)) {{
            New-Item -ItemType Directory -Path $logDir -Force | Out-Null
        }}
        $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
        Add-Content -LiteralPath $logPath -Value "[$ts] $msg" -Encoding UTF8
    }} catch {{}}
}}

Write-UpdateLog "Updater started: pid=$targetPid src=$src dst=$dst"

# 1. Wait for current process (and any SilverPalaceAssistant instance running from $dst) to exit
for ($i = 0; $i -lt 50; $i++) {{
    $alive = $false
    if ($targetPid -gt 0 -and (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {{
        $alive = $true
    }}
    $sameDirProcs = Get-Process -Name 'SilverPalaceAssistant' -ErrorAction SilentlyContinue | Where-Object {{
        try {{ $_.Path -and $_.Path.StartsWith($dst, [System.StringComparison]::OrdinalIgnoreCase) }} catch {{ $false }}
    }}
    if ($sameDirProcs) {{
        $alive = $true
    }}
    if (-not $alive) {{ break }}
    Start-Sleep -Milliseconds 300
}}

# Force-stop any hung target process from $dst so DLL locks are guaranteed released
if ($targetPid -gt 0) {{
    Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue
}}
Get-Process -Name 'SilverPalaceAssistant' -ErrorAction SilentlyContinue | Where-Object {{
    try {{ $_.Path -and $_.Path.StartsWith($dst, [System.StringComparison]::OrdinalIgnoreCase) }} catch {{ $false }}
}} | Stop-Process -Force -ErrorAction SilentlyContinue

Start-Sleep -Milliseconds 600

# Remove any accidental nested _internal\\_internal from older updaters
$nestedInternal = Join-Path (Join-Path $dst '_internal') '_internal'
if (Test-Path -LiteralPath $nestedInternal) {{
    Remove-Item -LiteralPath $nestedInternal -Recurse -Force -ErrorAction SilentlyContinue
}}

# 2. Replace application files while preserving user config/, logs/, captures/
$allOk = $true
if (-not (Test-Path -LiteralPath $src)) {{
    Write-UpdateLog "ERROR: staged source not found: $src"
    $allOk = $false
}} else {{
    $preserve = @('config', 'logs', 'captures', '_update_staging')
    Get-ChildItem -LiteralPath $src -Force | ForEach-Object {{
        if ($preserve -contains $_.Name) {{ return }}
        $destPath = Join-Path $dst $_.Name
        if ($_.PSIsContainer) {{
            if (-not (Test-Path -LiteralPath $destPath)) {{
                New-Item -ItemType Directory -Path $destPath -Force | Out-Null
            }}
            & robocopy $_.FullName $destPath /MIR /IS /IT /R:8 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
            $rc = $LASTEXITCODE
            Write-UpdateLog "Mirrored dir '$($_.Name)' -> exit=$rc"
            if ($rc -ge 8) {{
                $allOk = $false
            }}
        }} else {{
            $copied = $false
            for ($try = 1; $try -le 10; $try++) {{
                try {{
                    Copy-Item -LiteralPath $_.FullName -Destination $destPath -Force -ErrorAction Stop
                    $copied = $true
                    break
                }} catch {{
                    Start-Sleep -Milliseconds 400
                }}
            }}
            Write-UpdateLog "Copied file '$($_.Name)' -> ok=$copied"
            if (-not $copied) {{
                $allOk = $false
            }}
        }}
    }}
}}

# 3. Thoroughly delete _update_staging (downloaded zip + extracted folder)
if ($allOk -and (Test-Path -LiteralPath $stagingDir)) {{
    for ($try = 1; $try -le 10; $try++) {{
        Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $stagingDir)) {{ break }}
        cmd /c "rmdir /s /q `"$stagingDir`"" 2>$null | Out-Null
        if (-not (Test-Path -LiteralPath $stagingDir)) {{ break }}
        Start-Sleep -Milliseconds 400
    }}
    $cleaned = -not (Test-Path -LiteralPath $stagingDir)
    Write-UpdateLog "Cleaned _update_staging -> $cleaned"
}}

# 4. Relaunch updated application
if ($shouldRelaunch -and (Test-Path -LiteralPath $exePath)) {{
    Write-UpdateLog "Relaunching $exePath"
    $launched = Start-Process -FilePath $exePath -WorkingDirectory $dst -WindowStyle Normal -PassThru
    if ($launched) {{
        Write-UpdateLog "Relaunched pid=$($launched.Id)"
    }}
}}

# 5. Self-delete temporary updater script in %TEMP%
try {{
    Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue
}} catch {{}}
"""
    # UTF-8 with BOM is mandatory for Windows PowerShell 5.1 to decode Chinese/Unicode paths properly!
    script_path.write_text(ps_script.strip() + "\n", encoding="utf-8-sig")

    if sys.platform == "win32" and (is_frozen() or force_spawn):
        _append_python_updater_log(log_path, f"Spawning updater script={script_path} target_pid={pid}")
        proc = _spawn_updater_script(script_path, cwd=tmp_dir)
        _append_python_updater_log(log_path, f"Spawned powershell pid={proc.pid}")
    return script_path
