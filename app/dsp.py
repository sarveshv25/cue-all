from __future__ import annotations

import math
from dataclasses import dataclass
import numpy as np
from scipy import signal

from .models import (
    ChannelOutputMode,
    EQ_BAND_FREQUENCIES,
    SpeakerPosition,
    SpeakerRole,
)


EQ_PRESETS: dict[str, list[float]] = {
    "flat": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "bass_boost": [6.5, 5.5, 4.0, 2.0, 0.5, 0.0, 0.0, 0.5, 1.0, 1.5],
    "vocal_clarity": [-2.5, -1.5, -0.5, 1.0, 3.0, 4.5, 4.0, 2.5, 1.0, 0.0],
    "surround_theater": [4.0, 3.0, 1.5, 0.0, -1.0, 0.5, 2.0, 3.5, 3.0, 2.0],
    "electronic": [5.0, 4.0, 1.5, -0.5, -1.5, 0.5, 2.5, 4.0, 4.5, 4.0],
    "acoustic": [2.0, 1.5, 1.0, 0.5, 1.5, 2.0, 2.5, 2.0, 1.5, 1.0],
    "night_mode": [-4.0, -3.0, -1.0, 1.5, 2.5, 2.5, 1.5, 0.0, -2.0, -3.5],
}


ROLE_CANONICAL_POSITIONS: dict[SpeakerRole, tuple[float, float]] = {
    SpeakerRole.FRONT_LEFT: (-0.65, 0.72),
    SpeakerRole.FRONT_RIGHT: (0.65, 0.72),
    SpeakerRole.CENTER: (0.0, 0.82),
    SpeakerRole.SURROUND_LEFT: (-0.82, -0.42),
    SpeakerRole.SURROUND_RIGHT: (0.82, -0.42),
    SpeakerRole.SUBWOOFER: (0.0, 0.55),
}

BRICKWALL_CEILING_LINEAR = float(10.0 ** (-0.3 / 20.0))  # -0.3 dBFS ≈ 0.96605


def _design_peaking_biquad(freq: float, gain_db: float, sample_rate: int, q: float = 1.414) -> np.ndarray:
    """Return a single SOS row [b0, b1, b2, a0, a1, a2] for a peaking EQ filter."""
    if abs(gain_db) < 0.01 or freq >= sample_rate * 0.49:
        return np.array([1.0, 0.0, 0.0, 1.0, 0.0, 0.0], dtype=np.float64)

    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * freq / sample_rate
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * q)

    b0 = 1.0 + alpha * a
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a

    return np.array([b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0], dtype=np.float64)


