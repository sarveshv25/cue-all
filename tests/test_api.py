from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.bluetooth import (
    classify_device_category,
    classify_device_name,
    extract_mac_from_instance_id,
    infer_codec_label,
)
from app.dsp import SpeakerDSPState
import app.main as main_mod
from app.models import DeviceConfig, SpeakerPosition, SpeakerRole


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(main_mod, "DATA_DIR", tmp_path)
    main_mod.engine = None
    yield
    if main_mod.engine is not None:
        main_mod.engine.shutdown()
        main_mod.engine = None


app = main_mod.app
get_engine = main_mod.get_engine


def _inject_mock_devices() -> list[str]:
    eng = get_engine()
    with eng._lock:
        mock_devs = [
            DeviceConfig(
                id="mock-bt-left",
                device_index=901,
                name="Headphones (Airdopes 441)",
                connection_type="bluetooth",
                device_category="earphones",
                native_sample_rate=44100,
                codec_label="AAC",
                mac_address="00:00:AB:D0:2A:50",
                enabled=True,
                position=SpeakerPosition(x=-0.7, y=0.7),
            ),
            DeviceConfig(
                id="mock-bt-right",
                device_index=902,
                name="Headphones (JBL C105TWS)",
                connection_type="bluetooth",
                device_category="earphones",
                native_sample_rate=48000,
                codec_label="AAC",
                mac_address="00:23:3A:08:27:3F",
                enabled=True,
                position=SpeakerPosition(x=0.7, y=0.7),
            ),
            DeviceConfig(
                id="mock-wired-rear",
                device_index=903,
                name="Realtek Speakers (Wired)",
                connection_type="wired",
                device_category="speaker",
                native_sample_rate=48000,
                codec_label="PCM",
                enabled=True,
                position=SpeakerPosition(x=0.0, y=-0.8),
            ),
        ]
        for d in mock_devs:
            eng.devices[d.id] = d
            eng.device_dsp[d.id] = SpeakerDSPState.create(48000)
        eng.sync_monitor.step(snap_converge=True)
    return [d.id for d in mock_devs]


def test_state_system_loopback_and_glass_ui():
    with TestClient(app) as client:
        _inject_mock_devices()

        res = client.get("/")
        assert res.status_code == 200
        html = res.text
        assert "cue" in html
        assert "Sync Locked" in html
        assert "splash-screen" in html
        assert "logo-splash.jpg" in html
        assert "master-volume" in html
        assert "eq-bands-grid" in html
        assert "Mixed" in html and "Earphones" in html and "Speakers" in html
        assert "SubZero Chat" in html
        assert "2D Spatial Node Radar" in html
        assert "Connected Devices" in html
        assert "no-store" in res.headers.get("cache-control", "")

        for removed_token in ("spotify", "youtube", "audius", "jam-modal", "dj-popover", "seek-bar"):
            assert removed_token not in html.lower()

        assert client.get("/app.js").status_code == 200
        assert client.get("/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/ota-config.json").status_code == 200
        assert client.get("/favicon.ico").status_code == 200

        state = client.get("/api/state").json()
        assert "system_config" in state
        assert "eq_frequencies" in state and len(state["eq_frequencies"]) == 10
        assert "eq_presets" in state
        assert "volume" in state["system_config"]
        assert "sync_status" in state
        assert "devices" in state
        assert "subzero_messages" in state
        assert "subzero_ideas" in state

        with client.websocket_connect("/ws/telemetry") as ws:
            msg = ws.receive_json()
            assert "master_peak" in msg
            assert "devices_version" in msg
            assert "sync_status" in msg
            assert "system_config" in msg
            assert "dsp_latency_ms" in msg
            assert "xrun_count" in msg
            assert "device_meters" in msg


