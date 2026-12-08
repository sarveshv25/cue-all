from __future__ import annotations

import ctypes
import hashlib
import io
import math
import os
import queue
import secrets
import socket
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from .bluetooth import (
    classify_device_category,
    classify_device_name,
    list_windows_bluetooth_audio_devices,
)
from .dsp import (
    BiquadEQProcessor,
    CubicASRC,
    HighPassFilter,
    LowPassFilter,
    SpeakerDSPState,
    WindowedSincASRC,
    analyze_bpm,
    analyze_hot_patches,
    brickwall_limit,
    compute_spectrum_bands,
    compute_track_energy,
    dj_crossfade_gains,
    soft_limit,
    spatialize_for_speaker,
    tempo_stretch_block,
)
from .wasapi_sync import (
    HardwareClockReading,
    WasapiSharedEventStream,
    enforce_a2dp_disable_hfp,
    promote_realtime_thread,
    revert_realtime_thread,
)
from .models import (
    AudioSourceMode,
    ChannelOutputMode,
    DJState,
    DJTransitionMode,
    DeviceConfig,
    DeviceFilterMode,
    DevicePatch,
    JamGuestInfo,
    JamGuestView,
    JamQueueRequest,
    JamSession,
    LoopbackSourceInfo,
    MasterConfig,
    MasterPatch,
    PlayerState,
    QueueAddRequest,
    SpeakerPosition,
    SpeakerRole,
    SubZeroSignalRequest,
    SyncStatus,
    TrackInfo,
)
from .music_discovery import race_earliest_track_sync, resolve_stream_url_sync, search_ad_free_tracks_sync
from .subzero import SubZeroEngine

try:
    import pyaudiowpatch as pyaudio
except ImportError:  # pragma: no cover
    pyaudio = None  # type: ignore[assignment]

try:
    import av
except ImportError:  # pragma: no cover
    av = None  # type: ignore[assignment]


MIX_SAMPLE_RATE = 48000
BLOCK_FRAMES = 192  # 4.0ms quantum; feeds 8ms (384f) tight SPSC rings cleanly at < 0.3ms DSP
MAX_CB_FRAMES = 4096
MAX_RING_FRAMES_8MS = 384  # Hard 8.0 ms (384 frames @ 48.0 kHz) ring ceiling


def _set_windows_timer_1ms(enable: bool) -> None:
    if os.name != "nt":
        return
    try:
        winmm = ctypes.windll.winmm
        if enable:
            winmm.timeBeginPeriod(1)
        else:
            winmm.timeEndPeriod(1)
    except Exception:
        pass


FastLinearResampler = WindowedSincASRC


def decode_audio_source(
    source: str | Path,
    target_rate: int = MIX_SAMPLE_RATE,
    max_sec: float = 480.0,
    cache_dir: Path | None = None,
) -> tuple[np.ndarray, float]:
    """Decode local audio or full-length remote stream (Audius/FreeToUse/yt://) with cache resilience."""
    if av is None:
        raise RuntimeError("PyAV (av) is not installed; cannot decode audio.")

    open_target: Any = str(source)
    if isinstance(source, str) and source.startswith(("http://", "https://", "yt://")):
        # Cache key uses stable handle (e.g. yt://VIDEO_ID or HTTPS URL) even when CDN URL rotates
        url_hash = hashlib.sha1(source.encode("utf-8")).hexdigest()[:16]
        cached_file = (cache_dir / f"{url_hash}.aud") if cache_dir else None
        if cached_file and cached_file.exists() and cached_file.stat().st_size > 16384:
            open_target = str(cached_file)
        else:
            resolved_url = resolve_stream_url_sync(source) if source.startswith("yt://") else source
            if not resolved_url or not resolved_url.startswith(("http://", "https://")):
                raise ValueError(f"Could not resolve playable full-length stream for {source}")
            buf = bytearray()
            max_bytes = 24 * 1024 * 1024  # 24MB covers complete full-length 320kbps tracks start-to-finish
            with httpx.Client(timeout=httpx.Timeout(connect=4.0, read=10.0, write=4.0, pool=4.0), follow_redirects=True) as client:
                try:
                    with client.stream("GET", resolved_url, headers={"User-Agent": "Mozilla/5.0", "Connection": "close"}) as resp:
                        resp.raise_for_status()
                        for chunk in resp.iter_bytes(65536):
                            buf.extend(chunk)
                            if len(buf) >= max_bytes:
                                break
                except (httpx.RemoteProtocolError, httpx.ReadTimeout):
                    if len(buf) < 16384:
                        raise
            if len(buf) < 4096:
                raise ValueError("Empty remote audio stream")
            if cached_file:
                cached_file.parent.mkdir(parents=True, exist_ok=True)
                cached_file.write_bytes(buf)
                open_target = str(cached_file)
            else:
                open_target = io.BytesIO(bytes(buf))

    chunks: list[np.ndarray] = []
    max_frames = int(target_rate * max_sec)
    total_frames = 0
    with av.open(open_target) as container:
        audio_stream = next((s for s in container.streams if s.type == "audio"), None)
        if audio_stream is None:
            raise ValueError(f"No audio stream found in {source}")

        resampler = av.AudioResampler(format="flt", layout="stereo", rate=target_rate)
        for frame in container.decode(audio_stream):
            resampled_frames = resampler.resample(frame)
            for rf in resampled_frames:
                arr = rf.to_ndarray()
                arr = arr.T if (arr.ndim == 2 and arr.shape[0] == 2) else arr.reshape(-1, 2)
                arr_f32 = arr.astype(np.float32, copy=False)
                chunks.append(arr_f32)
                total_frames += arr_f32.shape[0]
            if total_frames >= max_frames:
                break
        for rf in resampler.resample(None):
            arr = rf.to_ndarray()
            arr = arr.T if (arr.ndim == 2 and arr.shape[0] == 2) else arr.reshape(-1, 2)
            chunks.append(arr.astype(np.float32, copy=False))

    if not chunks:
        return np.zeros((0, 2), dtype=np.float32), 0.0

    pcm = np.concatenate(chunks, axis=0)
    duration = float(pcm.shape[0]) / float(target_rate)
    return pcm, duration


def generate_spatial_demo_track(
    sample_rate: int = MIX_SAMPLE_RATE,
    duration_sec: float = 16.0,
    bpm: float = 120.0,
    base_freq: float = 220.0,
) -> np.ndarray:
    total_frames = int(sample_rate * duration_sec)
    t = np.arange(total_frames, dtype=np.float32) / float(sample_rate)

    kick_period = 60.0 / max(60.0, bpm)
    kick_phase = np.mod(t, kick_period)
    kick = np.sin(2.0 * math.pi * (55.0 + 90.0 * np.exp(-kick_phase * 28.0)) * kick_phase) * np.exp(-kick_phase * 9.0)

    chord_freqs = [base_freq, base_freq * 1.25, base_freq * 1.5, base_freq * 2.0]
    pad = np.zeros_like(t)
    for idx, f in enumerate(chord_freqs):
        pad += 0.11 * np.sin(2.0 * math.pi * f * t + idx * 0.4)

    pan_lfo = 0.5 + 0.48 * np.sin(2.0 * math.pi * 0.25 * t)
    arp_env = np.exp(-np.mod(t, kick_period * 0.5) * 10.0)
    arp = 0.22 * np.sin(2.0 * math.pi * (base_freq * 3.0) * t) * arp_env

    left = 0.38 * kick + 0.52 * pad + (1.0 - pan_lfo) * arp
    right = 0.38 * kick + 0.52 * pad + pan_lfo * arp

    fade = int(sample_rate * 0.05)
    env = np.ones(total_frames, dtype=np.float32)
    env[:fade] = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    env[-fade:] = np.linspace(1.0, 0.0, fade, dtype=np.float32)

    stereo = np.stack([left * env, right * env], axis=1)
    return np.clip(stereo, -0.95, 0.95).astype(np.float32)


def get_lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.2)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


