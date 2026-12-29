# Build SilverPalaceAssistant.exe and package portable GitHub Release ZIP + SHA256SUMS.txt
$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $ProjectRoot

try {
    & powershell -ExecutionPolicy Bypass -File (Join-Path $ProjectRoot "build_exe.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "build_exe.ps1 failed with exit code $LASTEXITCODE"
    }

    $pyExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    $version = (& $pyExe -c "import sp_assistant; print(sp_assistant.__version__)").Trim()
    $tag = "v$version"
    $zipName = "SilverPalaceAssistant-$tag-win64.zip"
    $zipPath = Join-Path $ProjectRoot "dist\$zipName"
    $shaPath = Join-Path $ProjectRoot "dist\SHA256SUMS.txt"

    if (Test-Path $zipPath) {
        Remove-Item $zipPath -Force
    }

    Write-Host ""
    Write-Host "Packaging portable release archive: $zipName ..."
    Compress-Archive -Path (Join-Path $ProjectRoot "dist\SilverPalaceAssistant") -DestinationPath $zipPath -Force

    $hash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash
    "$hash  $zipName" | Out-File -FilePath $shaPath -Encoding ascii

    Write-Host "Release package ready!"
    Write-Host "  ZIP:    $zipPath"
    Write-Host "  SHA256: $hash"
}
finally {
    Pop-Location
}
