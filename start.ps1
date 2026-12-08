$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$uv = "$env:USERPROFILE\.local\bin\uv.exe"
if (-not (Test-Path $uv)) {
    $uv = "uv"
}

Write-Host "Starting cue (all) on http://0.0.0.0:8765 (LAN-enabled for Party Jam) ..." -ForegroundColor Cyan
Start-Process "http://127.0.0.1:8765"
& $uv run uvicorn app.main:app --host 0.0.0.0 --port 8765