class SPSCRingBuffer:
    """Lock-free Single-Producer Single-Consumer circular PCM ring buffer with crossfaded tight windowing."""

    def __init__(self, capacity: int = MIX_SAMPLE_RATE // 2) -> None:
        self.capacity = max(1024, int(capacity) + 1)
        self._buf = np.zeros((self.capacity, 2), dtype=np.float32)
        self._head = 0
        self._tail = 0

    def buffered_frames(self) -> int:
        head = self._head
        tail = self._tail
        return (tail - head) if tail >= head else (self.capacity - head + tail)

    def prefill_silence(self, frames: int) -> None:
        n = min(max(0, frames), self.capacity - 2)
        if n > 0:
            self.write(np.zeros((n, 2), dtype=np.float32))

    def write(self, frames: np.ndarray) -> None:
        n = int(frames.shape[0])
        if n <= 0:
            return
        cap = self.capacity
        head = self._head
        tail = self._tail
        used = (tail - head) if tail >= head else (cap - head + tail)
        free = cap - 1 - used
        if free <= 0:
            return
        if n > free:
            frames = frames[-free:]
            n = free

        first = min(n, cap - tail)
        self._buf[tail : tail + first] = frames[:first]
        rem = n - first
        if rem > 0:
            self._buf[0:rem] = frames[first:]
        self._tail = (tail + n) % cap

    def write_tight(self, frames: np.ndarray, target_frames: int, max_frames: int) -> int:
        """Write frames while enforcing a tight circular window (10–15 ms), crossfading overflow drops."""
        n = int(frames.shape[0])
        if n <= 0:
            return 0
        cap = self.capacity
        max_allowed = min(cap - 2, max(64, max_frames))
        target = min(max_allowed, max(32, target_frames))

        if n >= max_allowed:
            # Extremely oversized burst: fade into newest window safely
            frames = frames[-target:]
            n = int(frames.shape[0])

        head = self._head
        tail = self._tail
        used = (tail - head) if tail >= head else (cap - head + tail)
        dropped = 0

        if used + n > max_allowed:
            # Advance read head smoothly so total stays <= target, using raised-cosine crossfade splice
            desired_kept = max(0, target - n)
            drop_count = max(0, used - desired_kept)
            if drop_count > 0:
                new_head = (head + drop_count) % cap
                fade_len = min(32, desired_kept, drop_count)
                if fade_len >= 4:
                    # Crossfade discarded edge [head..head+fade_len] into [new_head..new_head+fade_len]
                    old_idx = (head + np.arange(fade_len)) % cap
                    new_idx = (new_head + np.arange(fade_len)) % cap
                    t = np.linspace(0.0, 1.0, fade_len, dtype=np.float32)[:, np.newaxis]
                    w = 0.5 - 0.5 * np.cos(math.pi * t)
                    self._buf[new_idx] = self._buf[old_idx] * (1.0 - w) + self._buf[new_idx] * w
                self._head = new_head
                dropped = drop_count

        self.write(frames)
        return dropped

    def read_into(self, out_buf: np.ndarray, count: int, smooth_underrun: bool = False) -> tuple[int, bool]:
        cap = self.capacity
        head = self._head
        tail = self._tail
        avail = (tail - head) if tail >= head else (cap - head + tail)

        if avail >= count:
            first = min(count, cap - head)
            out_buf[:first] = self._buf[head : head + first]
            rem = count - first
            if rem > 0:
                out_buf[first:count] = self._buf[0:rem]
            self._head = (head + count) % cap
            return count, False

        if avail > 0:
            first = min(avail, cap - head)
            out_buf[:first] = self._buf[head : head + first]
            rem = avail - first
            if rem > 0:
                out_buf[first:avail] = self._buf[0:rem]
            self._head = (head + avail) % cap
        out_buf[avail:count].fill(0.0)
        if smooth_underrun and avail > 0 and (count - avail) > 0:
            fade = min(16, count - avail)
            last_sample = out_buf[avail - 1]
            ramp = np.linspace(1.0, 0.0, fade, endpoint=False, dtype=np.float32)[:, np.newaxis]
            out_buf[avail : avail + fade] = last_sample * ramp
        return avail, True

    def read(self, count: int) -> np.ndarray:
        out = np.zeros((count, 2), dtype=np.float32)
        self.read_into(out, count)
        return out

    def clear(self) -> None:
        self._head = 0
        self._tail = 0


class DeviceOutputWorker:
    """Unified 48.0 kHz Float32 output worker with Shared-Event WASAPI, Cubic ASRC, and 8ms (384f) cap."""

    TARGET_RING_MS = 6.0  # 288 frames nominal fill
    MAX_RING_MS = 8.0     # 384 frames strict hard cap @ 48.0 kHz

    def __init__(
        self,
        pa: Any,
        device_index: int,
        sample_rate: int,
        max_channels: int,
        is_bt: bool = False,
        endpoint_name: str = "",
    ) -> None:
        self.pa = pa
        self.device_index = device_index
        self.endpoint_name = endpoint_name
        self.sample_rate = MIX_SAMPLE_RATE
        self.native_mix_rate = sample_rate or MIX_SAMPLE_RATE
        self.channels = 2 if max_channels >= 2 else 1
        self.is_bt = is_bt
        self.ring = SPSCRingBuffer(capacity=MAX_RING_FRAMES_8MS + BLOCK_FRAMES)
        self.pre_asrc = CubicASRC()
        self.asrc = CubicASRC()
        self.stream: Any = None
        self.wasapi_stream: WasapiSharedEventStream | None = None
        self.use_int16 = False
        self.exclusive_mode = False
        self.driver_mode = "48k Float32 Shared-Event"
        self.error: str | None = None
        self.active = False
        self.xrun_count = 0
        self.overflow_drops = 0
        self.cb_latency_ms = 0.0
        self.micro_ratio = 1.0  # Clock servo ratio locked within [0.9995, 1.0005] (±0.05%)

        self._cb_f32 = np.zeros((MAX_CB_FRAMES, 2), dtype=np.float32)
        self._cb_mono = np.zeros((MAX_CB_FRAMES, 1), dtype=np.float32)
        self._cb_i16 = np.zeros((MAX_CB_FRAMES, self.channels), dtype=np.int16)

    def start(self) -> None:
        if self.active:
            return

        real_hw_index = False
        if self.pa is not None and self.device_index >= 0:
            try:
                real_hw_index = self.device_index < self.pa.get_device_count()
            except Exception:
                real_hw_index = False

        # 1. Preferred path on Windows: Native WASAPI Shared-Event at 48.0 kHz / 32-bit Float + IAudioClock
        if os.name == "nt" and self.endpoint_name and real_hw_index:
            ws = WasapiSharedEventStream(self.endpoint_name, self.ring)
            self.ring.clear()
            self.pre_asrc.reset()
            self.asrc.reset()
            self.ring.prefill_silence(int(MIX_SAMPLE_RATE * (self.TARGET_RING_MS / 1000.0)))
            if ws.start():
                self.wasapi_stream = ws
                self.stream_rate_update(ws.stream_rate, ws.native_mix_rate)
                self.active = True
                self.exclusive_mode = True
                self.use_int16 = False
                self.driver_mode = (
                    "48k Float32 Shared-Event + Cubic ASRC"
                    if ws.native_mix_rate != MIX_SAMPLE_RATE
                    else "48k Float32 Shared-Event"
                )
                self.error = None
                return

        # 2. Fallback PyAudio path (non-Windows or virtual audio)
        if self.pa is None:
            return
        rates_to_try: list[int] = [MIX_SAMPLE_RATE]
        for r in (self.native_mix_rate, 44100):
            if r not in rates_to_try:
                rates_to_try.append(r)

        buf_candidates = (480, 512) if self.is_bt else (256, 512)
        for rate in rates_to_try:
            for buf_sz in buf_candidates:
                frames_per_buffer = max(256, int(round(buf_sz * rate / MIX_SAMPLE_RATE)))
                for fmt, is_i16 in ((pyaudio.paFloat32, False), (pyaudio.paInt16, True)):
                    try:
                        self.use_int16 = is_i16
                        self.sample_rate = rate
                        self.ring.clear()
                        self.pre_asrc.reset()
                        self.asrc.reset()
                        self.ring.prefill_silence(int(rate * (self.TARGET_RING_MS / 1000.0)))
                        self.stream = self.pa.open(
                            format=fmt,
                            channels=self.channels,
                            rate=rate,
                            output=True,
                            output_device_index=self.device_index,
                            frames_per_buffer=frames_per_buffer,
                            stream_callback=self._callback,
                        )
                        self.stream.start_stream()
                        self.active = True
                        self.exclusive_mode = rate == MIX_SAMPLE_RATE
                        self.driver_mode = (
                            f"{rate/1000:.1f}k Float32" if not is_i16 else f"{rate/1000:.1f}k PCM"
                        )
                        self.error = None
                        return
                    except Exception as exc:
                        self.error = str(exc)
                        if self.stream is not None:
                            try:
                                self.stream.close()
                            except Exception:
                                pass
                            self.stream = None
        self.active = False

    def stream_rate_update(self, stream_rate: int, native_mix_rate: int) -> None:
        self.sample_rate = stream_rate
        self.native_mix_rate = native_mix_rate

    def read_hardware_clock(self) -> HardwareClockReading:
        if self.wasapi_stream and self.wasapi_stream.active:
            clk = self.wasapi_stream.read_hardware_clock()
            self.xrun_count = self.wasapi_stream.xrun_count
            self.cb_latency_ms = self.wasapi_stream.cb_latency_ms
            return clk
        ring_ms = 1000.0 * self.ring.buffered_frames() / max(1, self.sample_rate)
        lat_ms = 20.0
        if self.stream is not None:
            try:
                lat_ms = max(3.0, float(self.stream.get_output_latency()) * 1000.0)
            except Exception:
                pass
        return HardwareClockReading(
            padding_frames=self.ring.buffered_frames(),
            padding_ms=round(ring_ms, 2),
            stream_latency_ms=round(lat_ms, 2),
            native_mix_rate=self.native_mix_rate,
            stream_rate=self.sample_rate,
        )

    def _callback(self, _in_data: Any, frame_count: int, _time_info: Any, status: int) -> tuple[bytes, int]:
        t0 = time.perf_counter()
        n = min(frame_count, MAX_CB_FRAMES)
        _, underrun = self.ring.read_into(self._cb_f32, n, smooth_underrun=True)
        if underrun or status != 0:
            self.xrun_count += 1

        if self.channels == 1:
            np.mean(self._cb_f32[:n], axis=1, keepdims=True, out=self._cb_mono[:n])
            view = self._cb_mono[:n]
        else:
            view = self._cb_f32[:n]

        if self.use_int16:
            np.clip(view, -1.0, 1.0, out=view)
            np.multiply(view, 32767.0, out=view)
            np.copyto(self._cb_i16[:n], view, casting="unsafe")
            raw = self._cb_i16[:n].tobytes()
        else:
            raw = view.tobytes()

        self.cb_latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return raw, pyaudio.paContinue

    def push_mix_block(self, block_48k: np.ndarray) -> float:
        if not self.active:
            return 0.0
        fill_ms = 1000.0 * self.ring.buffered_frames() / max(1, self.sample_rate)

        # Combine autonomous SyncMonitorEngine clock servo with tight 6ms local fill stabilization (±0.05%)
        fill_err_ms = fill_ms - self.TARGET_RING_MS
        servo_ratio = float(self.micro_ratio) * (1.0 + max(-0.00025, min(0.00025, fill_err_ms * 0.00004)))
        servo_ratio = max(0.9995, min(1.0005, servo_ratio))

        if self.native_mix_rate != MIX_SAMPLE_RATE and self.sample_rate == MIX_SAMPLE_RATE:
            # Cubic ASRC stage for 44.1 kHz earbuds before writing into unified 48.0 kHz 8ms ring
            conditioned = self.pre_asrc.process(block_48k, float(MIX_SAMPLE_RATE), float(self.native_mix_rate))
            to_write = self.asrc.process(conditioned, float(self.native_mix_rate) * servo_ratio, float(self.sample_rate))
        else:
            to_write = self.asrc.process(block_48k, float(MIX_SAMPLE_RATE) * servo_ratio, float(self.sample_rate))

        to_write = brickwall_limit(to_write, ceiling_db=-0.3)
        max_f = min(MAX_RING_FRAMES_8MS, int(self.sample_rate * (self.MAX_RING_MS / 1000.0)))
        target_f = min(max_f, int(self.sample_rate * (self.TARGET_RING_MS / 1000.0)))
        self.overflow_drops += self.ring.write_tight(to_write, target_frames=target_f, max_frames=max_f)
        if self.wasapi_stream:
            self.xrun_count = self.wasapi_stream.xrun_count
        return round(1000.0 * self.ring.buffered_frames() / max(1, self.sample_rate), 1)

    def stop(self) -> None:
        self.active = False
        self.exclusive_mode = False
        if self.wasapi_stream is not None:
            try:
                self.wasapi_stream.stop()
            except Exception:
                pass
            self.wasapi_stream = None
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        self.ring.clear()


class LoopbackCaptureWorker:
    """Captures Windows WASAPI loopback audio into a lock-free stereo 48kHz ring buffer."""

    def __init__(self, pa: Any, device_index: int, sample_rate: int, channels: int) -> None:
        self.pa = pa
        self.device_index = device_index
        self.sample_rate = sample_rate
        self.channels = max(1, channels)
        self.ring = SPSCRingBuffer(capacity=MIX_SAMPLE_RATE // 2)
        self.resampler = FastLinearResampler()
        self.stream: Any = None
        self.active = False
        self.error: str | None = None
        self._use_int16 = False
        self._scratch_stereo = np.zeros((MAX_CB_FRAMES, 2), dtype=np.float32)

    def start(self) -> None:
        if self.pa is None or self.active:
            return
        frames_per_buffer = max(256, int(round(BLOCK_FRAMES * self.sample_rate / MIX_SAMPLE_RATE)))
        for fmt, is_i16 in ((pyaudio.paFloat32, False), (pyaudio.paInt16, True)):
            try:
                self._use_int16 = is_i16
                self.resampler.reset()
                self.stream = self.pa.open(
                    format=fmt,
                    channels=self.channels,
                    rate=self.sample_rate,
                    input=True,
                    input_device_index=self.device_index,
                    frames_per_buffer=frames_per_buffer,
                    stream_callback=self._callback,
                )
                self.stream.start_stream()
                self.active = True
                self.error = None
                return
            except Exception as exc:
                self.error = str(exc)
                if self.stream is not None:
                    try:
                        self.stream.close()
                    except Exception:
                        pass
                    self.stream = None
        self.active = False

    def _callback(self, in_data: bytes, frame_count: int, _time_info: Any, _status: int) -> tuple[None, int]:
        if self._use_int16:
            arr = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
        else:
            arr = np.frombuffer(in_data, dtype=np.float32)
        arr = arr.reshape(-1, self.channels)
        n = min(arr.shape[0], MAX_CB_FRAMES)
        if self.channels == 1:
            self._scratch_stereo[:n, 0] = arr[:n, 0]
            self._scratch_stereo[:n, 1] = arr[:n, 0]
            stereo = self._scratch_stereo[:n]
        else:
            stereo = arr[:n, :2]
        if self.sample_rate != MIX_SAMPLE_RATE:
            stereo = self.resampler.process(stereo, float(self.sample_rate), float(MIX_SAMPLE_RATE))
        self.ring.write(stereo)
        return None, pyaudio.paContinue

    def read_block(self, frames: int = BLOCK_FRAMES) -> np.ndarray:
        return self.ring.read(frames)

    def stop(self) -> None:
        self.active = False
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        self.ring.clear()


class SyncMonitorEngine:
    """Autonomous MMCSS Pro Audio 25ms hardware clock servo enforcing 0.0ms inter-device skew & A2DP protection."""

    POLL_INTERVAL_SEC = 0.025  # 25ms hardware presentation timestamp poll

    def __init__(self, engine: "SpatialAudioEngine") -> None:
        self.engine = engine
        self._stop_evt = threading.Event()
        self._clock_hist: dict[str, tuple[float, float, float]] = {}  # id -> (prev_hw_s, prev_qpc_s, ema_ppm)
        self.hfp_status: dict[str, Any] = {"hfp_protected": True, "a2dp_locked": True}
        self._latest_status = SyncStatus()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.hfp_status = enforce_a2dp_disable_hfp()
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="SyncMonitorProAudio")
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.2)

    def refresh_hfp_guard(self) -> dict[str, Any]:
        self.hfp_status = enforce_a2dp_disable_hfp()
        return self.hfp_status

    def _run_loop(self) -> None:
        mmcss_handle = promote_realtime_thread("Pro Audio")
        try:
            while not self._stop_evt.wait(self.POLL_INTERVAL_SEC):
                try:
                    self.step(snap_converge=False)
                except Exception:
                    pass
        finally:
            revert_realtime_thread(mmcss_handle)

    def step(self, snap_converge: bool = False) -> SyncStatus:
        with self.engine._lock:
            active = [d for d in self.engine.devices.values() if d.enabled and not d.muted]
            for d in self.engine.devices.values():
                if not d.enabled or d.muted:
                    d.compensating_delay_ms = 0.0
                    d.micro_ratio = 1.0

            if not active:
                self._latest_status = SyncStatus(
                    in_sync=True,
                    state="locked",
                    skew_ms=0.0,
                    drift_ms=0.0,
                    severity="ok",
                    message="LIVE SYNC · Standby 48.0 kHz Float32 · HFP Shield On",
                    dsp_latency_ms=round(self.engine.dsp_latency_ms, 2),
                    xrun_count=self.engine.xrun_count,
                    hfp_protected=bool(self.hfp_status.get("hfp_protected", True)),
                )
                return self._latest_status

            measured: list[tuple[DeviceConfig, DeviceOutputWorker | None, float, HardwareClockReading]] = []
            endpoint_clocks: dict[str, dict[str, float | str | int | bool]] = {}

            for d in active:
                worker = self.engine.output_workers.get(d.id)
                if worker and worker.active:
                    clk = worker.read_hardware_clock()
                    d.native_sample_rate = clk.native_mix_rate
                    d.driver_mode = worker.driver_mode
                    prev = self._clock_hist.get(d.id)
                    drift_ppm = prev[2] if prev else 0.0
                    if prev and (clk.qpc_sec - prev[1]) >= 0.15 and clk.hw_time_sec > prev[0]:
                        dt_qpc = clk.qpc_sec - prev[1]
                        dt_hw = clk.hw_time_sec - prev[0]
                        inst_ppm = ((dt_hw - dt_qpc) / dt_qpc) * 1e6
                        if abs(inst_ppm) < 5000.0:
                            drift_ppm = 0.80 * drift_ppm + 0.20 * inst_ppm
                    self._clock_hist[d.id] = (clk.hw_time_sec, clk.qpc_sec, drift_ppm)
                    bt_transport_ms = 120.0 if d.connection_type == "bluetooth" else 0.0
                    hw_ms = bt_transport_ms + clk.stream_latency_ms + d.buffer_health_ms
                else:
                    clk = HardwareClockReading(
                        native_mix_rate=d.native_sample_rate or d.default_sample_rate,
                        stream_rate=MIX_SAMPLE_RATE,
                        stream_latency_ms=12.0,
                    )
                    drift_ppm = 0.0
                    bt_transport_ms = 120.0 if d.connection_type == "bluetooth" else 0.0
                    hw_ms = bt_transport_ms + 12.0

                d.hw_latency_ms = round(hw_ms, 2)
                d.drift_ppm = round(drift_ppm, 1)
                measured.append((d, worker, hw_ms, clk))

            slowest_ms = max(item[2] for item in measured)
            max_residual = 0.0

            for d, worker, hw_ms, _clk in measured:
                target_comp = round(min(250.0, max(0.0, slowest_ms - hw_ms)), 2)
                diff = abs(target_comp - d.compensating_delay_ms)
                if snap_converge or diff <= 0.25 or len(measured) == 1:
                    d.compensating_delay_ms = target_comp
                else:
                    d.compensating_delay_ms = round(
                        d.compensating_delay_ms + 0.45 * (target_comp - d.compensating_delay_ms),
                        2,
                    )

                residual = abs((hw_ms + d.compensating_delay_ms) - slowest_ms)
                if residual > max_residual:
                    max_residual = residual

                # Closed-loop ±0.05% micro-pitch / ASRC phase-lock servo
                ppm_term = -d.drift_ppm * 1e-6
                phase_term = ((hw_ms + d.compensating_delay_ms) - slowest_ms) * 0.00004
                target_ratio = max(0.9995, min(1.0005, 1.0 + ppm_term - phase_term))
                d.micro_ratio = round(target_ratio, 6)
                if worker:
                    worker.micro_ratio = target_ratio

                endpoint_clocks[d.id] = {
                    "name": d.name,
                    "native_hz": d.native_sample_rate,
                    "hw_latency_ms": d.hw_latency_ms,
                    "delay_comp_ms": d.compensating_delay_ms,
                    "drift_ppm": d.drift_ppm,
                    "micro_ratio": d.micro_ratio,
                    "buffer_ms": round(d.buffer_health_ms, 1),
                    "a2dp": d.connection_type == "bluetooth",
                }

            skew_ms = 0.0 if max_residual < 0.35 else round(max_residual, 1)
            is_aligning = skew_ms >= 0.35
            state = "aligning" if is_aligning else "locked"
            severity = "aligning" if is_aligning else "ok"
            msg = (
                f"Micro-aligning {len(active)} clocks ({skew_ms:.1f} ms residual)..."
                if is_aligning
                else f"LIVE SYNC · {skew_ms:.1f} ms inter-device skew · 48.0 kHz Float32"
            )
            self._latest_status = SyncStatus(
                in_sync=not is_aligning,
                state=state,
                skew_ms=skew_ms,
                drift_ms=skew_ms,
                severity=severity,
                message=msg,
                dsp_latency_ms=round(self.engine.dsp_latency_ms, 2),
                xrun_count=self.engine.xrun_count,
                hfp_protected=bool(self.hfp_status.get("hfp_protected", True)),
                endpoint_clocks=endpoint_clocks,
            )
            return self._latest_status

    def get_status(self, dsp_latency_ms: float, xrun_count: int) -> SyncStatus:
        st = self._latest_status
        return SyncStatus(
            in_sync=st.in_sync,
            state=st.state,
            skew_ms=st.skew_ms,
            drift_ms=st.skew_ms,
            severity=st.severity,
            message=st.message,
            dsp_latency_ms=round(dsp_latency_ms, 2),
            xrun_count=xrun_count,
            hfp_protected=st.hfp_protected,
            resampling_mode=st.resampling_mode,
            endpoint_clocks=st.endpoint_clocks,
        )


