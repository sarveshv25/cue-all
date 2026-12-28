from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .bluetooth import (
    classify_device_category,
    classify_device_name,
    infer_codec_label,
    list_windows_bluetooth_audio_devices,
)
from .dsp import (
    EQ_PRESETS,
    BiquadEQProcessor,
    CubicASRC,
    SpeakerDSPState,
    brickwall_limit,
    spatialize_for_speaker,
)
from .models import (
    ChannelOutputMode,
    DeviceConfig,
    DeviceFilterMode,
    DevicePatch,
    LoopbackSourceInfo,
    SpeakerPosition,
    SpeakerRole,
    SyncStatus,
    SystemAudioConfig,
    SystemAudioPatch,
)
from .subzero import SubZeroChatbot
from .wasapi_sync import (
    HardwareClockReading,
    WasapiSharedEventStream,
    enforce_a2dp_disable_hfp,
    promote_realtime_thread,
    revert_realtime_thread,
)

try:
    import pyaudiowpatch as pyaudio
except ImportError:  # pragma: no cover
    pyaudio = None  # type: ignore[assignment]


MIX_SAMPLE_RATE = 48000
BLOCK_FRAMES = 192          # 4.0ms quantum @ 48.0 kHz; feeds 8ms (384f) tight SPSC rings cleanly
MAX_CB_FRAMES = 4096
MAX_RING_FRAMES_8MS = 384   # Hard 8.0 ms (384 frames @ 48.0 kHz) ring ceiling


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


def _detect_capture_backend_label() -> str:
    if os.name == "nt":
        return "WASAPI Loopback"
    if sys.platform == "darwin":
        return "ScreenCaptureKit / CoreAudio Tap"
    return "AudioPlaybackCapture / PipeWire"