def _design_shelf_biquad(
    freq: float, gain_db: float, sample_rate: int, kind: str, slope: float = 0.9
) -> np.ndarray:
    """Return a single SOS row for a low-shelf or high-shelf filter."""
    if abs(gain_db) < 0.01 or freq >= sample_rate * 0.49:
        return np.array([1.0, 0.0, 0.0, 1.0, 0.0, 0.0], dtype=np.float64)

    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * freq / sample_rate
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = (sin_w0 / 2.0) * math.sqrt((a + 1.0 / a) * (1.0 / slope - 1.0) + 2.0)
    two_sqrt_a_alpha = 2.0 * math.sqrt(a) * alpha

    if kind == "low":
        b0 = a * ((a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
        b1 = 2.0 * a * ((a - 1.0) - (a + 1.0) * cos_w0)
        b2 = a * ((a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
        a0 = (a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha
        a1 = -2.0 * ((a - 1.0) + (a + 1.0) * cos_w0)
        a2 = (a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha
    else:
        b0 = a * ((a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
        b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cos_w0)
        b2 = a * ((a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
        a0 = (a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha
        a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cos_w0)
        a2 = (a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha

    return np.array([b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0], dtype=np.float64)


class BiquadEQProcessor:
    """Stateful 10-band stereo biquad cascade EQ processor."""

    def __init__(self, sample_rate: int = 48000) -> None:
        self.sample_rate = sample_rate
        self.gains_db: list[float] = [0.0] * len(EQ_BAND_FREQUENCIES)
        self.enabled: bool = True
        self._sos: np.ndarray | None = None
        self._zi: np.ndarray | None = None
        self._rebuild_filters(reset_state=True)

    def update(self, gains_db: list[float], enabled: bool = True, sample_rate: int | None = None) -> None:
        sr_changed = sample_rate is not None and sample_rate != self.sample_rate
        if sr_changed and sample_rate is not None:
            self.sample_rate = sample_rate

        clipped = [max(-12.0, min(12.0, float(g))) for g in gains_db[: len(EQ_BAND_FREQUENCIES)]]
        while len(clipped) < len(EQ_BAND_FREQUENCIES):
            clipped.append(0.0)

        if sr_changed or clipped != self.gains_db or enabled != self.enabled:
            self.gains_db = clipped
            self.enabled = enabled
            self._rebuild_filters(reset_state=sr_changed)

    def _rebuild_filters(self, reset_state: bool = False) -> None:
        if not self.enabled or all(abs(g) < 0.05 for g in self.gains_db):
            self._sos = None
            if reset_state:
                self._zi = None
            return

        rows = []
        for idx, (freq, gain_db) in enumerate(zip(EQ_BAND_FREQUENCIES, self.gains_db)):
            if abs(gain_db) < 0.05:
                continue
            if idx == 0:
                rows.append(_design_shelf_biquad(freq, gain_db, self.sample_rate, "low"))
            elif idx == len(EQ_BAND_FREQUENCIES) - 1:
                rows.append(_design_shelf_biquad(freq, gain_db, self.sample_rate, "high"))
            else:
                rows.append(_design_peaking_biquad(freq, gain_db, self.sample_rate, q=1.414))

        if not rows:
            self._sos = None
            return

        new_sos = np.vstack(rows)
        if reset_state or self._zi is None or self._zi.shape[0] != new_sos.shape[0]:
            base_zi = signal.sosfilt_zi(new_sos)
            self._zi = np.repeat(base_zi[:, :, np.newaxis], 2, axis=2) * 0.0
        self._sos = new_sos

    def process(self, block: np.ndarray) -> np.ndarray:
        if self._sos is None or block.size == 0:
            return block
        out, self._zi = signal.sosfilt(self._sos, block, axis=0, zi=self._zi)
        return out.astype(np.float32, copy=False)


class LowPassFilter:
    """Single clean Butterworth LPF used strictly for rear spatial warmth & LFE subwoofer role."""

    def __init__(self, cutoff_hz: float = 220.0, sample_rate: int = 48000) -> None:
        nyq = 0.5 * sample_rate
        norm = min(0.95, max(0.01, cutoff_hz / nyq))
        self._sos = signal.butter(4, norm, btype="lowpass", output="sos")
        self._zi = np.zeros((self._sos.shape[0], 2, 2), dtype=np.float64)

    def process(self, block: np.ndarray) -> np.ndarray:
        if block.size == 0:
            return block
        out, self._zi = signal.sosfilt(self._sos, block, axis=0, zi=self._zi)
        return out.astype(np.float32, copy=False)


class DelayLine:
    """Stateful stereo audio delay line with sub-millisecond fractional interpolation & glitch-free slewing."""

    def __init__(self, sample_rate: int = 48000, max_delay_ms: float = 600.0) -> None:
        self.sample_rate = sample_rate
        self.max_samples = max(1, int(sample_rate * max_delay_ms / 1000.0) + 4096)
        self._buffer = np.zeros((self.max_samples, 2), dtype=np.float32)
        self._write_pos = 0
        self._current_delay_samples: float | None = None

    def process(self, block: np.ndarray, delay_ms: float) -> np.ndarray:
        n = block.shape[0]
        if n == 0:
            return block

        target_delay = min(
            float(self.max_samples - n - 2),
            max(0.0, float(delay_ms) * float(self.sample_rate) / 1000.0),
        )
        if self._current_delay_samples is None:
            self._current_delay_samples = target_delay

        prev_delay = self._current_delay_samples
        if target_delay <= 0.01 and prev_delay <= 0.01:
            self._current_delay_samples = 0.0
            return block

        write_indices = (self._write_pos + np.arange(n)) % self.max_samples
        self._buffer[write_indices] = block

        if abs(target_delay - prev_delay) < 1e-4 and abs(target_delay - round(target_delay)) < 1e-4:
            delay_int = int(round(target_delay))
            read_start = (self._write_pos - delay_int) % self.max_samples
            read_indices = (read_start + np.arange(n)) % self.max_samples
            out = self._buffer[read_indices].copy()
        else:
            delay_ramp = np.linspace(prev_delay, target_delay, n, dtype=np.float64)
            read_pos = (self._write_pos + np.arange(n, dtype=np.float64) - delay_ramp) % self.max_samples
            idx0 = np.floor(read_pos).astype(np.int64) % self.max_samples
            idx1 = (idx0 + 1) % self.max_samples
            frac = (read_pos - np.floor(read_pos)).astype(np.float32)[:, np.newaxis]
            out = self._buffer[idx0] * (1.0 - frac) + self._buffer[idx1] * frac

        self._current_delay_samples = target_delay
        self._write_pos = (self._write_pos + n) % self.max_samples
        return out.astype(np.float32, copy=False)


@dataclass
class SpeakerDSPState:
    eq: BiquadEQProcessor
    delay: DelayLine
    sub_lpf: LowPassFilter
    rear_lpf: LowPassFilter

    @classmethod
    def create(cls, sample_rate: int = 48000) -> "SpeakerDSPState":
        return cls(
            eq=BiquadEQProcessor(sample_rate),
            delay=DelayLine(sample_rate),
            sub_lpf=LowPassFilter(120.0, sample_rate),
            rear_lpf=LowPassFilter(6500.0, sample_rate),
        )


class CubicASRC:
    """Real-time 4-point Catmull-Rom Cubic Asynchronous Sample Rate Converter (48.0 kHz / Float32).

    Locks 44.1 kHz / 48.0 kHz Bluetooth headsets onto the unified 48.0 kHz clock with
    continuous inter-block history and smooth ±0.05% micro-pitch phase tracking.
    """

    def __init__(self) -> None:
        self._hist = np.zeros((3, 2), dtype=np.float32)
        self._phase = 1.0
        self._smooth_step: float | None = None

    def process(self, block: np.ndarray, src_rate: float, dst_rate: float) -> np.ndarray:
        n = int(block.shape[0])
        if n == 0:
            return block

        target_step = float(src_rate) / max(1.0, float(dst_rate))
        if self._smooth_step is None:
            self._smooth_step = target_step
        else:
            self._smooth_step = 0.85 * self._smooth_step + 0.15 * target_step
        step = self._smooth_step

        if abs(step - 1.0) < 1e-7 and abs(self._phase - 1.0) < 1e-6:
            self._hist[:] = block[-3:] if n >= 3 else np.vstack([self._hist, block])[-3:]
            self._phase = 1.0
            return block

        buf = np.vstack([self._hist, block])
        total_len = int(buf.shape[0])
        max_pos = float(total_len - 2) - 1e-6
        if self._phase > max_pos:
            self._hist[:] = buf[-3:]
            self._phase -= float(n)
            return np.zeros((0, 2), dtype=np.float32)

        out_count = int(math.floor((max_pos - self._phase) / step)) + 1
        positions = self._phase + np.arange(out_count, dtype=np.float64) * step
        idx = np.floor(positions).astype(np.int64)
        t = (positions - idx).astype(np.float32)[:, np.newaxis]

        ym1 = buf[np.clip(idx - 1, 0, total_len - 1)]
        y0 = buf[idx]
        y1 = buf[np.clip(idx + 1, 0, total_len - 1)]
        y2 = buf[np.clip(idx + 2, 0, total_len - 1)]

        a0 = -0.5 * ym1 + 1.5 * y0 - 1.5 * y1 + 0.5 * y2
        a1 = ym1 - 2.5 * y0 + 2.0 * y1 - 0.5 * y2
        a2 = -0.5 * ym1 + 0.5 * y1
        a3 = y0
        out = (((a0 * t + a1) * t + a2) * t + a3).astype(np.float32, copy=False)

        next_pos = self._phase + out_count * step
        self._phase = next_pos - float(n)
        self._hist[:] = buf[-3:]
        return out

    def reset(self) -> None:
        self._hist.fill(0.0)
        self._phase = 1.0
        self._smooth_step = None


def brickwall_limit(block: np.ndarray, ceiling_db: float = -0.3) -> np.ndarray:
    """Zero-latency tanh soft-clipper & brickwall peak limiter capped strictly at -0.3 dBFS."""
    if block.size == 0:
        return block
    ceiling = float(10.0 ** (ceiling_db / 20.0))
    threshold = ceiling * 0.85
    if not np.isfinite(block).all():
        block = np.nan_to_num(block, nan=0.0, posinf=ceiling, neginf=-ceiling)
    peak = float(np.max(np.abs(block)))
    if peak <= threshold:
        return block
    abs_x = np.abs(block)
    above = abs_x > threshold
    out = block.copy()
    headroom = max(1e-4, ceiling - threshold)
    excess = abs_x[above] - threshold
    out[above] = np.sign(out[above]) * (threshold + headroom * np.tanh(excess / headroom))
    np.clip(out, -ceiling, ceiling, out=out)
    return out.astype(np.float32, copy=False)


def spatialize_for_speaker(
    stereo_block: np.ndarray,
    position: SpeakerPosition,
    role: SpeakerRole,
    surround_width: float,
    distance_attenuation: bool,
    dsp_state: SpeakerDSPState,
    channel_mode: ChannelOutputMode = ChannelOutputMode.STEREO,
    device_category: str = "speaker",
) -> np.ndarray:
    if stereo_block.size == 0:
        return stereo_block

    use_mono = channel_mode == ChannelOutputMode.MONO or (
        channel_mode == ChannelOutputMode.AUTO and device_category == "speaker"
    )

    if role == SpeakerRole.STEREO:
        if use_mono:
            mono = 0.5 * (stereo_block[:, 0] + stereo_block[:, 1])
            return np.stack([mono, mono], axis=1).astype(np.float32, copy=False)
        return stereo_block

    left = stereo_block[:, 0]
    right = stereo_block[:, 1]
    mid = 0.5 * (left + right)
    side = 0.5 * (left - right)

    if role == SpeakerRole.SUBWOOFER:
        mono_sub = np.stack([mid, mid], axis=1)
        return dsp_state.sub_lpf.process(mono_sub) * 1.15

    if role == SpeakerRole.CENTER:
        center_sig = mid * 0.88 + 0.12 * left * 0.5 + 0.12 * right * 0.5
        return np.stack([center_sig, center_sig], axis=1)

    if role in ROLE_CANONICAL_POSITIONS:
        x, y = ROLE_CANONICAL_POSITIONS[role]
    else:
        x, y = position.x, position.y

    dist = math.hypot(x, y)
    pan = max(-1.0, min(1.0, x))
    front_back = max(-1.0, min(1.0, y))

    angle = (pan + 1.0) * (math.pi / 4.0)
    w_left = math.cos(angle)
    w_right = math.sin(angle)

    rearness = max(0.0, -front_back)
    frontness = 1.0 - 0.65 * rearness
    directional = (w_left * left + w_right * right) * frontness

    side_sign = -1.0 if pan < 0 else 1.0
    surround_component = side_sign * side * surround_width * (0.25 + 0.95 * rearness + 0.25 * abs(pan))

    center_closeness = max(0.0, 1.0 - abs(x) * 2.5) * max(0.0, front_back)
    if center_closeness > 0.35:
        out_l = center_closeness * left + (1.0 - center_closeness) * (directional + surround_component)
        out_r = center_closeness * right + (1.0 - center_closeness) * (directional - 0.25 * surround_component)
        out = np.stack([out_l, out_r], axis=1)
    else:
        out = np.stack([directional + surround_component, directional + surround_component * 0.85], axis=1)

    if rearness > 0.25:
        warm = dsp_state.rear_lpf.process(out)
        out = (1.0 - 0.45 * rearness) * out + (0.45 * rearness) * warm

    if distance_attenuation:
        atten = 1.0 / (1.0 + 0.45 * max(0.0, dist - 0.45))
        out = out * atten

    if use_mono:
        mono = 0.5 * (out[:, 0] + out[:, 1])
        return np.stack([mono, mono], axis=1).astype(np.float32, copy=False)

    return out.astype(np.float32, copy=False)
