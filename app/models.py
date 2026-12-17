from __future__ import annotations

from enum import Enum
from typing import Literal
from pydantic import BaseModel, Field


EQ_BAND_FREQUENCIES: list[int] = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]


class SpeakerRole(str, Enum):
    SPATIAL = "spatial"          # Full 2D spatial panning based on (x, y)
    STEREO = "stereo"            # Full stereo passthrough
    FRONT_LEFT = "front_left"
    FRONT_RIGHT = "front_right"
    CENTER = "center"
    SURROUND_LEFT = "surround_left"
    SURROUND_RIGHT = "surround_right"
    SUBWOOFER = "subwoofer"


class ChannelOutputMode(str, Enum):
    AUTO = "auto"      # Stereo on earphones/headphones, Mono-balanced on speakers
    MONO = "mono"
    STEREO = "stereo"


class DeviceFilterMode(str, Enum):
    BOTH = "both"
    EARPHONES = "earphones"
    SPEAKERS = "speakers"


class SyncStatus(BaseModel):
    in_sync: bool = True
    state: Literal["locked", "aligning"] = "locked"
    skew_ms: float = 0.0
    drift_ms: float = 0.0
    severity: Literal["ok", "aligning"] = "ok"
    dsp_latency_ms: float = 0.0
    xrun_count: int = 0
    hfp_protected: bool = True
    sample_rate_hz: int = 48000
    buffer_cap_frames: int = 384
    poll_interval_ms: int = 25
    resampling_mode: str = "48.0 kHz Float32 · Cubic ASRC"
    message: str = "Sync Locked · 0.0 ms"
    endpoint_clocks: dict[str, dict[str, float | str | int | bool]] = Field(default_factory=dict)


class SpeakerPosition(BaseModel):
    """Normalized 2D room position around listener at (0, 0).
    x: -1.0 (left) to +1.0 (right)
    y: -1.0 (rear) to +1.0 (front)
    """
    x: float = Field(default=0.0, ge=-1.0, le=1.0)
    y: float = Field(default=0.7, ge=-1.0, le=1.0)


class DeviceConfig(BaseModel):
    """Connected audio endpoint telemetry, per-device EQ/volume & 2D spatial binding."""
    id: str
    device_index: int
    name: str
    connection_type: Literal["bluetooth", "usb", "wired", "hdmi", "virtual", "unknown"] = "unknown"
    device_category: Literal["earphones", "speaker"] = "speaker"
    is_hands_free: bool = False
    is_default: bool = False
    max_channels: int = 2
    default_sample_rate: int = 48000
    native_sample_rate: int = 48000
    enabled: bool = False
    volume: float = Field(default=1.0, ge=0.0, le=1.5)
    muted: bool = False
    solo: bool = False
    delay_ms: float = Field(default=0.0, ge=0.0, le=250.0)
    hw_latency_ms: float = 0.0
    compensating_delay_ms: float = 0.0
    micro_ratio: float = 1.0
    drift_ppm: float = 0.0
    codec_label: str = "AAC"
    mac_address: str = ""
    driver_mode: str = "48.0 kHz Float32"
    role: SpeakerRole = SpeakerRole.SPATIAL
    position: SpeakerPosition = Field(default_factory=SpeakerPosition)
    eq_enabled: bool = True
    eq_bands_db: list[float] = Field(
        default_factory=lambda: [0.0] * len(EQ_BAND_FREQUENCIES),
        min_length=10,
        max_length=10,
    )
    peak_level: float = 0.0
    buffer_health_ms: float = 0.0
    active_stream: bool = False
    exclusive_mode: bool = False
    stream_error: str | None = None


class DevicePatch(BaseModel):
    enabled: bool | None = None
    volume: float | None = Field(default=None, ge=0.0, le=1.5)
    muted: bool | None = None
    solo: bool | None = None
    delay_ms: float | None = Field(default=None, ge=0.0, le=250.0)
    role: SpeakerRole | None = None
    position: SpeakerPosition | None = None
    eq_enabled: bool | None = None
    eq_bands_db: list[float] | None = Field(default=None, min_length=10, max_length=10)


class SystemAudioConfig(BaseModel):
    """System Loopback spatial configuration with master volume & 10-band EQ."""
    volume: float = Field(default=0.85, ge=0.0, le=1.5)
    muted: bool = False
    eq_enabled: bool = True
    eq_bands_db: list[float] = Field(
        default_factory=lambda: [0.0] * len(EQ_BAND_FREQUENCIES),
        min_length=10,
        max_length=10,
    )
    surround_width: float = Field(default=1.15, ge=0.0, le=2.0)
    distance_attenuation: bool = True
    device_filter: DeviceFilterMode = DeviceFilterMode.BOTH
    channel_mode: ChannelOutputMode = ChannelOutputMode.AUTO
    loopback_device_index: int | None = None
    capture_backend: str = "WASAPI Loopback"
    capture_active: bool = False
    capture_sample_rate: int = 48000


class SystemAudioPatch(BaseModel):
    volume: float | None = Field(default=None, ge=0.0, le=1.5)
    muted: bool | None = None
    eq_enabled: bool | None = None
    eq_bands_db: list[float] | None = Field(default=None, min_length=10, max_length=10)
    surround_width: float | None = Field(default=None, ge=0.0, le=2.0)
    distance_attenuation: bool | None = None
    device_filter: DeviceFilterMode | None = None
    channel_mode: ChannelOutputMode | None = None
    loopback_device_index: int | None = None


class LoopbackSourceInfo(BaseModel):
    device_index: int
    name: str
    sample_rate: int
    channels: int
    is_default: bool = False


class BluetoothDeviceInfo(BaseModel):
    name: str
    status: str
    instance_id: str
    mac_address: str = ""
    codec_hint: str = "AAC"
    present: bool = True


class RoomPresetRequest(BaseModel):
    preset: Literal["stereo_pair", "quad_surround", "5_1_theater", "party_circle"]


class SubZeroChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    category: Literal["auto", "question", "latency", "idea"] = "auto"
    sync_to_github: bool = False


class SubZeroIdeaItem(BaseModel):
    id: str
    timestamp: str
    category: Literal["question", "latency", "idea"]
    text: str
    skew_ms: float = 0.0
    dsp_latency_ms: float = 0.0
    xrun_count: int = 0
    linked_devices: list[str] = Field(default_factory=list)
    github_issue_url: str | None = None


class SubZeroChatMessage(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    category: Literal["question", "latency", "idea"]
    content: str
    timestamp: str
    saved_log_id: str | None = None
