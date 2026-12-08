from __future__ import annotations

from enum import Enum
from typing import Literal
from pydantic import BaseModel, Field


EQ_BAND_FREQUENCIES: list[int] = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]


class SpeakerRole(str, Enum):
    SPATIAL = "spatial"          # Full 2D spatial surround panning based on (x, y)
    STEREO = "stereo"            # Standard full stereo mix
    FRONT_LEFT = "front_left"    # Dedicated Front Left
    FRONT_RIGHT = "front_right"  # Dedicated Front Right
    CENTER = "center"            # Center / Vocal focus (Mid)
    SURROUND_LEFT = "surround_left"
    SURROUND_RIGHT = "surround_right"
    SUBWOOFER = "subwoofer"      # Low-pass LFE (< 120 Hz)


class AudioSourceMode(str, Enum):
    PLAYER = "player"
    LOOPBACK = "loopback"
    SPOTIFY = "spotify"
    YOUTUBE = "youtube"


class DeviceFilterMode(str, Enum):
    BOTH = "both"
    EARPHONES = "earphones"
    SPEAKERS = "speakers"


class ChannelOutputMode(str, Enum):
    AUTO = "auto"      # Stereo on earphones/headphones, Mono-balanced on speakers
    MONO = "mono"      # Force Mono across all connected devices
    STEREO = "stereo"  # Full Stereo / Spatial across all devices


class DJTransitionMode(str, Enum):
    SMOOTH_BLEND = "smooth_blend"
    BASS_SWAP = "bass_swap"
    ECHO_OUT = "echo_out"


class JamPermission(str, Enum):
    HOST = "host"
    GUEST = "guest"


class SyncStatus(BaseModel):
    in_sync: bool = True
    state: Literal["locked", "aligning"] = "locked"
    skew_ms: float = 0.0
    drift_ms: float = 0.0
    severity: Literal["ok", "aligning"] = "ok"
    message: str = "LIVE SYNC · 0.0 ms inter-device skew · 48.0 kHz Float32"
    dsp_latency_ms: float = 0.0
    xrun_count: int = 0
    hfp_protected: bool = True
    resampling_mode: str = "48.0 kHz Float32 · Windowed-Sinc ASRC"
    endpoint_clocks: dict[str, dict[str, float | str | int | bool]] = Field(default_factory=dict)


class SpeakerPosition(BaseModel):
    """Normalized 2D room position around listener at (0, 0).
    x: -1.0 (left) to +1.0 (right)
    y: -1.0 (rear) to +1.0 (front)
    """
    x: float = Field(default=0.0, ge=-1.0, le=1.0)
    y: float = Field(default=0.7, ge=-1.0, le=1.0)


class DeviceConfig(BaseModel):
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
    driver_mode: str = "48k Float32 Shared-Event"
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


class MasterConfig(BaseModel):
    volume: float = Field(default=0.85, ge=0.0, le=1.5)
    muted: bool = False
    eq_enabled: bool = True
    eq_bands_db: list[float] = Field(
        default_factory=lambda: [0.0] * len(EQ_BAND_FREQUENCIES),
        min_length=10,
        max_length=10,
    )
    surround_width: float = Field(default=1.25, ge=0.0, le=2.0)
    distance_attenuation: bool = True
    device_filter: DeviceFilterMode = DeviceFilterMode.BOTH
    channel_mode: ChannelOutputMode = ChannelOutputMode.AUTO
    source_mode: AudioSourceMode = AudioSourceMode.PLAYER
    loopback_device_index: int | None = None


class MasterPatch(BaseModel):
    volume: float | None = Field(default=None, ge=0.0, le=1.5)
    muted: bool | None = None
    eq_enabled: bool | None = None
    eq_bands_db: list[float] | None = Field(default=None, min_length=10, max_length=10)
    surround_width: float | None = Field(default=None, ge=0.0, le=2.0)
    distance_attenuation: bool | None = None
    device_filter: DeviceFilterMode | None = None
    channel_mode: ChannelOutputMode | None = None
    source_mode: AudioSourceMode | None = None
    loopback_device_index: int | None = None


