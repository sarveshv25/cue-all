from __future__ import annotations

import math
from pathlib import Path
import numpy as np

from app.audio_engine import MAX_RING_FRAMES_8MS, SPSCRingBuffer, SyncMonitorEngine
from app.dsp import (
    BRICKWALL_CEILING_LINEAR,
    BiquadEQProcessor,
    CubicASRC,
    DelayLine,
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
)
from app.models import ChannelOutputMode, DJTransitionMode, SpeakerPosition, SpeakerRole, SubZeroSignalRequest
from app.subzero import SubZeroEngine


def _sine_stereo(freq_l: float, freq_r: float, frames: int = 8192, sr: int = 48000) -> np.ndarray:
    t = np.arange(frames, dtype=np.float32) / float(sr)
    left = 0.5 * np.sin(2.0 * math.pi * freq_l * t)
    right = 0.5 * np.sin(2.0 * math.pi * freq_r * t)
    return np.stack([left, right], axis=1).astype(np.float32)


def test_biquad_eq_flat_bypass_and_boost_cut():
    sr = 48000
    eq = BiquadEQProcessor(sr)
    sig = _sine_stereo(62.0, 8000.0, frames=16384, sr=sr)

    flat_out = eq.process(sig)
    assert np.allclose(flat_out, sig)

    bands = [0.0] * 10
    bands[1] = 10.0
    bands[8] = -10.0
    eq.update(bands, enabled=True)

    out = eq.process(sig)
    steady = out[8192:]
    orig = sig[8192:]

    rms_low_in = float(np.sqrt(np.mean(orig[:, 0] ** 2)))
    rms_low_out = float(np.sqrt(np.mean(steady[:, 0] ** 2)))
    rms_hi_in = float(np.sqrt(np.mean(orig[:, 1] ** 2)))
    rms_hi_out = float(np.sqrt(np.mean(steady[:, 1] ** 2)))

    assert rms_low_out > rms_low_in * 2.0
    assert rms_hi_out < rms_hi_in * 0.5

    eq.update(bands, enabled=False)
    bypassed = eq.process(sig)
    assert np.allclose(bypassed, sig)


def test_spatial_panning_left_right_and_subwoofer():
    sr = 48000
    t = np.arange(4096, dtype=np.float32) / float(sr)
    left_only = np.stack([0.6 * np.sin(2 * math.pi * 440 * t), np.zeros_like(t)], axis=1)

    dsp_left = SpeakerDSPState.create(sr)
    dsp_right = SpeakerDSPState.create(sr)

    out_left_spk = spatialize_for_speaker(
        left_only,
        position=SpeakerPosition(x=-0.95, y=0.6),
        role=SpeakerRole.SPATIAL,
        surround_width=1.0,
        distance_attenuation=False,
        dsp_state=dsp_left,
    )
    out_right_spk = spatialize_for_speaker(
        left_only,
        position=SpeakerPosition(x=0.95, y=0.6),
        role=SpeakerRole.SPATIAL,
        surround_width=1.0,
        distance_attenuation=False,
        dsp_state=dsp_right,
    )

    rms_left_spk = float(np.sqrt(np.mean(out_left_spk ** 2)))
    rms_right_spk = float(np.sqrt(np.mean(out_right_spk ** 2)))
    assert rms_left_spk > rms_right_spk * 2.0

    dsp_sub = SpeakerDSPState.create(sr)
    low_sig = _sine_stereo(60.0, 60.0, frames=8192, sr=sr)
    high_sig = _sine_stereo(2000.0, 2000.0, frames=8192, sr=sr)

    sub_low = spatialize_for_speaker(low_sig, SpeakerPosition(x=0, y=0.5), SpeakerRole.SUBWOOFER, 1.0, False, dsp_sub)
    sub_high = spatialize_for_speaker(high_sig, SpeakerPosition(x=0, y=0.5), SpeakerRole.SUBWOOFER, 1.0, False, dsp_sub)

    assert float(np.sqrt(np.mean(sub_low[4096:] ** 2))) > 0.25
    assert float(np.sqrt(np.mean(sub_high[4096:] ** 2))) < 0.02


