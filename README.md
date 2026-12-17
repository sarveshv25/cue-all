<div align="center">

<img src="assets/cue-all-hero.svg" alt="cue (all) — Rotating Disc & Live Sync Banner" width="100%"/>

<br/><br/>

[![Build & OTA](https://github.com/sarveshv25/cue-all/actions/workflows/build-and-sync.yml/badge.svg)](https://github.com/sarveshv25/cue-all/actions/workflows/build-and-sync.yml)
![Windows WASAPI](https://img.shields.io/badge/Windows-WASAPI%20Loopback-0B0C0E?style=flat-square&logo=windows&logoColor=FF5500)
![Android AAudio](https://img.shields.io/badge/Android-AAudio%20%2B%20Rust-0B0C0E?style=flat-square&logo=android&logoColor=22C55E)
![Sample Rate](https://img.shields.io/badge/Pipeline-48.0%20kHz%20Float32-0B0C0E?style=flat-square)
![Sync Skew](https://img.shields.io/badge/Inter--Device%20Skew-0.0%20ms-0B0C0E?style=flat-square)

</div>

---

**cue (all)** routes live OS system audio simultaneously to multiple Bluetooth headphones, speakers, USB DACs, and wired/HDMI outputs with **0.0 ms inter-device phase skew**. Built around a real-time **48.0 kHz Float32** DSP pipeline (`WASAPI` on Windows, `AAudio` + `cpal` in Rust on Android) and a frosted-glass spatial console.

---

## Core Capabilities

| Subsystem | What It Does |
| :--- | :--- |
| **System Audio Loopback** | Captures any audio playing on your OS (Spotify, YouTube, browsers, games, local media) directly at the driver level with automatic feedback-loop protection. |
| **Zero-Skew SyncMonitorEngine** | Polls hardware presentation timestamps every `25 ms` (`IAudioClock::GetPosition` / `AAudio`), holds faster endpoints in a sub-millisecond delay line, and caps per-device SPSC ring buffers at `8.0 ms` (`384` frames). |
| **Unified 48.0 kHz Float32 & ASRC** | Resamples `44.1 kHz` and mismatched Bluetooth endpoints in real time using a Cubic Asynchronous Sample Rate Converter (`CubicASRC`) and protects peaks with a `-0.3 dBFS` brickwall limiter. |
| **A2DP Bandwidth Lock** | Automatically disables Hands-Free Telephony (`HFP/SCO`) on connected headsets so Bluetooth bandwidth remains dedicated to high-bitrate stereo playback. |
| **2D Spatial Node Radar** | Drag linked devices around the listener (`Party`, `Stereo`, `Quad`, `5.1`) with live distance attenuation, surround width, and per-device role assignment. |
| **10-Band EQ & Scroll Volume** | Master and per-device `31 Hz – 16 kHz` biquad EQ (`EQ ▾` popover) plus mouse-wheel scroll volume control with per-block linear gain ramping (zero zipper clicks). |
| **SubZero Assistant** | Built-in frosted-glass drawer for setup Q&A, live latency diagnostics, and structured feature idea logging (with one-click GitHub issue creation). |

---

## Signal Pipeline

<div align="center">
  <img src="assets/architecture-sync.svg" alt="cue (all) Signal & Sync Pipeline" width="100%"/>
</div>

---

## Windows Desktop Guide

### 1. Prerequisites
- **Windows 10 / 11** (64-bit)
- **Python 3.12+** and [`uv`](https://docs.astral.sh/uv/) (recommended)
- Bluetooth headphones/speakers paired in **Windows Settings → Bluetooth & devices**

> **Tip:** Always pair and connect your Bluetooth devices in Windows before launching or clicking **Scan Devices**. `cue (all)` automatically targets **Stereo (A2DP)** endpoints and suppresses **Hands-Free (HFP/SCO)** profiles.

### 2. Installation & Launch
Clone the repository and run the launcher:

```powershell
git clone https://github.com/sarveshv25/cue-all.git
cd cue-all
.\start.bat
```

Or launch via PowerShell / `uv` directly:

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
# or:
uv run uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Open your browser to **`http://127.0.0.1:8765`** (automatically opened by `start.bat`).

### 3. Using the Console
1. **Check the Top Bar Status Pill:** Hover over **`Sync Locked · 0.0 ms`** next to `cue (all)` to inspect live Inter-Device Skew, Sample Rate, Ring Buffer Cap (`8.0 ms / 384f`), DSP Latency (`< 1.0 ms`), XRuns, and A2DP status.
2. **Filter Device Type & Channel Mode:**
   - **Device Filter:** Choose **`Mixed`**, **`Earphones`**, or **`Speakers`** depending on the connected hardware you want active.
   - **Channel Mode:** Choose **`Smart Auto`** (adapts per device category), **`Mono`**, or **`Stereo`**.
3. **Link Devices:** Click **`Scan Devices`** if you just connected a new headset, then click **`Link`** beside each output you want in unison.
4. **Position on the 2D Spatial Radar:** Drag any linked device node around the center listener, or switch between **`Party`**, **`Stereo`**, **`Quad`**, and **`5.1`** presets.
5. **Adjust Volume & EQ:**
   - Scroll your mouse wheel directly over the **Master** slider or any **per-device** slider in the bottom bar to smoothly adjust levels.
   - Click **`EQ ▾`** in the bottom-right corner to open the 10-band equalizer and presets.
6. **SubZero Chat:** Click **`SubZero Chat`** in the top-right to ask setup questions, log latency feedback, or save feature ideas.

> **Windows Bluetooth Hardware Note:** Standard single-adapter Windows Bluetooth Classic chips typically allow 1–2 simultaneous active A2DP streams (hardware/driver dependent) unless using Bluetooth LE Audio / Auracast or a secondary USB Bluetooth adapter. USB DACs, 3.5 mm wired outputs, and HDMI devices can be combined freely alongside Bluetooth.

---

## Android Guide

The Android app wraps the frosted-glass console with Capacitor and links a native Rust `AAudio` / `cpal` core (`libcue_audio_core.so` for `arm64-v8a` & `armeabi-v7a`) for low-latency system audio capture and multi-device routing.

### 1. Install the APK
1. Go to the [**Releases (`ota-latest`)**](https://github.com/sarveshv25/cue-all/releases/tag/ota-latest) page on GitHub.
2. Download **`app-debug.apk`** on your Android device (Android 10 / API 29+ required for `AudioPlaybackCapture`).
3. Allow **Install from unknown sources** for your browser/file manager if prompted, and install **cue (all)**.

### 2. Automatic Live OTA Updates
You do **not** need to reinstall the APK for UI or SubZero updates:
- Every push to `main` builds a fresh web bundle (`dist/cue-all-ota.zip`) and publishes `live-update.json` to `gh-pages`.
- Whenever you open **cue (all)** on Android, `@capawesome/capacitor-live-update` checks `ota-config.json` and pulls the latest UI automatically.

### 3. Permissions & First-Time Setup
1. **Bluetooth Permissions:** When prompted on first launch, allow **Nearby devices / Bluetooth Connect & Scan** so `cue (all)` can enumerate connected A2DP / LE Audio headsets and speakers.
2. **System Audio Capture (`AudioPlaybackCapture`):**
   - Tap **Start System Capture** (or **Link** on a device) and accept the Android **MediaProjection** ("Start recording or casting") prompt.
   - `cue (all)` captures internal playback audio only (no microphone recording) and routes it to your linked Bluetooth devices.
3. **Multi-Device Output on Android:**
   - For **Bluetooth LE Audio / Auracast** devices (Android 13+), multiple earbuds/speakers can stream in hardware unison.
   - On **Samsung** devices, enabling **Media Output → Dual Audio** lets two Classic Bluetooth A2DP devices play simultaneously while `cue (all)` manages spatialization and EQ.

---

## Repository Layout

```text
cue-all/
├── .github/
│   ├── ISSUE_TEMPLATE/         # Bug & feature idea templates
│   └── workflows/
│       └── build-and-sync.yml  # Backend pytest -> Live OTA -> Rust NDK & Android APK CI
├── assets/
│   ├── cue-all-hero.svg        # Animated rotating-disc hero banner
│   └── architecture-sync.svg   # 48.0 kHz signal & SyncMonitorEngine diagram
├── app/
│   ├── main.py                 # FastAPI server, REST endpoints & WebSocket telemetry
│   ├── audio_engine.py         # LoopbackCaptureWorker, SyncMonitorEngine & DeviceOutputWorker
│   ├── dsp.py                  # CubicASRC, 10-band Biquad EQ, DelayLine & brickwall limiter
│   ├── wasapi_sync.py          # Windows WASAPI shared-event clock polling & A2DP/HFP lock
│   ├── bluetooth.py            # Device classification, codec & MAC detection
│   ├── subzero.py              # SubZero assistant & SQLite/JSON feedback log
│   └── models.py               # Pydantic schemas & telemetry models
├── static/                     # Frosted-glass web UI + Capacitor OTA bundle source
├── native/
│   └── cue_audio_core/         # Rust AAudio / cpal native engine for Android
├── android/                    # Capacitor Android shell & Java bridge (CueAllAudioPlugin)
├── scripts/
│   └── prepare-ota.mjs         # Stages static/ -> dist/ with version.json for OTA
├── tests/                      # FastAPI & DSP unit/integration tests
├── start.bat / start.ps1       # One-click Windows launchers
├── capacitor.config.json       # Capacitor & LiveUpdate configuration
└── pyproject.toml              # Python dependencies & pytest config
```

---

## Development & Testing

Run the backend test suite locally:

```powershell
uv run pytest -v
```

Stage a local OTA web bundle:

```powershell
npm install
npm run build:ota
```

Every push to `main` automatically runs:
1. **`test-backend`** — executes `pytest` on Ubuntu (`Python 3.12`).
2. **`publish-live-ota`** — builds `dist/`, deploys to `gh-pages`, and updates `ota-latest`.
3. **`build-android-apk`** — cross-compiles `native/cue_audio_core` via `cargo-ndk`, syncs Capacitor, assembles `app-debug.apk`, and attaches it to the `ota-latest` release.
