# Build standalone Windows desktop distribution for Silver Palace Assistant (--onedir)
$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $ProjectRoot

try {
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($null -ne $uvCmd) {
        $uvPath = $uvCmd.Source
    } elseif (Test-Path (Join-Path $env:USERPROFILE ".local\bin\uv.exe")) {
        $uvPath = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    } else {
        throw "uv executable not found in PATH or $env:USERPROFILE\.local\bin\uv.exe"
    }

    Write-Host "[1/3] Syncing Python 3.12 environment with ocr, dev, and build extras..."
    & $uvPath sync --python 3.12 --python-preference only-managed --extra ocr --extra dev --extra build --link-mode=copy
    if ($LASTEXITCODE -ne 0) {
        throw "uv sync failed with exit code $LASTEXITCODE"
    }

    $pyinstallerPath = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"
    if (-not (Test-Path $pyinstallerPath)) {
        throw "PyInstaller not found at $pyinstallerPath"
    }

    # Strip conda/miniconda from PATH during PyInstaller analysis so old conda DLLs (e.g. icuuc v58) are never bundled
    $origPath = $env:PATH
    $cleanPath = ($env:PATH -split ';' | Where-Object { $_ -and ($_ -notmatch '(?i)(miniconda|anaconda|conda)') }) -join ';'
    $env:PATH = $cleanPath

    Write-Host "[2/3] Building SilverPalaceAssistant via PyInstaller (clean PATH)..."
    try {
        & $pyinstallerPath --noconfirm --clean "packaging\silver_palace_assistant.spec"
        if ($LASTEXITCODE -ne 0) {
            throw "PyInstaller build failed with exit code $LASTEXITCODE"
        }
    }
    finally {
        $env:PATH = $origPath
    }

    $outputExe = "dist\SilverPalaceAssistant\SilverPalaceAssistant.exe"
    if (-not (Test-Path $outputExe)) {
        throw "Expected executable not found at $outputExe"
    }

    Write-Host "[3/3] Verifying built executable launches real Qt window without DLL errors..."
    $pyExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    & $pyExe -c "
import subprocess, time, sys, win32gui, win32process
p = subprocess.Popen([r'$((Resolve-Path $outputExe).Path)', 'gui', '--dry-run'])
found_main = False
found_err = []
try:
    for _ in range(40):
        time.sleep(0.25)
        if p.poll() is not None:
            break
        wins = []
        def _cb(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == p.pid:
                wins.append((win32gui.GetClassName(hwnd), win32gui.GetWindowText(hwnd)))
        win32gui.EnumWindows(_cb, None)
        for cls, title in wins:
            if '白银之城日常小助手' in title:
                found_main = True
            if cls == '#32770' or 'Failed to execute' in title or 'Unhandled exception' in title:
                found_err.append((cls, title))
        if found_main or found_err:
            break
finally:
    p.terminate()
    try:
        p.wait(timeout=3)
    except Exception:
        p.kill()
if found_err or not found_main:
    print(f'SMOKE_FAIL: found_main={found_main}, found_err={found_err}, returncode={p.returncode}')
    sys.exit(1)
print('SMOKE_OK: Real Qt GUI window launched cleanly!')
"
    if ($LASTEXITCODE -ne 0) {
        throw "Post-build GUI smoke verification failed!"
    }

    Write-Host ""
    Write-Host "Build succeeded!"
    Write-Host "Output: $outputExe"
    Write-Host "Full path: $(Resolve-Path $outputExe)"
}
finally {
    Pop-Location
}