class TrackInfo(BaseModel):
    id: str
    filename: str
    title: str
    artist: str = "cue (all) Studio"
    artwork_url: str = ""
    genre: str = "electronic"
    duration_sec: float
    bpm: float = 120.0
    energy: float = 0.5
    drop_in_sec: float = 0.0
    hot_outro_sec: float | None = None
    source: Literal["local", "spotify", "youtube", "jam"] = "local"
    external_uri: str | None = None
    requested_by: str | None = None
    subzero_pick: bool = False
    liked: bool = False


class PlayerState(BaseModel):
    playing: bool = False
    position_sec: float = 0.0
    duration_sec: float = 0.0
    current_track_id: str | None = None
    loop: bool = True
    playlist: list[TrackInfo] = Field(default_factory=list)
    queue: list[TrackInfo] = Field(default_factory=list)


class DJState(BaseModel):
    enabled: bool = True
    subzero_mode: Literal["drop", "idle"] = "drop"
    transition_mode: DJTransitionMode = DJTransitionMode.BASS_SWAP
    crossfade_sec: float = Field(default=8.0, ge=4.0, le=16.0)
    next_track_id: str | None = None
    transitioning: bool = False
    transition_progress: float = 0.0
    tempo_sync_pct: float = 0.0


class StarterPlaylist(BaseModel):
    id: str
    title: str
    subtitle: str
    vibe: str
    target_bpm: float
    target_energy: float
    time_slot: str


class SubZeroSignalRequest(BaseModel):
    track_id: str | None = None
    title: str = ""
    artist: str = ""
    genre: str = "electronic"
    bpm: float = 120.0
    energy: float = 0.6
    listen_ratio: float = Field(default=1.0, ge=0.0, le=2.0)
    listen_sec: float = Field(default=30.0, ge=0.0)
    event: Literal["like", "replay", "complete", "skip"] = "complete"


class SubZeroTasteProfile(BaseModel):
    preferred_bpm: float = 122.0
    preferred_energy: float = 0.68
    genre_weights: dict[str, float] = Field(default_factory=dict)
    favorite_artists: dict[str, float] = Field(default_factory=dict)
    suppressed_genres: list[str] = Field(default_factory=list)
    total_signals: int = 0


class QueueAddRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    artist: str = Field(default="cue (all)", max_length=100)
    artwork_url: str = ""
    genre: str = "party"
    stream_url: str | None = None
    track_id: str | None = None
    source: Literal["local", "spotify", "youtube", "jam"] = "spotify"
    duration_sec: float = 180.0
    bpm: float = 120.0
    energy: float = 0.65
    play_next: bool = False
    play_now: bool = False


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
    present: bool = True


class RoomPresetRequest(BaseModel):
    preset: Literal["stereo_pair", "quad_surround", "5_1_theater", "party_circle"]


class JamGuestInfo(BaseModel):
    guest_id: str
    name: str
    joined_at: float


class JamQueueRequest(BaseModel):
    track_title: str = Field(min_length=1, max_length=140)
    artist: str = Field(default="Guest Request", max_length=80)
    artwork_url: str = ""
    requested_by: str = Field(default="Guest", min_length=1, max_length=40)
    guest_id: str | None = None
    track_id: str | None = None
    source: Literal["local", "spotify", "youtube", "jam"] = "jam"
    external_uri: str | None = None
    duration_sec: float = 180.0


class JamSession(BaseModel):
    active: bool = False
    room_code: str = ""
    host_ip: str = "127.0.0.1"
    port: int = 8000
    join_url: str = ""
    guest_count: int = 0
    guests: list[JamGuestInfo] = Field(default_factory=list)
    queue: list[TrackInfo] = Field(default_factory=list)


class JamGuestView(BaseModel):
    active: bool = False
    room_code: str = ""
    kicked: bool = False
    now_playing: TrackInfo | None = None
    queue: list[TrackInfo] = Field(default_factory=list)
    available_tracks: list[TrackInfo] = Field(default_factory=list)


class MusicPlayRequest(BaseModel):
    title: str
    artist: str = "Unknown"
    artwork_url: str = ""
    genre: str = "party"
    stream_url: str
    source: Literal["spotify", "youtube", "local"] = "spotify"
    duration_sec: float = 180.0