def test_distance_attenuation():
    sr = 48000
    sig = _sine_stereo(330.0, 330.0, frames=2048, sr=sr)
    near_out = spatialize_for_speaker(
        sig, SpeakerPosition(x=0.3, y=0.3), SpeakerRole.SPATIAL, 1.0, True, SpeakerDSPState.create(sr)
    )
    far_out = spatialize_for_speaker(
        sig, SpeakerPosition(x=0.9, y=0.9), SpeakerRole.SPATIAL, 1.0, True, SpeakerDSPState.create(sr)
    )
    assert float(np.sqrt(np.mean(near_out ** 2))) > float(np.sqrt(np.mean(far_out ** 2)))


def test_delay_line_impulse():
    sr = 48000
    delay = DelayLine(sample_rate=sr)
    block = np.zeros((1024, 2), dtype=np.float32)
    block[0, :] = 1.0

    out = delay.process(block, delay_ms=10.0)
    peak_idx = int(np.argmax(out[:, 0]))
    assert peak_idx == 480


def test_soft_limit_and_spectrum():
    hot = np.full((512, 2), 2.5, dtype=np.float32)
    limited = soft_limit(hot)
    assert float(np.max(np.abs(limited))) <= 1.0

    tone = _sine_stereo(1000.0, 1000.0, frames=1024, sr=48000)
    bands = compute_spectrum_bands(tone, sample_rate=48000, num_bands=32)
    assert len(bands) == 32
    assert all(0.0 <= b <= 1.0 for b in bands)
    assert max(bands) > 0.5


def test_mono_and_smart_auto_channel_modes():
    sr = 48000
    sig = _sine_stereo(440.0, 1200.0, frames=2048, sr=sr)

    mono_out = spatialize_for_speaker(
        sig,
        SpeakerPosition(x=0.0, y=0.7),
        SpeakerRole.STEREO,
        1.0,
        False,
        SpeakerDSPState.create(sr),
        channel_mode=ChannelOutputMode.MONO,
        device_category="earphones",
    )
    assert np.allclose(mono_out[:, 0], mono_out[:, 1])

    earphone_out = spatialize_for_speaker(
        sig,
        SpeakerPosition(x=0.0, y=0.7),
        SpeakerRole.STEREO,
        1.0,
        False,
        SpeakerDSPState.create(sr),
        channel_mode=ChannelOutputMode.AUTO,
        device_category="earphones",
    )
    assert not np.allclose(earphone_out[:, 0], earphone_out[:, 1])

    speaker_out = spatialize_for_speaker(
        sig,
        SpeakerPosition(x=0.0, y=0.7),
        SpeakerRole.STEREO,
        1.0,
        False,
        SpeakerDSPState.create(sr),
        channel_mode=ChannelOutputMode.AUTO,
        device_category="speaker",
    )
    assert np.allclose(speaker_out[:, 0], speaker_out[:, 1])


def test_spsc_lockfree_ring_buffer():
    ring = SPSCRingBuffer(capacity=1024)
    in_data = np.ones((256, 2), dtype=np.float32) * 0.5
    ring.write(in_data)
    assert ring.buffered_frames() == 256

    out = np.zeros((128, 2), dtype=np.float32)
    read_n, underrun = ring.read_into(out, 128)
    assert read_n == 128
    assert underrun is False
    assert np.allclose(out, 0.5)
    assert ring.buffered_frames() == 128

    out2 = np.zeros((256, 2), dtype=np.float32)
    read_n2, underrun2 = ring.read_into(out2, 256)
    assert read_n2 == 128
    assert underrun2 is True
    assert np.allclose(out2[:128], 0.5)
    assert np.allclose(out2[128:], 0.0)


def test_bpm_energy_and_hot_patches():
    sr = 48000
    dur = 12.0
    t = np.arange(int(sr * dur), dtype=np.float32) / float(sr)
    # Soft intro 0..2s, big drop at 2.0s, outro taper at 10s..12s
    env = np.where(t < 2.0, 0.08, np.where(t > 10.0, 0.15, 0.85))
    pulse = env * np.exp(-np.mod(t, 0.5) * 18.0) * np.sin(2.0 * math.pi * 100.0 * t)
    stereo = np.stack([pulse, pulse], axis=1).astype(np.float32)

    bpm = analyze_bpm(stereo, sr)
    assert 115.0 <= bpm <= 125.0

    energy = compute_track_energy(stereo, sr)
    assert 0.0 < energy <= 1.0

    patches = analyze_hot_patches(stereo, sr)
    assert 0.0 <= patches["drop_in_sec"] <= 4.0
    assert patches["hot_outro_sec"] > patches["drop_in_sec"]


