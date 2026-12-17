from __future__ import annotations

import json
import math
from pathlib import Path
import numpy as np

from app.audio_engine import MAX_RING_FRAMES_8MS, SPSCRingBuffer, SyncMonitorEngine
from app.dsp import (
    BRICKWALL_CEILING_LINEAR,
    CubicASRC,
    DelayLine,
    SpeakerDSPState,
    brickwall_limit,
    spatialize_for_speaker,
)
from app.models import ChannelOutputMode, SpeakerPosition, SpeakerRole
from app.subzero import SubZeroChatbot


def _sine_stereo(freq_l: float, freq_r: float, frames: int = 8192, sr: int = 48000) -> np.ndarray:
    t = np.arange(frames, dtype=np.float32) / float(sr)
    left = 0.5 * np.sin(2.0 * math.pi * freq_l * t)
    right = 0.5 * np.sin(2.0 * math.pi * freq_r * t)
    return np.stack([left, right], axis=1).astype(np.float32)


def test_spatial_panning_left_right_and_subwoofer():
    sr = 48000
    t = np.arange(4096, dtype=np.float32) / float(sr)
    left_only = np.stack([0.6 * np.sin(2 * math.pi * 440 * t), np.zeros_like(t)], axis=1)

    out_left_spk = spatialize_for_speaker(
        left_only,
        position=SpeakerPosition(x=-0.95, y=0.6),
        role=SpeakerRole.SPATIAL,
        surround_width=1.0,
        distance_attenuation=False,
        dsp_state=SpeakerDSPState.create(sr),
    )
    out_right_spk = spatialize_for_speaker(
        left_only,
        position=SpeakerPosition(x=0.95, y=0.6),
        role=SpeakerRole.SPATIAL,
        surround_width=1.0,
        distance_attenuation=False,
        dsp_state=SpeakerDSPState.create(sr),
    )

    assert float(np.sqrt(np.mean(out_left_spk ** 2))) > float(np.sqrt(np.mean(out_right_spk ** 2))) * 2.0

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


def test_cubic_asrc_and_brickwall_limiter():
    cubic = CubicASRC()
    sig = _sine_stereo(1000.0, 1000.0, frames=512, sr=48000)
    c1 = cubic.process(sig[:256], 48000.0, 44100.0)
    c2 = cubic.process(sig[256:], 48000.0, 44100.0)
    joined = np.vstack([c1, c2])
    assert joined.shape[0] > 420
    assert np.isfinite(joined).all()

    cubic.reset()
    micro = cubic.process(sig, 48000.0 * 1.0005, 48000.0)
    assert micro.shape[0] > 500
    assert np.isfinite(micro).all()

    hot = np.full((256, 2), 3.2, dtype=np.float32)
    limited = brickwall_limit(hot, ceiling_db=-0.3)
    assert float(np.max(np.abs(limited))) <= BRICKWALL_CEILING_LINEAR + 1e-6


def test_spsc_lockfree_ring_buffer_and_8ms_cap():
    assert MAX_RING_FRAMES_8MS == 384
    assert SyncMonitorEngine.POLL_INTERVAL_SEC == 0.025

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

    # Raw read preserves exact remaining sample count before underrun tail
    out2 = np.zeros((256, 2), dtype=np.float32)
    read_n2, underrun2 = ring.read_into(out2, 256, smooth_underrun=False)
    assert read_n2 == 128
    assert underrun2 is True
    assert np.allclose(out2[:128], 0.5)
    assert np.allclose(out2[128:], 0.0)

    # Jitter-spike underrun interpolation produces smooth non-step decay
    ring.write(np.ones((64, 2), dtype=np.float32) * 0.4)
    out_smooth = ring.read(128, smooth_underrun=True)
    assert float(out_smooth[64, 0]) > 0.2
    assert abs(float(out_smooth[-1, 0])) < 0.02

    # 8ms (384 frames) tight cap under burst writes
    ring.clear()
    chunk = _sine_stereo(440.0, 440.0, frames=192, sr=48000)
    for _ in range(25):
        ring.write_tight(chunk, target_frames=288, max_frames=384)
    assert ring.buffered_frames() <= 384


def test_subzero_chatbot_qa_latency_and_idea_logging(tmp_path: Path):
    db_file = tmp_path / "chat.db"
    json_file = tmp_path / "feedback.json"
    bot = SubZeroChatbot(db_path=db_file, json_log_path=json_file)

    assert len(bot.get_messages()) == 1  # Initial welcome prompt

    telemetry = {
        "skew_ms": 0.0,
        "dsp_latency_ms": 0.16,
        "xrun_count": 0,
        "hfp_protected": True,
        "capture_active": True,
        "devices": [
            {"name": "JBL C105TWS", "enabled": True, "codec_label": "AAC", "native_sample_rate": 48000, "compensating_delay_ms": 0.0},
            {"name": "Airdopes 441", "enabled": True, "codec_label": "AAC", "native_sample_rate": 44100, "compensating_delay_ms": 1.4},
        ],
    }

    qa = bot.handle_chat("Where is the volume slider?", category="question", telemetry=telemetry)
    assert "hardware-controlled" in qa["reply"]["content"].lower()
    assert qa["saved_entry"] is None

    lat = bot.handle_chat("Slight crackle on 44.1kHz earbuds", category="latency", telemetry=telemetry)
    assert lat["saved_entry"] is not None
    assert lat["saved_entry"]["category"] == "latency"
    assert "384 frames" in lat["reply"]["content"]

    idea = bot.handle_chat("Add per-room spatial profiles", category="idea", telemetry=telemetry)
    assert idea["saved_entry"] is not None
    assert idea["saved_entry"]["category"] == "idea"
    assert "https://github.com/" in idea["saved_entry"]["github_issue_url"]

    exported = json.loads(json_file.read_text(encoding="utf-8"))
    assert len(exported["entries"]) == 2