def test_autonomous_sync_device_linking_and_spatial_presets():
    with TestClient(app) as client:
        mock_ids = _inject_mock_devices()

        st = client.get("/api/state").json()
        sync_st = st["sync_status"]
        assert sync_st["in_sync"] is True
        assert sync_st["state"] == "locked"
        assert sync_st["skew_ms"] == 0.0
        assert sync_st["hfp_protected"] is True
        assert sync_st["buffer_cap_frames"] == 384
        assert sync_st["poll_interval_ms"] == 25

        devs_map = {d["id"]: d for d in st["devices"]}
        # Wired speaker (12ms) automatically held ~120ms behind BT (132ms) for 0.0 ms inter-device skew
        assert devs_map[mock_ids[2]]["compensating_delay_ms"] >= 100.0

        patch_res = client.patch(
            f"/api/devices/{mock_ids[0]}",
            json={
                "volume": 1.15,
                "delay_ms": 15.0,
                "role": "surround_left",
                "position": {"x": -0.85, "y": -0.5},
                "eq_bands_db": [4.0, 3.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 2.0, 2.0],
            },
        )
        assert patch_res.status_code == 200
        pj = patch_res.json()
        assert pj["volume"] == 1.15
        assert pj["delay_ms"] == 15.0
        assert pj["role"] == "surround_left"
        assert pj["position"] == {"x": -0.85, "y": -0.5}

        sys_res = client.patch(
            "/api/system",
            json={"volume": 0.72, "surround_width": 1.35, "channel_mode": "auto", "device_filter": "earphones"},
        )
        assert sys_res.status_code == 200
        assert sys_res.json()["volume"] == 0.72
        assert sys_res.json()["surround_width"] == 1.35
        assert sys_res.json()["device_filter"] == "earphones"

        # Restore Mixed ("both") filter before testing quad_surround across all 3 devices
        client.patch("/api/system", json={"device_filter": "both"})

        preset_res = client.post("/api/room/preset", json={"preset": "quad_surround"})
        assert preset_res.status_code == 200
        devs = {d["id"]: d for d in preset_res.json()["devices"]}
        quad_roles = {
            SpeakerRole.FRONT_LEFT.value,
            SpeakerRole.FRONT_RIGHT.value,
            SpeakerRole.SURROUND_LEFT.value,
            SpeakerRole.SURROUND_RIGHT.value,
        }
        for mid in mock_ids[:2]:
            assert devs[mid]["role"] in quad_roles


def test_bluetooth_classification_codec_and_mac_extraction():
    known = {"Airdopes 441", "CMF Buds Pro 2", "JBL PartyBox 110"}
    assert classify_device_name("Headphones (Airdopes 441)", known) == ("bluetooth", False)
    assert classify_device_name("Headphones (CMF Buds Pro 2)", known) == ("bluetooth", False)
    assert classify_device_name("Headset (Airdopes 441 Hands-Free)", known) == ("bluetooth", True)
    assert classify_device_name("Speakers (Realtek(R) Audio)", known) == ("wired", False)
    assert classify_device_category("Headphones (Airdopes 441)") == "earphones"
    assert classify_device_category("JBL PartyBox 110") == "speaker"
    assert extract_mac_from_instance_id(r"BTHENUM\DEV_00233A08273F\7&14CB6FA4") == "00:23:3A:08:27:3F"
    assert infer_codec_label("Buds Pro LE Audio", "bluetooth", r"BTHLE\DEV_112233445566") == "LC3 · BLE"
    assert infer_codec_label("Headphones (Airdopes 441)", "bluetooth") == "AAC"


def test_subzero_chatbot_endpoints():
    with TestClient(app) as client:
        _inject_mock_devices()

        hist = client.get("/api/subzero/chat")
        assert hist.status_code == 200
        assert len(hist.json()["messages"]) >= 1

        ask = client.post(
            "/api/subzero/chat",
            json={"message": "What is my current sync skew?", "category": "question"},
        )
        assert ask.status_code == 200
        assert "48.0 khz" in ask.json()["reply"]["content"].lower()

        idea = client.post(
            "/api/subzero/chat",
            json={"message": "Idea: save dual-headset calibration presets", "category": "idea"},
        )
        assert idea.status_code == 200
        assert idea.json()["saved_entry"]["category"] == "idea"

        ideas = client.get("/api/subzero/ideas").json()["ideas"]
        assert any("calibration presets" in i["text"] for i in ideas)

        act = client.post(
            "/api/subzero/chat",
            json={"message": "Apply Bass Boost", "category": "auto"},
        )
        assert act.status_code == 200
        act_json = act.json()
        assert act_json["action"]["type"] == "set_eq_preset"
        assert act_json["action"]["preset"] == "bass_boost"
        assert len(act_json["suggestions"]) >= 1
        assert "state" in act_json

        cleared = client.delete("/api/subzero/chat")
        assert cleared.status_code == 200
        assert len(cleared.json()["messages"]) == 1
