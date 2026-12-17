from __future__ import annotations

import json
import os
import re
import subprocess
from .models import BluetoothDeviceInfo


def extract_mac_from_instance_id(instance_id: str) -> str:
    """Extract formatted Bluetooth MAC address from Windows PnP DEV_<HEX12> instance ID."""
    match = re.search(r"DEV_([0-9A-Fa-f]{12})", instance_id or "")
    if not match:
        return ""
    raw = match.group(1).upper()
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def infer_codec_label(name: str, connection_type: str, instance_id: str = "") -> str:
    """Infer user-facing A2DP / LE Audio / USB / Wired transport codec label."""
    low = (name or "").lower()
    iid_low = (instance_id or "").lower()
    if connection_type == "bluetooth":
        if "bthle" in iid_low or "le audio" in low:
            return "LC3 · BLE"
        if "ldac" in low:
            return "LDAC"
        if "aptx" in low:
            return "aptX"
        if any(tok in low for tok in ("airpods", "buds", "airdopes", "jbl", "sony", "wh-1000", "wf-1000", "beats", "bose")):
            return "AAC"
        return "A2DP"
    if connection_type == "usb":
        return "USB PCM"
    if connection_type == "hdmi":
        return "HDMI LPCM"
    if connection_type == "wired":
        return "PCM"
    return "PCM"


def classify_device_name(name: str, known_bt_names: set[str] | None = None) -> tuple[str, bool]:
    """Infer connection type and whether endpoint is low-quality Bluetooth Hands-Free (HFP/SCO)."""
    lower = name.lower()
    is_hands_free = any(
        token in lower
        for token in ("hands-free", "hands free", "ag audio", "hfp", "headset earphone")
    )

    if known_bt_names:
        for bt_name in known_bt_names:
            bt_low = bt_name.lower().strip()
            if len(bt_low) >= 3 and bt_low in lower:
                return "bluetooth", is_hands_free

    if "hdmi" in lower or "displayport" in lower or "nvidia" in lower or "amd high definition" in lower or "intel(r) display" in lower:
        return "hdmi", False
    if any(token in lower for token in ("vb-audio", "cable", "voicemeeter", "virtual")):
        return "virtual", False
    if "usb" in lower and "bluetooth" not in lower:
        return "usb", False

    if any(
        token in lower
        for token in (
            "bluetooth",
            "bth",
            "stereo",
            "hands-free",
            "airpods",
            "airdopes",
            "wh-1000",
            "wf-1000",
            "buds",
            "jbl",
            "partybox",
            "flip ",
            "charge ",
            "xtreme",
            "pulse ",
            "bose",
            "marshall",
            "anker",
            "soundcore",
            "beats",
            "sony",
            "soundbar",
            "tws",
        )
    ):
        return "bluetooth", is_hands_free

    if "dac" in lower or "focusrite" in lower or "scarlett" in lower:
        return "usb", False
    if any(token in lower for token in ("realtek", "speakers", "headphones", "line out", "high definition audio")):
        return "wired", False

    return "unknown", is_hands_free


def classify_device_category(name: str) -> str:
    """Classify an audio output endpoint as 'earphones' or 'speaker'."""
    lower = name.lower()
    earphone_tokens = (
        "headphone",
        "headset",
        "earphone",
        "earbud",
        "buds",
        "airpods",
        "airdopes",
        "tws",
        "wh-1000",
        "wf-1000",
        "beats",
        "c105tws",
    )
    if any(tok in lower for tok in earphone_tokens):
        return "earphones"
    return "speaker"


def list_windows_bluetooth_audio_devices() -> list[BluetoothDeviceInfo]:
    """Query Windows PnP Bluetooth paired/connected devices with real IsConnected state & MAC."""
    if os.name != "nt":
        return []
    ps_script = r"""
$btDevs = Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue |
  Where-Object { $_.InstanceId -like 'BTHENUM\DEV_*' -or $_.InstanceId -like 'BTHLE\DEV_*' }
$results = foreach ($d in $btDevs) {
  $connProp = Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName '{83DA6326-97A6-4088-9453-A1923F573B29} 15' -ErrorAction SilentlyContinue
  $isConn = $false
  if ($null -ne $connProp -and $null -ne $connProp.Data) {
    $isConn = [bool]$connProp.Data
  }
  [PSCustomObject]@{
    FriendlyName = $d.FriendlyName
    Status = $d.Status
    InstanceId = $d.InstanceId
    Connected = $isConn
  }
}
$results | ConvertTo-Json -Compress
"""
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        raw = completed.stdout.strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        results: list[BluetoothDeviceInfo] = []
        seen: set[str] = set()
        for item in data:
            name = str(item.get("FriendlyName") or "").strip()
            if not name or name in seen:
                continue
            lower = name.lower()
            if any(skip in lower for skip in ("enumerator", "avrcp", "adapter", "radio", "gatt", "transport")):
                continue
            seen.add(name)
            iid = str(item.get("InstanceId") or "")
            connected = bool(item.get("Connected", False))
            results.append(
                BluetoothDeviceInfo(
                    name=name,
                    status="Connected" if connected else "Paired",
                    instance_id=iid,
                    mac_address=extract_mac_from_instance_id(iid),
                    codec_hint=infer_codec_label(name, "bluetooth", iid),
                    present=connected,
                )
            )
        results.sort(key=lambda d: (not d.present, d.name.lower()))
        return results
    except Exception:
        return []


def open_windows_bluetooth_settings() -> bool:
    """Open Windows Bluetooth & Devices settings pane."""
    try:
        os.startfile("ms-settings:bluetooth")  # type: ignore[attr-defined]
        return True
    except Exception:
        return False
