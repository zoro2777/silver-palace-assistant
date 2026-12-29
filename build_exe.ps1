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

    Write-Host "[1/2] Syncing Python 3.12 environment with ocr and build extras..."
    & $uvPath sync --python 3.12 --python-preference only-managed --extra ocr --extra build --link-mode=copy
    if ($LASTEXITCODE -ne 0) {
        throw "uv sync failed with exit code $LASTEXITCODE"
    }

    $pyinstallerPath = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"
    if (-not (Test-Path $pyinstallerPath)) {
        throw "PyInstaller not found at $pyinstallerPath"
    }

    Write-Host "[2/2] Building SilverPalaceAssistant via PyInstaller..."
    & $pyinstallerPath --noconfirm --clean "packaging\silver_palace_assistant.spec"
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE"
    }

    $outputExe = "dist\SilverPalaceAssistant\SilverPalaceAssistant.exe"
    if (-not (Test-Path $outputExe)) {
        throw "Expected executable not found at $outputExe"
    }

    Write-Host ""
    Write-Host "Build succeeded!"
    Write-Host "Output: $outputExe"
    Write-Host "Full path: $(Resolve-Path $outputExe)"
}
finally {
    Pop-Location
}