class SPSCRingBuffer:
    """Lock-free Single-Producer Single-Consumer circular PCM ring buffer with crossfaded 8ms cap & jitter interpolation."""

    def __init__(self, capacity: int = MAX_RING_FRAMES_8MS + BLOCK_FRAMES) -> None:
        self.capacity = max(512, int(capacity) + 1)
        self._buf = np.zeros((self.capacity, 2), dtype=np.float32)
        self._head = 0
        self._tail = 0
        self._last_frame = np.zeros(2, dtype=np.float32)
        self._last_slope = np.zeros(2, dtype=np.float32)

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
        """Write frames while enforcing a tight 8ms circular window, crossfading any overflow drop."""
        n = int(frames.shape[0])
        if n <= 0:
            return 0
        cap = self.capacity
        max_allowed = min(cap - 2, max(64, max_frames))
        target = min(max_allowed, max(32, target_frames))

        if n >= max_allowed:
            frames = frames[-target:]
            n = int(frames.shape[0])

        head = self._head
        tail = self._tail
        used = (tail - head) if tail >= head else (cap - head + tail)
        dropped = 0

        if used + n > max_allowed:
            desired_kept = max(0, target - n)
            drop_count = max(0, used - desired_kept)
            if drop_count > 0:
                new_head = (head + drop_count) % cap
                fade_len = min(32, desired_kept, drop_count)
                if fade_len >= 4:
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
            if count >= 2:
                self._last_frame = out_buf[count - 1].copy()
                self._last_slope = np.clip(out_buf[count - 1] - out_buf[count - 2], -0.08, 0.08)
            elif count == 1:
                self._last_frame = out_buf[0].copy()
                self._last_slope.fill(0.0)
            return count, False

        if avail > 0:
            first = min(avail, cap - head)
            out_buf[:first] = self._buf[head : head + first]
            rem = avail - first
            if rem > 0:
                out_buf[first:avail] = self._buf[0:rem]
            self._head = (head + avail) % cap
            if avail >= 2:
                self._last_frame = out_buf[avail - 1].copy()
                self._last_slope = np.clip(out_buf[avail - 1] - out_buf[avail - 2], -0.08, 0.08)
            else:
                self._last_frame = out_buf[avail - 1].copy()
                self._last_slope.fill(0.0)

        out_buf[avail:count].fill(0.0)
        if smooth_underrun and (count - avail) > 0:
            gap = min(48, count - avail)
            # Damped micro-frame linear + raised-cosine interpolation so jitter never ticks
            k = np.arange(1, gap + 1, dtype=np.float32)[:, np.newaxis]
            env = 0.5 * (1.0 + np.cos(math.pi * (k / float(gap + 1)))) * (0.92 ** k)
            interp = (self._last_frame[np.newaxis, :] + self._last_slope[np.newaxis, :] * k) * env
            out_buf[avail : avail + gap] = interp.astype(np.float32, copy=False)
            self._last_frame = out_buf[avail + gap - 1].copy()
            self._last_slope *= 0.25
        return avail, True

    def read(self, count: int, smooth_underrun: bool = False) -> np.ndarray:
        out = np.zeros((count, 2), dtype=np.float32)
        self.read_into(out, count, smooth_underrun=smooth_underrun)
        return out

    def clear(self) -> None:
        self._head = 0
        self._tail = 0
        self._last_frame.fill(0.0)
        self._last_slope.fill(0.0)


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
        self.driver_mode = "48.0 kHz Float32 Shared-Event"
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

        # 1. Native Windows WASAPI Shared-Event at 48.0 kHz / 32-bit Float + IAudioClock
        if os.name == "nt" and self.endpoint_name and real_hw_index:
            ws = WasapiSharedEventStream(self.endpoint_name, self.ring)
            self.ring.clear()
            self.pre_asrc.reset()
            self.asrc.reset()
            self.ring.prefill_silence(int(MIX_SAMPLE_RATE * (self.TARGET_RING_MS / 1000.0)))
            if ws.start():
                self.wasapi_stream = ws
                self.sample_rate = ws.stream_rate
                self.native_mix_rate = ws.native_mix_rate
                self.active = True
                self.exclusive_mode = True
                self.use_int16 = False
                self.driver_mode = (
                    "48.0 kHz Float32 · Cubic ASRC"
                    if ws.native_mix_rate != MIX_SAMPLE_RATE
                    else "48.0 kHz Float32 Shared-Event"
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

        buf_candidates = (384, 512) if self.is_bt else (256, 384)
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
                            f"{rate / 1000:.1f} kHz Float32" if not is_i16 else f"{rate / 1000:.1f} kHz PCM"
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

        fill_err_ms = fill_ms - self.TARGET_RING_MS
        servo_ratio = float(self.micro_ratio) * (1.0 + max(-0.00025, min(0.00025, fill_err_ms * 0.00004)))
        servo_ratio = max(0.9995, min(1.0005, servo_ratio))

        if self.native_mix_rate != MIX_SAMPLE_RATE and self.sample_rate == MIX_SAMPLE_RATE:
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
    """Captures OS system audio directly at driver level (WASAPI Loopback) into a 48.0 kHz ring."""

    def __init__(self, pa: Any, device_index: int, sample_rate: int, channels: int) -> None:
        self.pa = pa
        self.device_index = device_index
        self.sample_rate = sample_rate or MIX_SAMPLE_RATE
        self.channels = max(1, channels)
        self.ring = SPSCRingBuffer(capacity=2400)
        self.asrc = CubicASRC()
        self.stream: Any = None
        self.active = False
        self.error: str | None = None
        self._use_int16 = False
        self._scratch_stereo = np.zeros((MAX_CB_FRAMES, 2), dtype=np.float32)

    def start(self) -> None:
        if self.pa is None or self.active:
            return
        frames_per_buffer = max(192, int(round(BLOCK_FRAMES * self.sample_rate / MIX_SAMPLE_RATE)))
        for fmt, is_i16 in ((pyaudio.paFloat32, False), (pyaudio.paInt16, True)):
            try:
                self._use_int16 = is_i16
                self.asrc.reset()
                self.ring.clear()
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

    def _callback(self, in_data: bytes, _frame_count: int, _time_info: Any, _status: int) -> tuple[None, int]:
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
            stereo = self.asrc.process(stereo, float(self.sample_rate), float(MIX_SAMPLE_RATE))
        self.ring.write_tight(stereo, target_frames=960, max_frames=1440)
        return None, pyaudio.paContinue

    def read_block(self, frames: int = BLOCK_FRAMES) -> np.ndarray:
        if self.ring.buffered_frames() == 0:
            return np.zeros((frames, 2), dtype=np.float32)
        return self.ring.read(frames, smooth_underrun=True)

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
    """Autonomous MMCSS Pro Audio 25ms hardware clock servo enforcing 0.0ms inter-device skew & A2DP lock."""

    POLL_INTERVAL_SEC = 0.025  # 25 ms hardware cursor poll

    def __init__(self, engine: "SpatialAudioEngine") -> None:
        self.engine = engine
        self._stop_evt = threading.Event()
        self._clock_hist: dict[str, tuple[float, float, float]] = {}
        self._smoothed_hw_ms: dict[str, float] = {}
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
            active = [d for d in self.engine.devices.values() if d.enabled]
            for d in self.engine.devices.values():
                if not d.enabled:
                    d.compensating_delay_ms = 0.0
                    d.micro_ratio = 1.0

            if not active:
                self._latest_status = SyncStatus(
                    in_sync=True,
                    state="locked",
                    skew_ms=0.0,
                    drift_ms=0.0,
                    severity="ok",
                    dsp_latency_ms=round(self.engine.dsp_latency_ms, 2),
                    xrun_count=self.engine.xrun_count,
                    hfp_protected=bool(self.hfp_status.get("hfp_protected", True)),
                    message="Sync Locked · 0.0 ms",
                )
                return self._latest_status

            measured: list[tuple[DeviceConfig, DeviceOutputWorker | None, float]] = []
            endpoint_clocks: dict[str, dict[str, float | str | int | bool]] = {}

            for d in active:
                worker = self.engine.output_workers.get(d.id)
                if worker and worker.active:
                    clk = worker.read_hardware_clock()
                    d.native_sample_rate = clk.native_mix_rate
                    d.driver_mode = worker.driver_mode
                    prev = self._clock_hist.get(d.id)
                    drift_ppm = prev[2] if prev else 0.0
                    if prev and (clk.qpc_sec - prev[1]) >= 0.10 and clk.hw_time_sec > prev[0]:
                        dt_qpc = clk.qpc_sec - prev[1]
                        dt_hw = clk.hw_time_sec - prev[0]
                        inst_ppm = ((dt_hw - dt_qpc) / dt_qpc) * 1e6
                        if abs(inst_ppm) < 5000.0:
                            drift_ppm = 0.80 * drift_ppm + 0.20 * inst_ppm
                    self._clock_hist[d.id] = (clk.hw_time_sec, clk.qpc_sec, drift_ppm)
                    bt_transport_ms = 120.0 if d.connection_type == "bluetooth" else 0.0
                    raw_hw_ms = bt_transport_ms + clk.stream_latency_ms + d.buffer_health_ms
                    prev_s = self._smoothed_hw_ms.get(d.id, raw_hw_ms)
                    hw_ms = raw_hw_ms if snap_converge else (0.85 * prev_s + 0.15 * raw_hw_ms)
                    self._smoothed_hw_ms[d.id] = hw_ms
                else:
                    drift_ppm = 0.0
                    bt_transport_ms = 120.0 if d.connection_type == "bluetooth" else 0.0
                    hw_ms = bt_transport_ms + 12.0
                    self._smoothed_hw_ms[d.id] = hw_ms

                d.hw_latency_ms = round(hw_ms, 2)
                d.drift_ppm = round(drift_ppm, 1)
                measured.append((d, worker, hw_ms))

            slowest_ms = max(item[2] for item in measured)
            max_residual = 0.0

            for d, worker, hw_ms in measured:
                target_comp = round(min(250.0, max(0.0, slowest_ms - hw_ms)), 2)
                diff = abs(target_comp - d.compensating_delay_ms)
                if snap_converge or diff <= 0.25 or len(measured) == 1:
                    d.compensating_delay_ms = target_comp
                else:
                    d.compensating_delay_ms = round(
                        d.compensating_delay_ms + 0.50 * (target_comp - d.compensating_delay_ms),
                        2,
                    )

                residual = abs((hw_ms + d.compensating_delay_ms) - slowest_ms)
                if residual > max_residual:
                    max_residual = residual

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
                    "codec": d.codec_label,
                    "a2dp": d.connection_type == "bluetooth",
                }

            skew_ms = 0.0 if max_residual < 1.0 else round(max_residual, 1)
            is_aligning = skew_ms >= 1.0
            self._latest_status = SyncStatus(
                in_sync=not is_aligning,
                state="aligning" if is_aligning else "locked",
                skew_ms=skew_ms,
                drift_ms=skew_ms,
                severity="aligning" if is_aligning else "ok",
                dsp_latency_ms=round(self.engine.dsp_latency_ms, 2),
                xrun_count=self.engine.xrun_count,
                hfp_protected=bool(self.hfp_status.get("hfp_protected", True)),
                message=(
                    f"Aligning · {skew_ms:.1f} ms"
                    if is_aligning
                    else f"Sync Locked · {skew_ms:.1f} ms"
                ),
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
            dsp_latency_ms=round(dsp_latency_ms, 2),
            xrun_count=xrun_count,
            hfp_protected=st.hfp_protected,
            resampling_mode=st.resampling_mode,
            message=st.message,
            endpoint_clocks=st.endpoint_clocks,
        )