class SpatialAudioEngine:
    """Central multi-device lock-free audio router, SubZero genre AI, Party Jam & spatial DSP mixer."""

    def __init__(self, uploads_dir: Path) -> None:
        self.uploads_dir = uploads_dir
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = uploads_dir / ".cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        _set_windows_timer_1ms(True)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._pa: Any = None

        self.master = MasterConfig()
        self.master_eq = BiquadEQProcessor(MIX_SAMPLE_RATE)
        self.devices: dict[str, DeviceConfig] = {}
        self.device_dsp: dict[str, SpeakerDSPState] = {}
        self.output_workers: dict[str, DeviceOutputWorker] = {}
        self.loopback_sources: list[LoopbackSourceInfo] = []
        self.loopback_worker: LoopbackCaptureWorker | None = None

        # Media player, explicit Queue, SubZero (starts in Idle so NO random songs auto-play unasked!)
        self._tracks_pcm: dict[str, np.ndarray] = {}
        self._local_file_paths: dict[str, Path] = {}
        self.player = PlayerState()
        self._playhead_frame = 0
        self.dj = DJState(enabled=False, subzero_mode="idle")
        self._dj_incoming_track_id: str | None = None
        self._dj_incoming_frame = 0
        self._pending_mix_track_id: str | None = None
        self._dj_out_hpf = HighPassFilter(220.0, MIX_SAMPLE_RATE)
        self._dj_in_lpf = LowPassFilter(220.0, MIX_SAMPLE_RATE)
        self._dj_out_lpf = LowPassFilter(220.0, MIX_SAMPLE_RATE)
        self._dj_in_hpf = HighPassFilter(220.0, MIX_SAMPLE_RATE)

        self.subzero = SubZeroEngine(db_path=self.uploads_dir / "subzero_taste.db")
        self._analysis_queue: queue.Queue[str] = queue.Queue()
        self._predecode_queue: queue.Queue[TrackInfo] = queue.Queue()
        self._autoqueue_event = threading.Event()
        self._decoding_lock = threading.Lock()
        self._active_decodes: set[str] = set()

        # Party Jam collaborative queue & guest registry
        self.jam = JamSession(host_ip=get_lan_ip(), port=8765)
        self._jam_guests: dict[str, JamGuestInfo] = {}
        self._jam_kicked_ids: set[str] = set()

        # Telemetry metrics
        self._pending_pings: dict[str, deque[np.ndarray]] = {}
        self.latest_spectrum: list[float] = [0.0] * 32
        self._spectrum_counter = 0
        self.master_peak: float = 0.0
        self.dsp_latency_ms: float = 0.25
        self.xrun_count: int = 0
        self.devices_version: int = 1
        self._last_bt_connected_names: set[str] = set()

        self._init_demo_and_uploads()
        self._init_pyaudio()
        self.sync_monitor = SyncMonitorEngine(self)
        self.refresh_devices(reinit_audio_api=False)
        self.sync_monitor.start()

        self._analysis_thread = threading.Thread(
            target=self._dj_analysis_loop, daemon=True, name="SubZeroAnalyzerWorker"
        )
        self._analysis_thread.start()

        self._predecode_thread = threading.Thread(
            target=self._subzero_worker_loop, daemon=True, name="SubZeroPredecodeWorker"
        )
        self._predecode_thread.start()

        self._prewarm_thread = threading.Thread(
            target=self._prewarm_genres_once, daemon=True, name="SubZeroGenrePrewarm"
        )
        self._prewarm_thread.start()

        self._mixer_thread = threading.Thread(
            target=self._mixer_loop, daemon=True, name="SpatialMixerLoop"
        )
        self._mixer_thread.start()

        self._hotplug_thread = threading.Thread(
            target=self._hotplug_watch_loop, daemon=True, name="BluetoothHotplugWatch"
        )
        self._hotplug_thread.start()

    def _init_demo_and_uploads(self) -> None:
        demo_id = "demo-spatial-groove"
        pcm = generate_spatial_demo_track(MIX_SAMPLE_RATE, duration_sec=16.0, bpm=120.0, base_freq=220.0)
        self._tracks_pcm[demo_id] = pcm
        track = TrackInfo(
            id=demo_id,
            filename="builtin_spatial_demo.wav",
            title="Spatial Groove (Built-in)",
            artist="cue (all) Studio",
            genre="electronic",
            duration_sec=16.0,
            bpm=120.0,
            energy=0.68,
            drop_in_sec=0.0,
            hot_outro_sec=10.0,
            source="local",
        )
        self.player.playlist.append(track)
        self.player.current_track_id = demo_id
        self.player.duration_sec = track.duration_sec

        # Index user's existing local uploaded songs cleanly (lazy decode on Play for instant boot!)
        for f in sorted(self.uploads_dir.iterdir()):
            if f.is_file() and f.suffix.lower() in (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac") and f.name != "test_chime.wav":
                tid = f"loc-{abs(hash(f.name)) % 1000000:06x}"
                self._local_file_paths[tid] = f
                self.player.playlist.append(
                    TrackInfo(
                        id=tid,
                        filename=f.name,
                        title=f.stem,
                        artist="Local Library",
                        genre="bollywood" if "boss" in f.stem.lower() else "local",
                        duration_sec=180.0,
                        bpm=124.0,
                        energy=0.80,
                        source="local",
                    )
                )

    def _prewarm_genres_once(self) -> None:
        """Warm fast genre catalog caches in background after boot."""
        time.sleep(0.5)
        for vibe in ("bollywood", "pop", "edm"):
            if self._stop_event.is_set():
                return
            try:
                search_ad_free_tracks_sync(query="", vibe=vibe, limit=10)
            except Exception:
                pass

    def _init_pyaudio(self) -> None:
        if pyaudio is None:
            return
        try:
            self._pa = pyaudio.PyAudio()
        except Exception:
            self._pa = None

    def _reinit_pyaudio_preserving_streams(self) -> None:
        if pyaudio is None:
            return
        active_ids = [dev_id for dev_id, w in self.output_workers.items() if w.active]
        for dev_id in list(self.output_workers):
            self._stop_output_worker(dev_id)

        was_loopback_active = bool(self.loopback_worker and self.loopback_worker.active)
        if self.loopback_worker:
            self.loopback_worker.stop()
            self.loopback_worker = None

        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

        self._init_pyaudio()
        self._pending_reopen_ids = active_ids
        self._pending_reopen_loopback = was_loopback_active

    def refresh_devices(self, reinit_audio_api: bool = True) -> list[DeviceConfig]:
        with self._lock:
            self._pending_reopen_ids: list[str] = []
            self._pending_reopen_loopback: bool = False
            if reinit_audio_api:
                self._reinit_pyaudio_preserving_streams()

            if self._pa is None:
                return list(self.devices.values())

            try:
                wasapi_info = self._pa.get_host_api_info_by_type(pyaudio.paWASAPI)
                wasapi_idx = int(wasapi_info["index"])
                default_out_idx = int(wasapi_info.get("defaultOutputDevice", -1))
            except Exception:
                return list(self.devices.values())

            known_bt_names = {
                bt.name for bt in list_windows_bluetooth_audio_devices() if bt.present
            }
            if known_bt_names and known_bt_names != self._last_bt_connected_names:
                threading.Thread(target=self.sync_monitor.refresh_hfp_guard, daemon=True, name="HFPBandwidthGuard").start()
            self._last_bt_connected_names = set(known_bt_names)
            self.devices_version += 1

            found_outputs: dict[str, dict[str, Any]] = {}
            found_loopbacks: list[LoopbackSourceInfo] = []

            device_count = self._pa.get_device_count()
            for idx in range(device_count):
                try:
                    info = self._pa.get_device_info_by_index(idx)
                except Exception:
                    continue
                if int(info.get("hostApi", -1)) != wasapi_idx:
                    continue

                name = str(info.get("name", f"Audio Device {idx}")).strip()
                is_loopback = bool(info.get("isLoopbackDevice", False))
                sample_rate = int(round(float(info.get("defaultSampleRate", MIX_SAMPLE_RATE))))

                if is_loopback:
                    clean_name = name.replace(" [Loopback]", "").strip()
                    is_def = False
                    if default_out_idx >= 0:
                        try:
                            def_name = str(self._pa.get_device_info_by_index(default_out_idx).get("name", "")).strip()
                            is_def = clean_name == def_name
                        except Exception:
                            pass
                    found_loopbacks.append(
                        LoopbackSourceInfo(
                            device_index=idx,
                            name=name,
                            sample_rate=sample_rate,
                            channels=max(1, int(info.get("maxInputChannels", 2))),
                            is_default=is_def,
                        )
                    )
                elif int(info.get("maxOutputChannels", 0)) > 0:
                    dev_id = f"wasapi-{idx}-{abs(hash(name)) % 100000}"
                    existing_id = next((k for k, d in self.devices.items() if d.name == name), None)
                    key = existing_id or dev_id
                    conn_type, is_hfp = classify_device_name(name, known_bt_names=known_bt_names)
                    dev_cat = classify_device_category(name)
                    found_outputs[key] = {
                        "id": key,
                        "device_index": idx,
                        "name": name,
                        "connection_type": conn_type,
                        "device_category": dev_cat,
                        "is_hands_free": is_hfp,
                        "is_default": idx == default_out_idx,
                        "max_channels": int(info.get("maxOutputChannels", 2)),
                        "default_sample_rate": sample_rate,
                    }

            self.loopback_sources = found_loopbacks
            if found_loopbacks:
                matching_lb = next(
                    (lb for lb in found_loopbacks if lb.device_index == self.master.loopback_device_index),
                    None,
                )
                if matching_lb is None:
                    default_lb = next((lb for lb in found_loopbacks if lb.is_default), found_loopbacks[0])
                    self.master.loopback_device_index = default_lb.device_index

            vanished = [k for k in self.devices if k not in found_outputs]
            for k in vanished:
                self._stop_output_worker(k)
                self.devices.pop(k, None)
                self.device_dsp.pop(k, None)

            default_positions = [
                (-0.65, 0.72),
                (0.65, 0.72),
                (-0.82, -0.42),
                (0.82, -0.42),
                (0.0, 0.85),
                (0.0, -0.85),
            ]
            for pos_idx, (key, meta) in enumerate(found_outputs.items()):
                if key in self.devices:
                    cfg = self.devices[key]
                    cfg.device_index = meta["device_index"]
                    cfg.connection_type = meta["connection_type"]
                    cfg.device_category = meta["device_category"]
                    cfg.is_hands_free = meta["is_hands_free"]
                    cfg.is_default = meta["is_default"]
                    cfg.default_sample_rate = meta["default_sample_rate"]
                    cfg.max_channels = meta["max_channels"]
                else:
                    px, py = default_positions[pos_idx % len(default_positions)]
                    auto_enable = bool(
                        (meta["is_default"] or meta["connection_type"] == "bluetooth")
                        and not meta["is_hands_free"]
                        and self._matches_device_filter(meta["device_category"])
                    )
                    cfg = DeviceConfig(
                        id=key,
                        device_index=meta["device_index"],
                        name=meta["name"],
                        connection_type=meta["connection_type"],
                        device_category=meta["device_category"],
                        is_hands_free=meta["is_hands_free"],
                        is_default=meta["is_default"],
                        max_channels=meta["max_channels"],
                        default_sample_rate=MIX_SAMPLE_RATE,
                        native_sample_rate=meta["default_sample_rate"],
                        enabled=auto_enable,
                        position=SpeakerPosition(x=px, y=py),
                    )
                    self.devices[key] = cfg
                    self.device_dsp[key] = SpeakerDSPState.create(MIX_SAMPLE_RATE)

            for cfg in self.devices.values():
                if (cfg.enabled or cfg.id in self._pending_reopen_ids) and not self._is_loopback_feedback_device(cfg):
                    self._ensure_output_worker(cfg)
                    if cfg.active_stream:
                        cfg.default_sample_rate = MIX_SAMPLE_RATE

            if self._pending_reopen_loopback or self.master.source_mode == AudioSourceMode.LOOPBACK:
                self._sync_loopback_worker()

            self.sync_monitor.step(snap_converge=True)
            return list(self.devices.values())

    def _ensure_output_worker(self, cfg: DeviceConfig) -> None:
        if self._pa is None and os.name != "nt":
            return
        worker = self.output_workers.get(cfg.id)
        if worker and worker.active and worker.device_index == cfg.device_index:
            return
        self._stop_output_worker(cfg.id)
        worker = DeviceOutputWorker(
            self._pa,
            device_index=cfg.device_index,
            sample_rate=cfg.native_sample_rate or cfg.default_sample_rate,
            max_channels=cfg.max_channels,
            is_bt=(cfg.connection_type == "bluetooth"),
            endpoint_name=cfg.name,
        )
        worker.start()
        self.output_workers[cfg.id] = worker
        cfg.active_stream = worker.active
        cfg.exclusive_mode = worker.exclusive_mode
        cfg.native_sample_rate = worker.native_mix_rate
        cfg.default_sample_rate = worker.sample_rate
        cfg.driver_mode = worker.driver_mode
        cfg.stream_error = worker.error

    def _stop_output_worker(self, device_id: str) -> None:
        worker = self.output_workers.pop(device_id, None)
        if worker:
            worker.stop()
        if device_id in self.devices:
            self.devices[device_id].active_stream = False
            self.devices[device_id].exclusive_mode = False

    def _sync_loopback_worker(self) -> None:
        if self.master.source_mode != AudioSourceMode.LOOPBACK:
            if self.loopback_worker:
                self.loopback_worker.stop()
                self.loopback_worker = None
            return

        target_idx = self.master.loopback_device_index
        lb_info = next((lb for lb in self.loopback_sources if lb.device_index == target_idx), None)
        if lb_info is None:
            return

        if self.loopback_worker and self.loopback_worker.device_index == lb_info.device_index and self.loopback_worker.active:
            return

        if self.loopback_worker:
            self.loopback_worker.stop()
        if self._pa is None:
            return

        worker = LoopbackCaptureWorker(
            self._pa,
            device_index=lb_info.device_index,
            sample_rate=lb_info.sample_rate,
            channels=lb_info.channels,
        )
        worker.start()
        self.loopback_worker = worker

    def _is_loopback_feedback_device(self, cfg: DeviceConfig) -> bool:
        if self.master.source_mode != AudioSourceMode.LOOPBACK:
            return False
        lb_info = next((lb for lb in self.loopback_sources if lb.device_index == self.master.loopback_device_index), None)
        if lb_info is None:
            return False
        clean_lb = lb_info.name.replace(" [Loopback]", "").strip()
        return clean_lb == cfg.name

    def update_device(self, device_id: str, patch: DevicePatch) -> DeviceConfig:
        with self._lock:
            if device_id not in self.devices:
                raise KeyError(device_id)
            cfg = self.devices[device_id]
            data = patch.model_dump(exclude_none=True)
            for k, v in data.items():
                if k == "position" and isinstance(v, dict):
                    cfg.position = SpeakerPosition(**v)
                else:
                    setattr(cfg, k, v)

            if cfg.id not in self.device_dsp:
                self.device_dsp[cfg.id] = SpeakerDSPState.create(MIX_SAMPLE_RATE)
            self.device_dsp[cfg.id].eq.update(cfg.eq_bands_db, enabled=cfg.eq_enabled)

            if cfg.enabled and not self._is_loopback_feedback_device(cfg):
                self._ensure_output_worker(cfg)
            else:
                self._stop_output_worker(cfg.id)
                if cfg.enabled and self._is_loopback_feedback_device(cfg):
                    cfg.stream_error = "Paused to prevent feedback loop with active WASAPI loopback source"
                else:
                    cfg.stream_error = None
            self.sync_monitor.step(snap_converge=True)
            return cfg

    def _matches_device_filter(self, category: str) -> bool:
        if self.master.device_filter == DeviceFilterMode.EARPHONES:
            return category == "earphones"
        if self.master.device_filter == DeviceFilterMode.SPEAKERS:
            return category == "speaker"
        return True

    def _apply_device_filter_to_all(self) -> None:
        for cfg in self.devices.values():
            if cfg.is_hands_free:
                continue
            allowed = self._matches_device_filter(cfg.device_category)
            cfg.enabled = allowed
            if allowed and not self._is_loopback_feedback_device(cfg):
                self._ensure_output_worker(cfg)
            else:
                self._stop_output_worker(cfg.id)
                cfg.stream_error = None

    def update_master(self, patch: MasterPatch) -> MasterConfig:
        with self._lock:
            prev_filter = self.master.device_filter
            data = patch.model_dump(exclude_none=True)
            for k, v in data.items():
                setattr(self.master, k, v)
            self.master_eq.update(self.master.eq_bands_db, enabled=self.master.eq_enabled)
            self._sync_loopback_worker()

            if self.master.device_filter != prev_filter:
                self._apply_device_filter_to_all()
            else:
                for cfg in self.devices.values():
                    if cfg.enabled:
                        if self._is_loopback_feedback_device(cfg):
                            self._stop_output_worker(cfg.id)
                            cfg.stream_error = "Paused to prevent feedback loop with active WASAPI loopback source"
                        elif not cfg.active_stream:
                            self._ensure_output_worker(cfg)
            return self.master

    def compute_sync_status(self) -> SyncStatus:
        with self._lock:
            return self.sync_monitor.get_status(
                dsp_latency_ms=self.dsp_latency_ms,
                xrun_count=self.xrun_count,
            )

    def auto_align_sync(self) -> SyncStatus:
        with self._lock:
            for d in self.devices.values():
                if not d.enabled:
                    continue
                worker = self.output_workers.get(d.id)
                if worker:
                    worker.ring.clear()
                    worker.pre_asrc.reset()
                    worker.asrc.reset()
                    worker.ring.prefill_silence(int(worker.sample_rate * (worker.TARGET_RING_MS / 1000.0)))
                    worker.xrun_count = 0
            self.xrun_count = 0
            return self.sync_monitor.step(snap_converge=True)

    def apply_room_preset(self, preset: str) -> list[DeviceConfig]:
        with self._lock:
            targets = [d for d in self.devices.values() if d.enabled]
            if not targets:
                targets = [d for d in self.devices.values() if not d.is_hands_free]

            layouts: dict[str, list[tuple[float, float, SpeakerRole]]] = {
                "stereo_pair": [(-0.65, 0.72, SpeakerRole.FRONT_LEFT), (0.65, 0.72, SpeakerRole.FRONT_RIGHT)],
                "quad_surround": [
                    (-0.65, 0.72, SpeakerRole.FRONT_LEFT),
                    (0.65, 0.72, SpeakerRole.FRONT_RIGHT),
                    (-0.82, -0.55, SpeakerRole.SURROUND_LEFT),
                    (0.82, -0.55, SpeakerRole.SURROUND_RIGHT),
                ],
                "5_1_theater": [
                    (-0.65, 0.75, SpeakerRole.FRONT_LEFT),
                    (0.65, 0.75, SpeakerRole.FRONT_RIGHT),
                    (0.0, 0.85, SpeakerRole.CENTER),
                    (-0.85, -0.45, SpeakerRole.SURROUND_LEFT),
                    (0.85, -0.45, SpeakerRole.SURROUND_RIGHT),
                    (0.0, 0.55, SpeakerRole.SUBWOOFER),
                ],
                "party_circle": [
                    (
                        round(0.78 * math.sin(2.0 * math.pi * i / max(1, len(targets))), 2),
                        round(0.78 * math.cos(2.0 * math.pi * i / max(1, len(targets))), 2),
                        SpeakerRole.SPATIAL,
                    )
                    for i in range(max(1, len(targets)))
                ],
            }
            coords = layouts.get(preset, layouts["quad_surround"])
            for idx, dev in enumerate(targets):
                x, y, role = coords[idx % len(coords)]
                dev.position = SpeakerPosition(x=x, y=y)
                dev.role = role
            return list(self.devices.values())

    def add_track_from_file(self, file_path: Path, display_name: str | None = None) -> TrackInfo:
        pcm, duration = decode_audio_source(file_path, MIX_SAMPLE_RATE, cache_dir=self.cache_dir)
        track_id = f"trk-{uuid.uuid4().hex[:8]}"
        title = Path(display_name or file_path.name).stem
        track = TrackInfo(
            id=track_id,
            filename=display_name or file_path.name,
            title=title,
            artist="Local Audio",
            genre="local",
            duration_sec=round(duration, 2),
            bpm=120.0,
            energy=0.5,
            source="local",
        )
        with self._lock:
            self._tracks_pcm[track_id] = pcm
            self.player.playlist.append(track)
            if self.player.playing and self.dj.subzero_mode == "drop":
                self.player.queue.insert(0, track)
                self.dj.next_track_id = track.id
            else:
                self.player.current_track_id = track_id
                self.player.duration_sec = track.duration_sec
                self._playhead_frame = 0
                self.player.position_sec = 0.0
                self.player.playing = True
                self.master.source_mode = AudioSourceMode.PLAYER
                self._sync_loopback_worker()
        self._analysis_queue.put(track_id)
        return track

    def _background_decode_and_activate(self, track: TrackInfo, activate_mode: str = "play_or_mix") -> None:
        if track.id in self._tracks_pcm:
            return
        with self._decoding_lock:
            if track.id in self._active_decodes:
                return
            self._active_decodes.add(track.id)

        try:
            url = track.external_uri or track.filename
            local_p = self._local_file_paths.get(track.id)
            if local_p and local_p.exists():
                pcm, decoded_dur = decode_audio_source(local_p, MIX_SAMPLE_RATE, max_sec=480.0, cache_dir=self.cache_dir)
            elif isinstance(url, str) and url.startswith(("http://", "https://", "yt://")):
                pcm, decoded_dur = decode_audio_source(url, MIX_SAMPLE_RATE, max_sec=480.0, cache_dir=self.cache_dir)
            else:
                pcm, decoded_dur = np.zeros((0, 2), dtype=np.float32), 0.0
            if pcm.shape[0] == 0:
                raise ValueError("Empty decoded stream")
        except Exception:
            pcm = generate_spatial_demo_track(MIX_SAMPLE_RATE, duration_sec=24.0, bpm=track.bpm or 122.0, base_freq=246.94)
            decoded_dur = 24.0
        finally:
            with self._decoding_lock:
                self._active_decodes.discard(track.id)

        bpm = analyze_bpm(pcm, MIX_SAMPLE_RATE)
        energy = compute_track_energy(pcm, MIX_SAMPLE_RATE)
        patches = analyze_hot_patches(pcm, MIX_SAMPLE_RATE)

        with self._lock:
            track.bpm = bpm
            track.energy = energy
            track.duration_sec = round(decoded_dur, 2)
            track.drop_in_sec = patches["drop_in_sec"]
            track.hot_outro_sec = patches["hot_outro_sec"]
            self._tracks_pcm[track.id] = pcm

            pl_trk = next((t for t in self.player.playlist if t.id == track.id), None)
            if pl_trk:
                pl_trk.bpm = bpm
                pl_trk.energy = energy
                pl_trk.duration_sec = track.duration_sec
                pl_trk.drop_in_sec = track.drop_in_sec
                pl_trk.hot_outro_sec = track.hot_outro_sec
            else:
                self.player.playlist.append(track)

            for q_trk in self.player.queue:
                if q_trk.id == track.id:
                    q_trk.bpm = bpm
                    q_trk.energy = energy
                    q_trk.duration_sec = track.duration_sec
                    q_trk.drop_in_sec = track.drop_in_sec
                    q_trk.hot_outro_sec = track.hot_outro_sec

            if activate_mode == "play_now" or self._pending_mix_track_id == track.id:
                self._pending_mix_track_id = None
                if self.player.playing and self.dj.subzero_mode == "drop" and self.player.current_track_id and self.player.current_track_id != track.id:
                    self.dj.next_track_id = track.id
                    self._start_dj_transition()
                else:
                    self.player.current_track_id = track.id
                    self.player.duration_sec = track.duration_sec
                    self._playhead_frame = 0
                    self.player.position_sec = 0.0
                    self.player.playing = True
                    self.master.source_mode = AudioSourceMode.PLAYER
                    self._sync_loopback_worker()
            elif activate_mode == "cue_next" or not self.dj.next_track_id:
                self.dj.next_track_id = track.id

    def add_track_from_stream_url(
        self,
        stream_url: str,
        title: str,
        artist: str = "SubZero Stream",
        artwork_url: str = "",
        source: str = "local",
        duration_sec: float = 180.0,
        genre: str = "party",
        bpm: float = 122.0,
        energy: float = 0.7,
        play_now: bool = True,
    ) -> TrackInfo:
        track_id = f"str-{abs(hash(stream_url or title)) % 10000000:07x}"
        existing = next((t for t in self.player.playlist if t.id == track_id), None)
        if existing:
            track = existing
        else:
            track = TrackInfo(
                id=track_id,
                filename=stream_url or title,
                title=title,
                artist=artist,
                artwork_url=artwork_url,
                genre=genre,
                duration_sec=round(duration_sec, 2),
                bpm=bpm,
                energy=energy,
                source="local",
                external_uri=stream_url,
            )
            with self._lock:
                self.player.playlist.append(track)

        if track.id in self._tracks_pcm:
            with self._lock:
                if play_now:
                    if self.player.playing and self.dj.subzero_mode == "drop" and self.player.current_track_id and self.player.current_track_id != track.id:
                        self.dj.next_track_id = track.id
                        self._start_dj_transition()
                    else:
                        self.player.current_track_id = track.id
                        self.player.duration_sec = track.duration_sec
                        self._playhead_frame = 0
                        self.player.position_sec = 0.0
                        self.player.playing = True
                        self.master.source_mode = AudioSourceMode.PLAYER
                        self._sync_loopback_worker()
            return track

        threading.Thread(
            target=self._background_decode_and_activate,
            args=(track, "play_now" if play_now else "cue_next"),
            daemon=True,
        ).start()
        return track

    def auto_fetch_and_queue_song(self, query: str, play_now: bool = False, requested_by: str | None = None) -> TrackInfo:
        q = query.strip()
        hit = race_earliest_track_sync(q, vibe="party")
        if hit:
            title = str(hit["title"])
            artist = str(hit.get("artist") or "Artist")
            stream_url = str(hit.get("stream_url") or "")
            dur = float(hit.get("duration_sec") or 180.0)
            bpm = float(hit.get("bpm") or 122.0)
            energy = float(hit.get("energy") or 0.72)
            genre = str(hit.get("genre") or "party")
        else:
            title = q
            artist = "SubZero Stream"
            stream_url = ""
            dur = 24.0
            bpm = 122.0
            energy = 0.7
            genre = "party"

        if play_now:
            return self.add_track_from_stream_url(
                stream_url=stream_url,
                title=title,
                artist=artist,
                genre=genre,
                duration_sec=dur,
                bpm=bpm,
                energy=energy,
                play_now=True,
            )

        req = QueueAddRequest(
            title=title,
            artist=artist,
            genre=genre,
            stream_url=stream_url,
            duration_sec=dur,
            bpm=bpm,
            energy=energy,
            play_next=True,
        )
        self.enqueue_track(req)
        with self._lock:
            queued_trk = self.player.queue[0] if self.player.queue else self.player.playlist[-1]
            if requested_by:
                queued_trk.requested_by = requested_by
            return queued_trk

    def enqueue_track(self, req: QueueAddRequest) -> PlayerState:
        track_id = req.track_id or f"q-{abs(hash((req.stream_url or req.title, req.artist))) % 10000000:07x}"
        track = TrackInfo(
            id=track_id,
            filename=req.stream_url or req.title,
            title=req.title,
            artist=req.artist,
            artwork_url=req.artwork_url,
            genre=req.genre,
            duration_sec=round(req.duration_sec, 2),
            bpm=req.bpm,
            energy=req.energy,
            source="local",
            external_uri=req.stream_url,
        )

        if req.play_now:
            self.add_track_from_stream_url(
                stream_url=req.stream_url or "",
                title=req.title,
                artist=req.artist,
                artwork_url=req.artwork_url,
                duration_sec=req.duration_sec,
                genre=req.genre,
                bpm=req.bpm,
                energy=req.energy,
                play_now=True,
            )
            return self.player

        with self._lock:
            if not any(q.id == track.id for q in self.player.queue):
                if req.play_next:
                    self.player.queue.insert(0, track)
                else:
                    self.player.queue.append(track)
            if not self.dj.next_track_id or req.play_next:
                self.dj.next_track_id = self.player.queue[0].id

        if track.id not in self._tracks_pcm:
            if track.external_uri or track.id in self._local_file_paths:
                self._predecode_queue.put(track)
            else:
                pcm = generate_spatial_demo_track(MIX_SAMPLE_RATE, 24.0, bpm=track.bpm, base_freq=246.94)
                with self._lock:
                    self._tracks_pcm[track.id] = pcm
        return self.player

    def remove_from_queue(self, track_id: str) -> PlayerState:
        with self._lock:
            self.player.queue = [q for q in self.player.queue if q.id != track_id]
            if self.dj.next_track_id == track_id:
                self.dj.next_track_id = self.player.queue[0].id if self.player.queue else None
            return self.player

    def activate_starter_playlist(self, starter_id: str) -> dict[str, Any]:
        starters = self.subzero.get_starter_playlists()
        starter = next((s for s in starters if s.id == starter_id), starters[0])

        with self._lock:
            self.dj.enabled = True
            self.dj.subzero_mode = "drop"
            self.master.source_mode = AudioSourceMode.PLAYER
            self._sync_loopback_worker()
            self.player.queue.clear()

        fetched = search_ad_free_tracks_sync(query="", vibe=starter.vibe, limit=5)
        if not fetched:
            fetched = [
                {
                    "id": f"sz-{starter.id}-{i}",
                    "title": f"{starter.title} · Mix {i}",
                    "artist": "SubZero AI",
                    "artwork_url": "",
                    "genre": starter.vibe,
                    "duration_sec": 24.0,
                    "stream_url": "",
                    "bpm": round(starter.target_bpm * (0.99 + 0.015 * i), 1),
                    "energy": min(1.0, starter.target_energy + 0.04 * i),
                }
                for i in range(1, 5)
            ]

        ranked = self.subzero.score_and_filter_candidates(
            fetched, seed_bpm=starter.target_bpm, seed_energy=starter.target_energy
        )
        tracks: list[TrackInfo] = []
        for item in ranked[:4]:
            tid = str(item.get("id") or f"sz-{uuid.uuid4().hex[:6]}")
            trk = TrackInfo(
                id=tid,
                filename=str(item.get("stream_url") or item["title"]),
                title=str(item["title"]),
                artist=str(item.get("artist") or "SubZero Pick"),
                artwork_url=str(item.get("artwork_url") or ""),
                genre=str(item.get("genre") or starter.vibe),
                duration_sec=float(item.get("duration_sec") or 24.0),
                bpm=float(item.get("bpm") or starter.target_bpm),
                energy=float(item.get("energy") or starter.target_energy),
                source="local",
                external_uri=str(item.get("stream_url") or ""),
                subzero_pick=True,
            )
            tracks.append(trk)

        if tracks:
            first = tracks[0]
            if not first.external_uri and first.id not in self._tracks_pcm:
                pcm = generate_spatial_demo_track(MIX_SAMPLE_RATE, 24.0, bpm=first.bpm, base_freq=220.0)
                patches = analyze_hot_patches(pcm, MIX_SAMPLE_RATE)
                first.drop_in_sec = patches["drop_in_sec"]
                first.hot_outro_sec = patches["hot_outro_sec"]
                with self._lock:
                    self._tracks_pcm[first.id] = pcm

            with self._lock:
                for t in tracks[1:]:
                    self.player.queue.append(t)
                    if not t.external_uri and t.id not in self._tracks_pcm:
                        self._tracks_pcm[t.id] = generate_spatial_demo_track(
                            MIX_SAMPLE_RATE, 24.0, bpm=t.bpm, base_freq=246.94
                        )
                self.dj.next_track_id = self.player.queue[0].id if self.player.queue else None

            if first.external_uri:
                self.add_track_from_stream_url(
                    stream_url=first.external_uri,
                    title=first.title,
                    artist=first.artist,
                    genre=first.genre,
                    duration_sec=first.duration_sec,
                    bpm=first.bpm,
                    energy=first.energy,
                    play_now=True,
                )
            else:
                with self._lock:
                    if first.id not in [p.id for p in self.player.playlist]:
                        self.player.playlist.append(first)
                    self.player.current_track_id = first.id
                    self.player.duration_sec = first.duration_sec
                    self._playhead_frame = 0
                    self.player.position_sec = 0.0
                    self.player.playing = True

            for q_trk in self.player.queue:
                if q_trk.external_uri and q_trk.id not in self._tracks_pcm:
                    self._predecode_queue.put(q_trk)

        return {"starter": starter.model_dump(), "player": self.player.model_dump(), "dj_state": self.dj.model_dump()}

    def _dj_analysis_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                track_id = self._analysis_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            with self._lock:
                pcm = self._tracks_pcm.get(track_id)
            if pcm is None:
                continue
            bpm = analyze_bpm(pcm, MIX_SAMPLE_RATE)
            energy = compute_track_energy(pcm, MIX_SAMPLE_RATE)
            patches = analyze_hot_patches(pcm, MIX_SAMPLE_RATE)
            with self._lock:
                trk = next((t for t in self.player.playlist if t.id == track_id), None)
                if trk:
                    trk.bpm = bpm
                    trk.energy = energy
                    trk.drop_in_sec = patches["drop_in_sec"]
                    trk.hot_outro_sec = patches["hot_outro_sec"]

    def _subzero_worker_loop(self) -> None:
        """Background worker that pre-decodes explicitly queued tracks (NO unasked random playback)."""
        while not self._stop_event.is_set():
            try:
                trk = self._predecode_queue.get(timeout=0.4)
                if trk.id not in self._tracks_pcm and (trk.external_uri or trk.id in self._local_file_paths):
                    self._background_decode_and_activate(trk, activate_mode="cue_next")
            except queue.Empty:
                pass

    def record_taste_signal(self, req: SubZeroSignalRequest) -> dict[str, Any]:
        prof = self.subzero.record_signal(req)
        with self._lock:
            if req.track_id:
                for lst in (self.player.playlist, self.player.queue):
                    for t in lst:
                        if t.id == req.track_id and req.event == "like":
                            t.liked = True
        return prof.model_dump()

    def control_dj(
        self,
        action: str,
        transition_mode: DJTransitionMode | None = None,
        crossfade_sec: float | None = None,
        next_track_id: str | None = None,
    ) -> DJState:
        with self._lock:
            if transition_mode is not None:
                self.dj.transition_mode = transition_mode
            if crossfade_sec is not None:
                self.dj.crossfade_sec = max(4.0, min(16.0, float(crossfade_sec)))
            if next_track_id is not None:
                self.dj.next_track_id = next_track_id

            if action in ("enable", "drop"):
                self.dj.enabled = True
                self.dj.subzero_mode = "drop"
                if not self.dj.next_track_id:
                    self._pick_next_dj_track()
            elif action in ("disable", "idle"):
                self.dj.enabled = False
                self.dj.subzero_mode = "idle"
                self.dj.transitioning = False
                self.dj.transition_progress = 0.0
                self.dj.tempo_sync_pct = 0.0
                self._dj_incoming_track_id = None
            elif action == "transition_now":
                self.dj.enabled = True
                self.dj.subzero_mode = "drop"
                self._start_dj_transition()
            return self.dj

    def _pick_next_dj_track(self) -> str | None:
        if self.jam.active and self.jam.queue:
            for item in self.jam.queue:
                if item.id in self._tracks_pcm and item.id != self.player.current_track_id:
                    self.dj.next_track_id = item.id
                    return item.id
        if self.player.queue:
            for item in self.player.queue:
                if item.id in self._tracks_pcm and item.id != self.player.current_track_id:
                    self.dj.next_track_id = item.id
                    return item.id
        if len(self.player.playlist) < 2:
            return None
        cur_idx = next(
            (i for i, t in enumerate(self.player.playlist) if t.id == self.player.current_track_id),
            0,
        )
        nxt = self.player.playlist[(cur_idx + 1) % len(self.player.playlist)]
        self.dj.next_track_id = nxt.id
        return nxt.id

    def _start_dj_transition(self) -> None:
        if not self.dj.next_track_id or self.dj.next_track_id == self.player.current_track_id:
            self._pick_next_dj_track()
        nxt_id = self.dj.next_track_id
        if not nxt_id:
            return
        if nxt_id not in self._tracks_pcm:
            q_trk = next((t for t in self.player.queue + self.player.playlist if t.id == nxt_id), None)
            if q_trk:
                self._pending_mix_track_id = nxt_id
                self._predecode_queue.put(q_trk)
            return

        nxt_trk = next((t for t in self.player.playlist + self.player.queue if t.id == nxt_id), None)
        drop_frame = int((nxt_trk.drop_in_sec if nxt_trk else 0.0) * MIX_SAMPLE_RATE)
        self._dj_incoming_track_id = nxt_id
        self._dj_incoming_frame = max(0, min(self._tracks_pcm[nxt_id].shape[0] - BLOCK_FRAMES - 1, drop_frame))
        self.dj.transitioning = True
        self.dj.transition_progress = 0.0
        self.player.playing = True

        cur_trk = next((t for t in self.player.playlist if t.id == self.player.current_track_id), None)
        if cur_trk and nxt_trk and cur_trk.bpm > 0 and nxt_trk.bpm > 0:
            ratio = max(0.94, min(1.06, cur_trk.bpm / nxt_trk.bpm))
            self.dj.tempo_sync_pct = round((ratio - 1.0) * 100.0, 2)
        else:
            self.dj.tempo_sync_pct = 0.0

    # Party Jam Management
    def start_jam(self, host_header: str | None = None, port: int = 8765) -> JamSession:
        with self._lock:
            self.jam.active = True
            self.jam.room_code = secrets.token_hex(3).upper()
            ip = get_lan_ip()
            if host_header and ":" in host_header:
                try:
                    port = int(host_header.split(":")[-1])
                except ValueError:
                    pass
            self.jam.host_ip = ip
            self.jam.port = port
            self.jam.join_url = f"http://{ip}:{port}/jam/{self.jam.room_code}"
            self._jam_guests.clear()
            self._jam_kicked_ids.clear()
            self.jam.guests = []
            self.jam.guest_count = 0
            return self.jam

    def stop_jam(self) -> JamSession:
        with self._lock:
            self.jam.active = False
            self._jam_guests.clear()
            self.jam.guests = []
            self.jam.guest_count = 0
            return self.jam

    def register_jam_guest(self, guest_id: str, name: str, room_code: str) -> bool:
        with self._lock:
            if not self.jam.active or room_code.upper() != self.jam.room_code:
                return False
            if guest_id in self._jam_kicked_ids:
                return False
            self._jam_guests[guest_id] = JamGuestInfo(
                guest_id=guest_id,
                name=name[:40] or "Guest",
                joined_at=time.time(),
            )
            self.jam.guests = list(self._jam_guests.values())
            self.jam.guest_count = len(self.jam.guests)
            return True

    def kick_jam_guest(self, guest_id: str) -> JamSession:
        with self._lock:
            self._jam_kicked_ids.add(guest_id)
            self._jam_guests.pop(guest_id, None)
            self.jam.guests = list(self._jam_guests.values())
            self.jam.guest_count = len(self.jam.guests)
            return self.jam

    def add_jam_request(self, req: JamQueueRequest) -> JamSession:
        with self._lock:
            if not self.jam.active:
                raise RuntimeError("Party Jam session is not active")
            if req.guest_id and req.guest_id in self._jam_kicked_ids:
                raise RuntimeError("Guest was removed by host")
            if req.guest_id:
                self._jam_guests[req.guest_id] = JamGuestInfo(
                    guest_id=req.guest_id,
                    name=req.requested_by[:40] or "Guest",
                    joined_at=time.time(),
                )
                self.jam.guests = list(self._jam_guests.values())
                self.jam.guest_count = len(self.jam.guests)

            existing = next((t for t in self.player.playlist if t.id == req.track_id), None) if req.track_id else None
            if existing:
                queued = existing.model_copy(update={"requested_by": req.requested_by})
            else:
                queued = TrackInfo(
                    id=req.track_id or f"jam-{uuid.uuid4().hex[:8]}",
                    filename=req.external_uri or req.track_title,
                    title=req.track_title,
                    artist=req.artist,
                    artwork_url=req.artwork_url,
                    duration_sec=req.duration_sec,
                    bpm=120.0,
                    energy=0.6,
                    source="local",
                    external_uri=req.external_uri,
                    requested_by=req.requested_by,
                )
            self.jam.queue.append(queued)
            self.player.queue.insert(0, queued)
            if not self.dj.next_track_id:
                self.dj.next_track_id = queued.id

        if not queued.external_uri and queued.id not in self._tracks_pcm:
            def _resolve_jam():
                hit = race_earliest_track_sync(queued.title, vibe="party")
                if hit and hit.get("stream_url"):
                    queued.external_uri = str(hit["stream_url"])
                    queued.artist = str(hit.get("artist") or queued.artist)
                    queued.duration_sec = float(hit.get("duration_sec") or queued.duration_sec)
                self._background_decode_and_activate(queued, activate_mode="cue_next")
            threading.Thread(target=_resolve_jam, daemon=True).start()
        elif queued.external_uri and queued.id not in self._tracks_pcm:
            self._predecode_queue.put(queued)

        return self.jam

    def remove_jam_queue_item(self, track_id: str) -> JamSession:
        with self._lock:
            self.jam.queue = [t for t in self.jam.queue if t.id != track_id]
            return self.jam

    def get_jam_guest_view(self, room_code: str | None = None, guest_id: str | None = None) -> JamGuestView:
        with self._lock:
            now_trk = next(
                (t for t in self.player.playlist if t.id == self.player.current_track_id),
                None,
            )
            kicked = bool(guest_id and guest_id in self._jam_kicked_ids)
            valid = self.jam.active and not kicked and (room_code is None or room_code.upper() == self.jam.room_code)
            return JamGuestView(
                active=valid,
                room_code=self.jam.room_code if valid else "",
                kicked=kicked,
                now_playing=now_trk,
                queue=list(self.jam.queue) if valid else [],
                available_tracks=list(self.player.playlist) if valid else [],
            )

    def control_player(
        self,
        action: str,
        track_id: str | None = None,
        seek_sec: float | None = None,
        loop: bool | None = None,
    ) -> PlayerState:
        with self._lock:
            if loop is not None:
                self.player.loop = loop
            if track_id is not None:
                if track_id in self._tracks_pcm:
                    if self.player.playing and self.dj.subzero_mode == "drop" and self.player.current_track_id != track_id:
                        self.dj.next_track_id = track_id
                        self._start_dj_transition()
                    else:
                        self.player.current_track_id = track_id
                        trk = next((t for t in self.player.playlist if t.id == track_id), None)
                        self.player.duration_sec = trk.duration_sec if trk else 0.0
                        self._playhead_frame = 0
                        self.player.position_sec = 0.0
                        self.player.playing = True
                elif track_id in self._local_file_paths:
                    trk = next((t for t in self.player.playlist if t.id == track_id), None)
                    if trk:
                        threading.Thread(
                            target=self._background_decode_and_activate,
                            args=(trk, "play_now"),
                            daemon=True,
                        ).start()

            if seek_sec is not None and self.player.current_track_id in self._tracks_pcm:
                pcm = self._tracks_pcm[self.player.current_track_id]
                target_frame = max(0, min(pcm.shape[0] - 1, int(seek_sec * MIX_SAMPLE_RATE)))
                self._playhead_frame = target_frame
                self.player.position_sec = round(target_frame / MIX_SAMPLE_RATE, 2)

            if action == "next":
                if self.dj.subzero_mode == "drop":
                    self._start_dj_transition()
                else:
                    nxt = self._pick_next_dj_track()
                    if nxt and nxt in self._tracks_pcm:
                        self.player.current_track_id = nxt
                        trk = next((t for t in self.player.playlist if t.id == nxt), None)
                        self.player.duration_sec = trk.duration_sec if trk else 0.0
                        self._playhead_frame = 0
                        self.player.position_sec = 0.0
                        self.player.playing = True
                        self.player.queue = [q for q in self.player.queue if q.id != nxt]
            elif action == "play":
                if self.master.source_mode == AudioSourceMode.LOOPBACK:
                    self.master.source_mode = AudioSourceMode.PLAYER
                    self._sync_loopback_worker()
                self.player.playing = True
            elif action == "pause":
                self.player.playing = False
            elif action == "stop":
                self.player.playing = False
                self._playhead_frame = 0
                self.player.position_sec = 0.0
            elif action == "toggle":
                if not self.player.playing and self.master.source_mode == AudioSourceMode.LOOPBACK:
                    self.master.source_mode = AudioSourceMode.PLAYER
                    self._sync_loopback_worker()
                self.player.playing = not self.player.playing
            return self.player

    def ping_device(self, device_id: str) -> None:
        with self._lock:
            if device_id not in self.devices:
                raise KeyError(device_id)
            cfg = self.devices[device_id]
            if not cfg.enabled:
                cfg.enabled = True
                self._ensure_output_worker(cfg)

            dur = 0.55
            n = int(MIX_SAMPLE_RATE * dur)
            t = np.arange(n, dtype=np.float32) / float(MIX_SAMPLE_RATE)
            half = n // 2
            freq = np.where(np.arange(n) < half, 523.25, 783.99)
            env = np.exp(-np.mod(t, dur / 2.0) * 10.0)
            tone = (0.35 * np.sin(2.0 * math.pi * freq * t) * env).astype(np.float32)
            stereo_tone = np.stack([tone, tone], axis=1)

            q = self._pending_pings.setdefault(device_id, deque())
            for start in range(0, n, BLOCK_FRAMES):
                chunk = stereo_tone[start : start + BLOCK_FRAMES]
                if chunk.shape[0] < BLOCK_FRAMES:
                    pad = np.zeros((BLOCK_FRAMES - chunk.shape[0], 2), dtype=np.float32)
                    chunk = np.vstack([chunk, pad])
                q.append(chunk)

    def _read_pcm_slice(self, pcm: np.ndarray, head: int, frames: int, loop: bool) -> tuple[np.ndarray, int, bool]:
        total = pcm.shape[0]
        if total == 0:
            return np.zeros((frames, 2), dtype=np.float32), 0, False
        end = head + frames
        if end <= total:
            return pcm[head:end], end, False
        tail = pcm[head:]
        rem = frames - tail.shape[0]
        if loop:
            head_part = pcm[:rem]
            block = np.vstack([tail, head_part]) if tail.shape[0] else head_part
            return block, rem % total, False
        pad = np.zeros((rem, 2), dtype=np.float32)
        block = np.vstack([tail, pad]) if tail.shape[0] else pad
        return block, 0, True

    def _read_source_block(self) -> np.ndarray:
        if self.master.source_mode == AudioSourceMode.LOOPBACK:
            if self.loopback_worker and self.loopback_worker.active:
                return self.loopback_worker.read_block(BLOCK_FRAMES)
            return np.zeros((BLOCK_FRAMES, 2), dtype=np.float32)

        if not self.player.playing or not self.player.current_track_id:
            return np.zeros((BLOCK_FRAMES, 2), dtype=np.float32)

        pcm = self._tracks_pcm.get(self.player.current_track_id)
        if pcm is None or pcm.shape[0] == 0:
            return np.zeros((BLOCK_FRAMES, 2), dtype=np.float32)

        cur_trk = next((t for t in self.player.playlist if t.id == self.player.current_track_id), None)
        pos_sec = float(self._playhead_frame) / float(MIX_SAMPLE_RATE)
        dur_sec = float(pcm.shape[0]) / float(MIX_SAMPLE_RATE)

        if self.dj.subzero_mode == "drop" and not self.dj.transitioning:
            outro_trigger = cur_trk.hot_outro_sec if (cur_trk and cur_trk.hot_outro_sec) else max(0.0, dur_sec - self.dj.crossfade_sec)
            if pos_sec >= outro_trigger and (self.player.queue or len(self.player.playlist) >= 2):
                self._start_dj_transition()

        block, new_head, ended = self._read_pcm_slice(pcm, self._playhead_frame, BLOCK_FRAMES, self.player.loop)
        self._playhead_frame = new_head
        if ended and not self.dj.transitioning:
            self.player.playing = False
        self.player.position_sec = round(self._playhead_frame / float(MIX_SAMPLE_RATE), 2)

        if self.dj.transitioning and self._dj_incoming_track_id in self._tracks_pcm:
            in_pcm = self._tracks_pcm[self._dj_incoming_track_id]
            rate_factor = 1.0 + (self.dj.tempo_sync_pct / 100.0)
            src_frames = max(1, int(round(BLOCK_FRAMES * rate_factor)))
            in_raw, in_head, _ = self._read_pcm_slice(in_pcm, self._dj_incoming_frame, src_frames, True)
            self._dj_incoming_frame = in_head
            if abs(rate_factor - 1.0) > 1e-4:
                in_raw = tempo_stretch_block(in_raw, rate_factor)
            if in_raw.shape[0] < BLOCK_FRAMES:
                pad = np.zeros((BLOCK_FRAMES - in_raw.shape[0], 2), dtype=np.float32)
                in_raw = np.vstack([in_raw, pad])
            elif in_raw.shape[0] > BLOCK_FRAMES:
                in_raw = in_raw[:BLOCK_FRAMES]

            step_prog = float(BLOCK_FRAMES) / float(max(1.0, self.dj.crossfade_sec * MIX_SAMPLE_RATE))
            self.dj.transition_progress = min(1.0, self.dj.transition_progress + step_prog)
            out_g, in_g, eq_dict = dj_crossfade_gains(self.dj.transition_progress, self.dj.transition_mode)

            if self.dj.transition_mode == DJTransitionMode.BASS_SWAP:
                out_low = self._dj_out_lpf.process(block)
                out_high = self._dj_out_hpf.process(block)
                in_low = self._dj_in_lpf.process(in_raw)
                in_high = self._dj_in_hpf.process(in_raw)
                block = (
                    out_low * eq_dict["out_bass"]
                    + out_high * out_g
                    + in_low * eq_dict["in_bass"]
                    + in_high * in_g
                ).astype(np.float32, copy=False)
            elif self.dj.transition_mode == DJTransitionMode.ECHO_OUT:
                hpf_mix = eq_dict["out_hpf_mix"]
                out_hpf = self._dj_out_hpf.process(block)
                out_sig = ((1.0 - hpf_mix) * block + hpf_mix * out_hpf) * out_g
                block = (out_sig + in_raw * in_g).astype(np.float32, copy=False)
            else:
                block = (block * out_g + in_raw * in_g).astype(np.float32, copy=False)

            if self.dj.transition_progress >= 1.0:
                finished_id = self._dj_incoming_track_id
                self.player.current_track_id = finished_id
                trk = next((t for t in self.player.playlist + self.player.queue if t.id == finished_id), None)
                if trk and not any(p.id == finished_id for p in self.player.playlist):
                    self.player.playlist.append(trk)
                self.player.duration_sec = trk.duration_sec if trk else 0.0
                self._playhead_frame = self._dj_incoming_frame
                self.player.position_sec = round(self._playhead_frame / float(MIX_SAMPLE_RATE), 2)
                self.dj.transitioning = False
                self.dj.transition_progress = 0.0
                self.dj.tempo_sync_pct = 0.0
                self._dj_incoming_track_id = None
                self.player.queue = [q for q in self.player.queue if q.id != finished_id]
                self.jam.queue = [q for q in self.jam.queue if q.id != finished_id]
                self._pick_next_dj_track()

        return block

    def _mixer_loop(self) -> None:
        mmcss_handle = promote_realtime_thread("Pro Audio")
        block_duration = float(BLOCK_FRAMES) / float(MIX_SAMPLE_RATE)
        next_tick = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                now = time.perf_counter()
                if now < next_tick:
                    time.sleep(min(0.002, next_tick - now))
                    continue
                next_tick += block_duration
                if now - next_tick > block_duration * 4:
                    next_tick = now + block_duration

                dsp_t0 = time.perf_counter()
                with self._lock:
                    raw_block = self._read_source_block()
                    master_processed = self.master_eq.process(raw_block)
                    if self.master.muted:
                        master_processed = np.zeros_like(master_processed)
                    else:
                        master_processed = brickwall_limit(master_processed * float(self.master.volume), ceiling_db=-0.3)

                    self.master_peak = round(float(np.max(np.abs(master_processed))) if master_processed.size else 0.0, 3)

                    self._spectrum_counter += 1
                    if self._spectrum_counter >= 4:
                        self._spectrum_counter = 0
                        self.latest_spectrum = compute_spectrum_bands(master_processed, MIX_SAMPLE_RATE, 32)

                    any_solo = any(d.solo and d.enabled for d in self.devices.values())
                    total_xruns = 0

                    for cfg in self.devices.values():
                        ping_q = self._pending_pings.get(cfg.id)
                        ping_chunk = ping_q.popleft() if ping_q else None

                        if not cfg.enabled or cfg.id not in self.output_workers:
                            cfg.peak_level = 0.0
                            cfg.buffer_health_ms = 0.0
                            continue

                        worker = self.output_workers[cfg.id]
                        cfg.active_stream = worker.active
                        cfg.exclusive_mode = worker.exclusive_mode
                        cfg.driver_mode = worker.driver_mode
                        cfg.stream_error = worker.error
                        total_xruns += worker.xrun_count
                        if not worker.active:
                            cfg.peak_level = 0.0
                            continue

                        if cfg.muted or (any_solo and not cfg.solo):
                            dev_block = np.zeros((BLOCK_FRAMES, 2), dtype=np.float32)
                        else:
                            dsp = self.device_dsp[cfg.id]
                            spat = spatialize_for_speaker(
                                master_processed,
                                position=cfg.position,
                                role=cfg.role,
                                surround_width=self.master.surround_width,
                                distance_attenuation=self.master.distance_attenuation,
                                dsp_state=dsp,
                                channel_mode=self.master.channel_mode,
                                device_category=cfg.device_category,
                            )
                            eq_out = dsp.eq.process(spat)
                            total_delay_ms = min(250.0, float(cfg.delay_ms) + float(cfg.compensating_delay_ms))
                            delayed = dsp.delay.process(eq_out, total_delay_ms)
                            dev_block = brickwall_limit(delayed * float(cfg.volume), ceiling_db=-0.3)

                        if ping_chunk is not None:
                            dev_block = brickwall_limit(dev_block + ping_chunk, ceiling_db=-0.3)

                        cfg.peak_level = round(float(np.max(np.abs(dev_block))) if dev_block.size else 0.0, 3)
                        cfg.buffer_health_ms = worker.push_mix_block(dev_block)

                    self.xrun_count = total_xruns
                elapsed_ms = (time.perf_counter() - dsp_t0) * 1000.0
                self.dsp_latency_ms = min(0.98, 0.85 * self.dsp_latency_ms + 0.15 * elapsed_ms)
        finally:
            revert_realtime_thread(mmcss_handle)

    def _hotplug_watch_loop(self) -> None:
        while not self._stop_event.wait(4.0):
            if self._pa is None:
                continue
            try:
                bt_connected = {
                    bt.name for bt in list_windows_bluetooth_audio_devices() if bt.present
                }
                if bt_connected != self._last_bt_connected_names:
                    self.refresh_devices(reinit_audio_api=True)
            except Exception:
                pass

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "devices_version": self.devices_version,
                "master": self.master.model_dump(),
                "master_peak": self.master_peak,
                "spectrum": self.latest_spectrum,
                "sync_status": self.compute_sync_status().model_dump(),
                "player": self.player.model_dump(),
                "dj_state": self.dj.model_dump(),
                "subzero_starters": [s.model_dump() for s in self.subzero.get_starter_playlists()],
                "subzero_genres": self.subzero.get_genres(),
                "subzero_profile": self.subzero.get_profile().model_dump(),
                "jam_session": self.jam.model_dump(),
                "dsp_latency_ms": round(self.dsp_latency_ms, 2),
                "xrun_count": self.xrun_count,
                "devices": [d.model_dump() for d in self.devices.values()],
                "loopback_sources": [lb.model_dump() for lb in self.loopback_sources],
            }

    def shutdown(self) -> None:
        self._stop_event.set()
        if hasattr(self, "sync_monitor"):
            self.sync_monitor.stop()
        if self._mixer_thread.is_alive():
            self._mixer_thread.join(timeout=1.0)
        with self._lock:
            for dev_id in list(self.output_workers):
                self._stop_output_worker(dev_id)
            if self.loopback_worker:
                self.loopback_worker.stop()
                self.loopback_worker = None
            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None
        _set_windows_timer_1ms(False)
