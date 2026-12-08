# Spatial Audio Hub

A Windows desktop audio router and spatial surround DSP console built with **Python (FastAPI + NumPy/SciPy + PyAudioWPatch + PyAV)** and an interactive **Web UI**.

## Features
- **Simultaneous Multi-Device Routing**: Stream audio concurrently to connected Bluetooth speakers/headphones, USB DACs, wired speakers, and HDMI outputs via Windows WASAPI.
- **Two Audio Sources**:
  - **Built-in Media Player**: Upload and play `.mp3`, `.wav`, `.flac`, `.ogg`, `.m4a`, `.aac`, `.opus` files (plus a built-in Spatial Surround Demo track).
  - **System Audio (WASAPI Loopback)**: Capture audio from Spotify, browsers, YouTube, or any Windows app and broadcast it across your speakers (with automatic feedback-loop protection).
- **2D Spatial Surround Stage**: Drag & drop speakers around the listener on an interactive 2D room canvas, or apply `Stereo`, `Quad`, `5.1 Theater`, and `Party Circle` presets with surround width & distance attenuation controls.
- **10-Band Equalizer (Master + Per-Speaker)**: Stateful biquad cascade EQ (`31 Hz` – `16 kHz`) with presets (`Flat`, `Bass Boost`, `Vocal Clarity`, `Surround Theater`, `Electronic`, `Acoustic`, `Night Mode`).
- **Master & Individual Volume + Sync**: Master volume/mute, per-device volume/mute/solo, per-device `0–500 ms` Bluetooth latency sync delay, and per-speaker `Ping` test chime.

## Windows Bluetooth Note
Pair and connect your Bluetooth devices in **Windows Settings → Bluetooth & devices** first, and select **Stereo** endpoints (avoid **Hands-Free** endpoints for media playback). Note that standard single-adapter Windows Bluetooth Classic hardware typically limits simultaneous active A2DP streams (1–2 depending on the Bluetooth chip/driver) unless using Bluetooth LE Audio / Auracast or additional USB Bluetooth adapters, whereas USB, 3.5mm wired, and HDMI endpoints can all be combined freely.

## Running
Double-click `start.bat` or run in terminal:
```cmd
.\start.bat
```
Or via PowerShell bypassing script policy:
```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```
Or manually:
```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8765
```

## Testing
```powershell
uv run pytest
```