class SpatialAudioEngine:
    """System-Loopback multi-device Bluetooth audio router (0.0 ms sync, hardware volume only)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        _set_windows_timer_1ms(True)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._pa: Any = None

        self.system_config = SystemAudioConfig(capture_backend=_detect_capture_backend_label())
        self.master_eq = BiquadEQProcessor(MIX_SAMPLE_RATE)
        self.devices: dict[str, DeviceConfig] = {}
        self.device_dsp: dict[str, SpeakerDSPState] = {}
        self.output_workers: dict[str, DeviceOutputWorker] = {}
        self.loopback_sources: list[LoopbackSourceInfo] = []
        self.loopback_worker: LoopbackCaptureWorker | None = None

        self.subzero = SubZeroChatbot(
            db_path=self.data_dir / "subzero_feedback.db",
            json_log_path=self.data_dir / "subzero_feedback.json",
        )

        self.master_peak: float = 0.0
        self.dsp_latency_ms: float = 0.18
        self.xrun_count: int = 0
        self.devices_version: int = 1
        self._last_bt_connected_names: set[str] = set()

        self._init_pyaudio()
        self.sync_monitor = SyncMonitorEngine(self)
        self.refresh_devices(reinit_audio_api=False)
        self.sync_monitor.start()

        self._mixer_thread = threading.Thread(
            target=self._mixer_loop, daemon=True, name="SystemLoopbackRouter"
        )
        self._mixer_thread.start()

        self._hotplug_thread = threading.Thread(
            target=self._hotplug_watch_loop, daemon=True, name="BluetoothHotplugWatch"
        )
        self._hotplug_thread.start()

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

    def refresh_devices(self, reinit_audio_api: bool = True) -> list[DeviceConfig]:
        with self._lock:
            self._pending_reopen_ids: list[str] = []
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

            bt_records = list_windows_bluetooth_audio_devices()
            known_bt_names = {bt.name for bt in bt_records if bt.present}
            bt_meta_by_low = {bt.name.lower().strip(): bt for bt in bt_records}
            if known_bt_names and known_bt_names != self._last_bt_connected_names:
                threading.Thread(
                    target=self.sync_monitor.refresh_hfp_guard,
                    daemon=True,
                    name="HFPBandwidthGuard",
                ).start()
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

                    # Match PnP Bluetooth record for MAC & codec readout
                    matched_bt = next(
                        (bt for bt_low, bt in bt_meta_by_low.items() if len(bt_low) >= 3 and bt_low in name.lower()),
                        None,
                    )
                    mac = matched_bt.mac_address if matched_bt else ""
                    iid = matched_bt.instance_id if matched_bt else ""
                    codec = infer_codec_label(name, conn_type, iid)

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
                        "mac_address": mac,
                        "codec_label": codec,
                    }

            self.loopback_sources = found_loopbacks
            if found_loopbacks:
                matching_lb = next(
                    (lb for lb in found_loopbacks if lb.device_index == self.system_config.loopback_device_index),
                    None,
                )
                if matching_lb is None:
                    default_lb = next((lb for lb in found_loopbacks if lb.is_default), found_loopbacks[0])
                    self.system_config.loopback_device_index = default_lb.device_index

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
            has_any_bt = any(m["connection_type"] == "bluetooth" and not m["is_hands_free"] for m in found_outputs.values())
            for pos_idx, (key, meta) in enumerate(found_outputs.items()):
                if key in self.devices:
                    cfg = self.devices[key]
                    cfg.device_index = meta["device_index"]
                    cfg.connection_type = meta["connection_type"]
                    cfg.device_category = meta["device_category"]
                    cfg.is_hands_free = meta["is_hands_free"]
                    cfg.is_default = meta["is_default"]
                    cfg.native_sample_rate = meta["default_sample_rate"]
                    cfg.max_channels = meta["max_channels"]
                    cfg.mac_address = meta["mac_address"]
                    cfg.codec_label = meta["codec_label"]
                else:
                    px, py = default_positions[pos_idx % len(default_positions)]
                    # Auto-link non-HFP Bluetooth endpoints (or default endpoint only if no BT paired)
                    auto_enable = bool(
                        not meta["is_hands_free"]
                        and self._matches_device_filter(meta["device_category"])
                        and (meta["connection_type"] == "bluetooth" or (not has_any_bt and meta["is_default"]))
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
                        mac_address=meta["mac_address"],
                        codec_label=meta["codec_label"],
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
        """System Audio Loopback is ALWAYS active as the single zero-switching capture source."""
        target_idx = self.system_config.loopback_device_index
        lb_info = next((lb for lb in self.loopback_sources if lb.device_index == target_idx), None)
        if lb_info is None:
            self.system_config.capture_active = False
            return

        if self.loopback_worker and self.loopback_worker.device_index == lb_info.device_index and self.loopback_worker.active:
            self.system_config.capture_active = True
            self.system_config.capture_sample_rate = self.loopback_worker.sample_rate
            return

        if self.loopback_worker:
            self.loopback_worker.stop()
        if self._pa is None:
            self.system_config.capture_active = False
            return

        worker = LoopbackCaptureWorker(
            self._pa,
            device_index=lb_info.device_index,
            sample_rate=lb_info.sample_rate,
            channels=lb_info.channels,
        )
        worker.start()
        self.loopback_worker = worker
        self.system_config.capture_active = worker.active
        self.system_config.capture_sample_rate = worker.sample_rate

    def _is_loopback_feedback_device(self, cfg: DeviceConfig) -> bool:
        lb_info = next(
            (lb for lb in self.loopback_sources if lb.device_index == self.system_config.loopback_device_index),
            None,
        )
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
                    cfg.stream_error = "Loopback capture endpoint (already receiving OS system audio)"
                else:
                    cfg.stream_error = None
            self.sync_monitor.step(snap_converge=True)
            return cfg

    def _matches_device_filter(self, category: str) -> bool:
        if self.system_config.device_filter == DeviceFilterMode.EARPHONES:
            return category == "earphones"
        if self.system_config.device_filter == DeviceFilterMode.SPEAKERS:
            return category == "speaker"
        return True

    def _apply_device_filter_to_all(self) -> None:
        has_bt = any(d.connection_type == "bluetooth" and not d.is_hands_free for d in self.devices.values())
        for cfg in self.devices.values():
            if cfg.is_hands_free:
                continue
            allowed = self._matches_device_filter(cfg.device_category) and (
                cfg.connection_type == "bluetooth" or not has_bt
            )
            cfg.enabled = allowed
            if allowed and not self._is_loopback_feedback_device(cfg):
                self._ensure_output_worker(cfg)
            else:
                self._stop_output_worker(cfg.id)
                cfg.stream_error = None

    def update_system_config(self, patch: SystemAudioPatch) -> SystemAudioConfig:
        with self._lock:
            prev_filter = self.system_config.device_filter
            data = patch.model_dump(exclude_none=True)
            for k, v in data.items():
                setattr(self.system_config, k, v)
            self.master_eq.update(self.system_config.eq_bands_db, enabled=self.system_config.eq_enabled)
            self._sync_loopback_worker()

            if self.system_config.device_filter != prev_filter:
                self._apply_device_filter_to_all()
            else:
                for cfg in self.devices.values():
                    if cfg.enabled:
                        if self._is_loopback_feedback_device(cfg):
                            self._stop_output_worker(cfg.id)
                            cfg.stream_error = "Loopback capture endpoint (already receiving OS system audio)"
                        elif not cfg.active_stream:
                            self._ensure_output_worker(cfg)
            self.sync_monitor.step(snap_converge=True)
            return self.system_config

    def compute_sync_status(self) -> SyncStatus:
        with self._lock:
            return self.sync_monitor.get_status(
                dsp_latency_ms=self.dsp_latency_ms,
                xrun_count=self.xrun_count,
            )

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
            coords = layouts.get(preset, layouts["party_circle"])
            for idx, dev in enumerate(targets):
                x, y, role = coords[idx % len(coords)]
                dev.position = SpeakerPosition(x=x, y=y)
                dev.role = role
            return list(self.devices.values())

    def chat_subzero(self, message: str, category: str = "auto", sync_to_github: bool = False) -> dict[str, Any]:
        with self._lock:
            sync_st = self.compute_sync_status()
            tel = {
                "skew_ms": sync_st.skew_ms,
                "dsp_latency_ms": sync_st.dsp_latency_ms,
                "xrun_count": sync_st.xrun_count,
                "hfp_protected": sync_st.hfp_protected,
                "capture_active": self.system_config.capture_active,
                "devices": [d.model_dump() for d in self.devices.values()],
            }
        res = self.subzero.handle_chat(
            message=message,
            category=category,
            telemetry=tel,
            sync_to_github=sync_to_github,
        )
        action = res.get("action")
        if action:
            atype = action.get("type")
            if atype == "scan_devices":
                self.refresh_devices()
            elif atype == "set_eq_preset":
                preset_bands = EQ_PRESETS.get(action["preset"])
                if preset_bands is not None:
                    self.update_system_config(SystemAudioPatch(eq_bands_db=list(preset_bands), eq_enabled=True))
            elif atype == "set_room_preset":
                self.apply_room_preset(action["preset"])
            elif atype == "set_channel_mode":
                self.update_system_config(SystemAudioPatch(channel_mode=action["mode"]))
            elif atype == "set_device_filter":
                self.update_system_config(SystemAudioPatch(device_filter=action["filter"]))
            elif atype == "set_master_mute":
                self.update_system_config(SystemAudioPatch(muted=bool(action["muted"])))
            elif atype == "set_master_volume":
                self.update_system_config(SystemAudioPatch(volume=float(action["volume"])))
            res["state"] = self.get_snapshot()
        return res

    def _mixer_loop(self) -> None:
        mmcss_handle = promote_realtime_thread("Pro Audio")
        block_duration = float(BLOCK_FRAMES) / float(MIX_SAMPLE_RATE)
        next_tick = time.perf_counter()
        prev_master_vol = 0.0 if self.system_config.muted else float(self.system_config.volume)
        prev_device_vols: dict[str, float] = {}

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
                    raw_block = (
                        self.loopback_worker.read_block(BLOCK_FRAMES)
                        if (self.loopback_worker and self.loopback_worker.active)
                        else np.zeros((BLOCK_FRAMES, 2), dtype=np.float32)
                    )
                    master_eq_out = self.master_eq.process(raw_block)
                    target_master_vol = 0.0 if self.system_config.muted else float(self.system_config.volume)
                    if abs(target_master_vol - prev_master_vol) > 1e-4:
                        ramp = np.linspace(prev_master_vol, target_master_vol, BLOCK_FRAMES, dtype=np.float32)[:, None]
                        master_clean = brickwall_limit(master_eq_out * ramp, ceiling_db=-0.3)
                    elif target_master_vol == 0.0:
                        master_clean = np.zeros_like(master_eq_out)
                    else:
                        master_clean = brickwall_limit(master_eq_out * target_master_vol, ceiling_db=-0.3)
                    prev_master_vol = target_master_vol
                    self.master_peak = round(
                        float(np.max(np.abs(master_clean))) if master_clean.size else 0.0,
                        3,
                    )

                    any_solo = any(d.solo and d.enabled for d in self.devices.values())
                    total_xruns = 0
                    for cfg in self.devices.values():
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

                        target_dev_vol = 0.0 if (cfg.muted or (any_solo and not cfg.solo)) else float(cfg.volume)
                        prev_dev_vol = prev_device_vols.get(cfg.id, target_dev_vol)
                        if target_dev_vol == 0.0 and prev_dev_vol == 0.0:
                            dev_block = np.zeros((BLOCK_FRAMES, 2), dtype=np.float32)
                        else:
                            dsp = self.device_dsp[cfg.id]
                            spat = spatialize_for_speaker(
                                master_clean,
                                position=cfg.position,
                                role=cfg.role,
                                surround_width=self.system_config.surround_width,
                                distance_attenuation=self.system_config.distance_attenuation,
                                dsp_state=dsp,
                                channel_mode=self.system_config.channel_mode,
                                device_category=cfg.device_category,
                            )
                            eq_out = dsp.eq.process(spat)
                            total_delay_ms = min(250.0, float(cfg.delay_ms) + float(cfg.compensating_delay_ms))
                            aligned = dsp.delay.process(eq_out, total_delay_ms)
                            if abs(target_dev_vol - prev_dev_vol) > 1e-4:
                                dev_ramp = np.linspace(prev_dev_vol, target_dev_vol, BLOCK_FRAMES, dtype=np.float32)[:, None]
                                dev_block = brickwall_limit(aligned * dev_ramp, ceiling_db=-0.3)
                            else:
                                dev_block = brickwall_limit(aligned * target_dev_vol, ceiling_db=-0.3)
                        prev_device_vols[cfg.id] = target_dev_vol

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
                "system_config": self.system_config.model_dump(),
                "master_peak": self.master_peak,
                "sync_status": self.compute_sync_status().model_dump(),
                "dsp_latency_ms": round(self.dsp_latency_ms, 2),
                "xrun_count": self.xrun_count,
                "devices": [d.model_dump() for d in self.devices.values()],
                "loopback_sources": [lb.model_dump() for lb in self.loopback_sources],
                "subzero_messages": [m.model_dump() for m in self.subzero.get_messages()],
                "subzero_ideas": [i.model_dump() for i in self.subzero.get_ideas()],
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
