from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
import numpy as np
from scipy import signal

from .models import (
    ChannelOutputMode,
    DJTransitionMode,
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
    """Stateful 4th-order Butterworth low-pass filter."""

    def __init__(self, cutoff_hz: float, sample_rate: int = 48000) -> None:
        self.cutoff_hz = cutoff_hz
        self.sample_rate = sample_rate
        self._sos = signal.butter(4, cutoff_hz, btype="low", fs=sample_rate, output="sos")
        base_zi = signal.sosfilt_zi(self._sos)
        self._zi = np.repeat(base_zi[:, :, np.newaxis], 2, axis=2) * 0.0

    def process(self, block: np.ndarray) -> np.ndarray:
        if block.size == 0:
            return block
        out, self._zi = signal.sosfilt(self._sos, block, axis=0, zi=self._zi)
        return out.astype(np.float32, copy=False)


class HighPassFilter:
    """Stateful 4th-order Butterworth high-pass filter."""

    def __init__(self, cutoff_hz: float = 220.0, sample_rate: int = 48000) -> None:
        self.cutoff_hz = cutoff_hz
        self.sample_rate = sample_rate
        self._sos = signal.butter(4, cutoff_hz, btype="high", fs=sample_rate, output="sos")
        base_zi = signal.sosfilt_zi(self._sos)
        self._zi = np.repeat(base_zi[:, :, np.newaxis], 2, axis=2) * 0.0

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


class WindowedSincASRC:
    """8-tap Blackman-windowed Sinc Asynchronous Sample Rate Converter (ASRC) for stereo Float32 streams.

    Handles both fixed rate mismatches (e.g. 48.0 kHz -> 44.1 kHz earbuds) and continuous closed-loop
    micro-pitch/clock locking (±0.05%) with continuous inter-block history so boundaries never click.
    """

    _TAPS = 8
    _HALF = 3  # kernel offsets -3..+4
    _OFFSETS = np.arange(-3, 5, dtype=np.float64)

    def __init__(self) -> None:
        self._hist = np.zeros((7, 2), dtype=np.float32)
        self._phase = 3.0
        self._smooth_step: float | None = None

    def process(self, block: np.ndarray, src_rate: float, dst_rate: float) -> np.ndarray:
        n = int(block.shape[0])
        if n == 0:
            return block

        target_step = float(src_rate) / max(1.0, float(dst_rate))
        if self._smooth_step is None:
            self._smooth_step = target_step
        else:
            # Slew limit step transitions smoothly (~15ms time constant) so clock corrections never wobble
            self._smooth_step = 0.85 * self._smooth_step + 0.15 * target_step
        step = self._smooth_step

        if abs(step - 1.0) < 1e-7 and abs(self._phase - 3.0) < 1e-6:
            if n >= 7:
                self._hist[:] = block[-7:]
            else:
                self._hist[:] = np.vstack([self._hist, block])[-7:]
            self._phase = 3.0
            return block

        buf = np.vstack([self._hist, block])
        total_len = int(buf.shape[0])
        # Keep 4 samples lookahead headroom so every output frame has full [-3..+4] symmetric support
        max_pos = float(total_len - 4) - 1e-6
        if self._phase > max_pos:
            self._hist[:] = buf[-7:]
            self._phase -= float(n)
            return np.zeros((0, 2), dtype=np.float32)

        out_count = int(math.floor((max_pos - self._phase) / step)) + 1
        positions = self._phase + np.arange(out_count, dtype=np.float64) * step
        idx = np.floor(positions).astype(np.int64)
        frac = positions - idx

        # Distances from each tap [-3..+4] to fractional position; vectorized Blackman-windowed sinc
        dist = frac[:, np.newaxis] - self._OFFSETS[np.newaxis, :]
        # Normalized sinc: sin(pi * x) / (pi * x), handling x == 0 cleanly via np.sinc
        sinc_vals = np.sinc(dist)
        win_arg = (dist + 4.0) / 8.0
        blackman = np.where(
            (win_arg >= 0.0) & (win_arg <= 1.0),
            0.42 - 0.5 * np.cos(2.0 * math.pi * win_arg) + 0.08 * np.cos(4.0 * math.pi * win_arg),
            0.0,
        )
        weights = sinc_vals * blackman
        weight_sum = np.sum(weights, axis=1, keepdims=True)
        weights = np.divide(weights, np.maximum(weight_sum, 1e-9)).astype(np.float32)

        tap_indices = np.clip(idx[:, np.newaxis] + self._OFFSETS[np.newaxis, :].astype(np.int64), 0, total_len - 1)
        samples = buf[tap_indices]  # shape: (out_count, 8, 2)
        out = np.einsum("tkc,tk->tc", samples, weights).astype(np.float32, copy=False)

        next_pos = self._phase + out_count * step
        self._phase = next_pos - float(n)
        self._hist[:] = buf[-7:]
        return out

    def reset(self) -> None:
        self._hist.fill(0.0)
        self._phase = 3.0
        self._smooth_step = None


class CubicASRC:
    """Real-time 4-point Catmull-Rom Cubic Asynchronous Sample Rate Converter (48.0 kHz Float32).

    Locks 44.1 kHz / mismatched Bluetooth earbuds onto the unified 48.0 kHz Float32 clock
    with continuous inter-block history and micro-pitch phase tracking (±0.05%).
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


BRICKWALL_CEILING_LINEAR = float(10.0 ** (-0.3 / 20.0))  # -0.3 dBFS ≈ 0.96605


def brickwall_limit(block: np.ndarray, ceiling_db: float = -0.3) -> np.ndarray:
    """Zero-latency tanh soft-clipper & brickwall peak limiter capped at ceiling_db (-0.3 dBFS)."""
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


def soft_limit(block: np.ndarray, threshold: float = 0.88) -> np.ndarray:
    if block.size == 0:
        return block
    ceiling = BRICKWALL_CEILING_LINEAR
    if not np.isfinite(block).all():
        block = np.nan_to_num(block, nan=0.0, posinf=ceiling, neginf=-ceiling)
    peak = float(np.max(np.abs(block)))
    if peak <= threshold:
        return block
    above = np.abs(block) > threshold
    out = block.copy()
    sign = np.sign(out[above])
    excess = np.abs(out[above]) - threshold
    headroom = max(1e-4, ceiling - threshold)
    out[above] = sign * (threshold + headroom * np.tanh(excess / headroom))
    np.clip(out, -ceiling, ceiling, out=out)
    return out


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


def compute_spectrum_bands(block: np.ndarray, sample_rate: int = 48000, num_bands: int = 32) -> list[float]:
    if block.size == 0:
        return [0.0] * num_bands
    mono = np.mean(block, axis=1)
    n = len(mono)
    if n < 64:
        return [0.0] * num_bands
    windowed = mono * np.hanning(n)
    fft_mag = np.abs(np.fft.rfft(windowed)) / (n * 0.5)
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    edges = np.geomspace(30.0, min(18000.0, sample_rate * 0.48), num_bands + 1)
    bands: list[float] = []
    for i in range(num_bands):
        mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
        val = float(np.mean(fft_mag[mask])) if np.any(mask) else float(fft_mag[int(np.argmin(np.abs(freqs - edges[i])))])
        db = 20.0 * math.log10(max(val, 1e-6))
        bands.append(round(max(0.0, min(1.0, (db + 64.0) / 60.0)), 3))
    return bands


def analyze_bpm(pcm: np.ndarray, sample_rate: int = 48000) -> float:
    if pcm.size == 0 or pcm.shape[0] < sample_rate // 2:
        return 120.0
    max_samples = min(pcm.shape[0], sample_rate * 60)
    mono = np.mean(pcm[:max_samples], axis=1).astype(np.float32, copy=False)
    hop = max(1, sample_rate // 100)
    num_frames = len(mono) // hop
    if num_frames < 40:
        return 120.0
    trimmed = mono[: num_frames * hop].reshape(num_frames, hop)
    energy = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-9)
    onset = np.maximum(0.0, np.diff(energy, prepend=energy[0]))
    onset_mean = float(np.mean(onset))
    if onset_mean < 1e-6:
        return 120.0
    onset = onset - onset_mean
    env_rate = float(sample_rate) / float(hop)
    min_lag = max(1, int(round(env_rate * 60.0 / 200.0)))
    max_lag = min(num_frames // 2, int(round(env_rate * 60.0 / 60.0)))
    if max_lag <= min_lag:
        return 120.0
    best_lag = min_lag
    best_corr = -1e18
    for lag in range(min_lag, max_lag + 1):
        c = float(np.dot(onset[:-lag], onset[lag:]))
        if c > best_corr:
            best_corr = c
            best_lag = lag
    bpm = 60.0 * env_rate / float(best_lag)
    while bpm < 70.0:
        bpm *= 2.0
    while bpm > 180.0:
        bpm *= 0.5
    return round(max(60.0, min(200.0, bpm)), 1)


def compute_track_energy(pcm: np.ndarray, sample_rate: int = 48000) -> float:
    if pcm.size == 0:
        return 0.0
    tail_samples = min(pcm.shape[0], sample_rate * 30)
    tail = pcm[-tail_samples:]
    rms = float(np.sqrt(np.mean(tail * tail) + 1e-12))
    return round(max(0.0, min(1.0, (rms - 0.01) / 0.35)), 3)


def analyze_hot_patches(pcm: np.ndarray, sample_rate: int = 48000) -> dict[str, float]:
    """Identify optimal DJ drop-in and hot-outro cue timestamps on a background thread.

    - drop_in_sec: First strong transient/drop energy rise in the first 35% of track.
    - hot_outro_sec: Optimal outgoing crossfade start inside last 25% where energy eases cleanly.
    """
    duration = float(pcm.shape[0]) / float(max(1, sample_rate))
    if pcm.size == 0 or duration < 6.0:
        return {"drop_in_sec": 0.0, "hot_outro_sec": max(0.0, duration - 4.0)}

    mono = np.mean(pcm, axis=1).astype(np.float32, copy=False)
    win = max(1, sample_rate // 10)  # 100ms resolution
    num_bins = len(mono) // win
    if num_bins < 20:
        return {"drop_in_sec": 0.0, "hot_outro_sec": max(0.0, duration - 6.0)}

    rms = np.sqrt(np.mean(mono[: num_bins * win].reshape(num_bins, win) ** 2, axis=1) + 1e-9)

    # Scan first 35% (capped at 28s) for clean active beat entry
    intro_limit = min(int(num_bins * 0.35), 280)
    threshold = float(np.median(rms)) * 0.65
    active_bins = np.where(rms[:intro_limit] >= threshold)[0]
    drop_in_bin = int(active_bins[0]) if len(active_bins) else 0
    # Skip overly early sub-0.2s noise if main beat enters cleanly within 12s
    flux = np.diff(rms[:intro_limit], prepend=rms[0])
    if len(flux) > 10:
        strongest_drop = int(np.argmax(flux))
        if 5 <= strongest_drop <= 150 and rms[strongest_drop] > threshold:
            drop_in_bin = strongest_drop
    drop_in_sec = round(max(0.0, min(duration * 0.3, drop_in_bin * 0.1)), 2)

    # Scan last 25% (minimum 6s before end) for smooth energy dip / outro phrase
    outro_start = max(int(num_bins * 0.72), num_bins - 320)
    outro_end = max(outro_start + 1, num_bins - 60)
    if outro_end > outro_start:
        # Smooth energy dip where track releases tension
        local_min_rel = int(np.argmin(rms[outro_start:outro_end]))
        hot_outro_bin = outro_start + local_min_rel
    else:
        hot_outro_bin = max(0, num_bins - 80)

    hot_outro_sec = round(max(drop_in_sec + 4.0, min(duration - 4.0, hot_outro_bin * 0.1)), 2)
    return {"drop_in_sec": drop_in_sec, "hot_outro_sec": hot_outro_sec}


def tempo_stretch_block(block: np.ndarray, rate_factor: float) -> np.ndarray:
    if block.size == 0 or abs(rate_factor - 1.0) < 1e-4:
        return block
    clamped = max(0.94, min(1.06, float(rate_factor)))
    inv_ratio = 1.0 / clamped
    frac = Fraction(inv_ratio).limit_denominator(256)
    resampled = signal.resample_poly(block, frac.numerator, frac.denominator, axis=0)
    return resampled.astype(np.float32, copy=False)


def dj_crossfade_gains(progress: float, mode: DJTransitionMode) -> tuple[float, float, dict[str, float]]:
    """Pro-DJ S-curve & bass-swap EQ gains for seamless live-DJ phrasing."""
    p = max(0.0, min(1.0, float(progress)))
    # Smoothraised-cosine S-curve eases entry & exit cleanly
    s = 0.5 - 0.5 * math.cos(math.pi * p)

    if mode == DJTransitionMode.SMOOTH_BLEND:
        out_gain = math.cos(s * math.pi * 0.5)
        in_gain = math.sin(s * math.pi * 0.5)
        return out_gain, in_gain, {"out_bass": out_gain, "in_bass": in_gain, "out_hpf_mix": 0.0}

    if mode == DJTransitionMode.BASS_SWAP:
        # Crisp live-DJ 2-phase phrase:
        # 0.0..0.45: blend incoming highs slightly, tight bass swap centered around drop point 0.45
        # 0.45..1.0: swap low-end cleanly onto incoming beat and fade outgoing mids/highs
        if p < 0.45:
            t = p / 0.45
            out_bass = 1.0 - 0.85 * (0.5 - 0.5 * math.cos(math.pi * t))
            in_bass = 0.85 * (0.5 - 0.5 * math.cos(math.pi * t))
            out_gain = 1.0 - 0.10 * t
            in_gain = 0.45 + 0.35 * t
        else:
            t = (p - 0.45) / 0.55
            ease = 0.5 - 0.5 * math.cos(math.pi * t)
            out_bass = 0.15 * (1.0 - ease)
            in_bass = 0.85 + 0.15 * ease
            out_gain = 0.90 * (1.0 - ease)
            in_gain = 0.80 + 0.20 * ease
        return out_gain, in_gain, {
            "out_bass": out_bass,
            "in_bass": in_bass,
            "out_hpf_mix": 1.0 - out_bass,
        }

    # ECHO_OUT: progressive HPF sweep + exponential trail out while drop enters
    out_gain = (1.0 - s) ** 1.5
    in_gain = min(1.0, math.sin(s * math.pi * 0.5) * 1.08)
    return out_gain, in_gain, {
        "out_bass": max(0.0, 1.0 - p * 1.6),
        "in_bass": in_gain,
        "out_hpf_mix": min(1.0, p * 1.35),
    }