def test_dj_crossfade_gains():
    out_g, in_g, eq_d = dj_crossfade_gains(0.25, DJTransitionMode.BASS_SWAP)
    assert eq_d["in_bass"] > 0.2
    assert eq_d["out_bass"] < 0.8
    assert out_g > 0.7

    out_g2, in_g2, _ = dj_crossfade_gains(0.5, DJTransitionMode.SMOOTH_BLEND)
    assert abs(out_g2 ** 2 + in_g2 ** 2 - 1.0) < 1e-5

    out_g3, in_g3, eq_d3 = dj_crossfade_gains(0.9, DJTransitionMode.ECHO_OUT)
    assert out_g3 < 0.1
    assert in_g3 > 0.9
    assert eq_d3["out_hpf_mix"] == 1.0


def test_subzero_taste_learning_and_scoring(tmp_path: Path):
    sz = SubZeroEngine(db_path=tmp_path / "taste.db")
    sz.record_signal(SubZeroSignalRequest(title="Banger", genre="edm", bpm=128.0, energy=0.88, event="like"))
    sz.record_signal(SubZeroSignalRequest(title="Boring", genre="chill", bpm=90.0, listen_sec=6.0, event="skip"))

    cands = [
        {"title": "Suppressed Chill", "genre": "chill", "bpm": 90.0, "energy": 0.4},
        {"title": "EDM Match", "genre": "edm", "bpm": 126.0, "energy": 0.85},
        {"title": "Off Tempo Pop", "genre": "pop", "bpm": 100.0, "energy": 0.6},
    ]
    ranked = sz.score_and_filter_candidates(cands, seed_bpm=128.0, seed_energy=0.88)
    assert all(c["title"] != "Suppressed Chill" for c in ranked)
    assert ranked[0]["title"] == "EDM Match"


def test_windowed_sinc_asrc_and_brickwall_limiter():
    asrc = WindowedSincASRC()
    sig = _sine_stereo(1000.0, 1000.0, frames=512, sr=48000)
    out_44k = asrc.process(sig[:256], 48000.0, 44100.0)
    out_44k_next = asrc.process(sig[256:], 48000.0, 44100.0)
    joined = np.vstack([out_44k, out_44k_next])
    assert joined.shape[0] > 400
    assert np.isfinite(joined).all()

    # Micro-pitch ratio lock (±0.05%) stays artifact-free
    asrc.reset()
    micro = asrc.process(sig, 48000.0 * 1.0005, 48000.0)
    assert micro.shape[0] > 500
    assert np.isfinite(micro).all()

    hot = np.full((256, 2), 3.2, dtype=np.float32)
    limited = brickwall_limit(hot, ceiling_db=-0.3)
    assert float(np.max(np.abs(limited))) <= BRICKWALL_CEILING_LINEAR + 1e-6

    # Real-time 4-point Catmull-Rom Cubic ASRC across 48.0 kHz <-> 44.1 kHz
    cubic = CubicASRC()
    c1 = cubic.process(sig[:256], 48000.0, 44100.0)
    c2 = cubic.process(sig[256:], 48000.0, 44100.0)
    assert np.vstack([c1, c2]).shape[0] > 420
    assert np.isfinite(c1).all() and np.isfinite(c2).all()


def test_tight_ring_buffer_crossfade_cap():
    assert MAX_RING_FRAMES_8MS == 384
    assert SyncMonitorEngine.POLL_INTERVAL_SEC == 0.025
    ring = SPSCRingBuffer(capacity=1024)
    # Simulate rapid burst traffic capped strictly at 8.0 ms (384 frames)
    chunk = _sine_stereo(440.0, 440.0, frames=192, sr=48000)
    for _ in range(25):
        ring.write_tight(chunk, target_frames=288, max_frames=384)
    assert ring.buffered_frames() <= 384
    drained = ring.read(256)
    assert np.isfinite(drained).all()
