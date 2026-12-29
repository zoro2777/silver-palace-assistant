# Launch Silver Palace Assistant GUI
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
.\.venv\Scripts\sp-assistant.exe gui @args
