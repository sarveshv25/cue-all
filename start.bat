@echo off
cd /d "%~dp0"
set "UV_EXE=%USERPROFILE%\.local\bin\uv.exe"
if not exist "%UV_EXE%" set "UV_EXE=uv"

echo Starting cue (all) on http://0.0.0.0:8765 (LAN-enabled for Party Jam) ...
start "" "http://127.0.0.1:8765"
"%UV_EXE%" run uvicorn app.main:app --host 0.0.0.0 --port 8765
pause
