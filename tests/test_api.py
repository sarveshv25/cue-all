from __future__ import annotations

import io
import wave
import numpy as np
from fastapi.testclient import TestClient

import app.audio_engine as audio_engine_mod
from app.bluetooth import classify_device_category, classify_device_name
from app.dsp import SpeakerDSPState
from app.main import app, get_engine
from app.models import DeviceConfig, SpeakerPosition, SpeakerRole
from app.music_discovery import score_track_relevance


def _make_wav_bytes(duration_sec: float = 0.25, sr: int = 44100) -> bytes:
    n = int(duration_sec * sr)
    t = np.arange(n, dtype=np.float32) / float(sr)
    sig = (0.3 * np.sin(2.0 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
    stereo = np.stack([sig, sig], axis=1)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    return buf.getvalue()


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
                enabled=True,
                position=SpeakerPosition(x=-0.7, y=0.7),
            ),
            DeviceConfig(
                id="mock-bt-right",
                device_index=902,
                name="JBL PartyBox 110",
                connection_type="bluetooth",
                device_category="speaker",
                enabled=True,
                position=SpeakerPosition(x=0.7, y=0.7),
            ),
            DeviceConfig(
                id="mock-wired-rear",
                device_index=903,
                name="Realtek Speakers (Wired)",
                connection_type="wired",
                device_category="speaker",
                enabled=True,
                position=SpeakerPosition(x=0.0, y=-0.8),
            ),
        ]
        for d in mock_devs:
            eng.devices[d.id] = d
            eng.device_dsp[d.id] = SpeakerDSPState.create(48000)
    return [d.id for d in mock_devs]


def test_state_master_player_and_spatial_endpoints():
    with TestClient(app) as client:
        mock_ids = _inject_mock_devices()

        res = client.get("/")
        assert res.status_code == 200
        assert "cue" in res.text
        assert "LIVE SYNC" in res.text
        assert "sync-banner" not in res.text
        assert "btn-spotify-link-toggle" not in res.text
        assert "Host Spotify" not in res.text
        assert "no-store" in res.headers.get("cache-control", "")

        js_res = client.get("/static/app.js")
        assert js_res.status_code == 200
        assert "no-store" in js_res.headers.get("cache-control", "")
        assert client.get("/app.js").status_code == 200
        assert client.get("/styles.css").status_code == 200

        fav = client.get("/favicon.ico")
        assert fav.status_code == 200

        state_res = client.get("/api/state")
        assert state_res.status_code == 200
        state = state_res.json()
        assert "master" in state
        assert "eq_presets" in state
        assert "dj_state" in state
        assert "subzero_starters" in state
        assert len(state["subzero_starters"]) == 4
        assert "subzero_profile" in state
        assert "jam_session" in state
        assert "dsp_latency_ms" in state
        assert "xrun_count" in state
        assert len(state["player"]["playlist"]) >= 1

        m_res = client.patch(
            "/api/master",
            json={
                "volume": 0.72,
                "surround_width": 1.4,
                "eq_bands_db": [3.0, 2.0, 0.0, 0.0, 0.0, 1.0, 2.0, 2.5, 1.5, 0.5],
            },
        )
        assert m_res.status_code == 200
        assert m_res.json()["volume"] == 0.72
        assert m_res.json()["surround_width"] == 1.4

        d_res = client.patch(
            f"/api/devices/{mock_ids[0]}",
            json={
                "volume": 1.15,
                "delay_ms": 42.0,
                "role": "surround_left",
                "position": {"x": -0.85, "y": -0.5},
                "eq_bands_db": [4.0, 3.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 2.0, 2.0],
            },
        )
        assert d_res.status_code == 200
        d_json = d_res.json()
        assert d_json["volume"] == 1.15
        assert d_json["delay_ms"] == 42.0
        assert d_json["role"] == "surround_left"
        assert d_json["position"] == {"x": -0.85, "y": -0.5}

        preset_res = client.post("/api/room/preset", json={"preset": "quad_surround"})
        assert preset_res.status_code == 200
        devs = {d["id"]: d for d in preset_res.json()["devices"]}
        quad_roles = {
            SpeakerRole.FRONT_LEFT.value,
            SpeakerRole.FRONT_RIGHT.value,
            SpeakerRole.SURROUND_LEFT.value,
            SpeakerRole.SURROUND_RIGHT.value,
        }
        for mid in mock_ids:
            assert devs[mid]["role"] in quad_roles
        assert len({devs[mid]["role"] for mid in mock_ids}) == len(mock_ids)

        play_res = client.post("/api/player/control", json={"action": "play"})
        assert play_res.status_code == 200
        assert play_res.json()["playing"] is True

        pause_res = client.post("/api/player/control", json={"action": "pause"})
        assert pause_res.status_code == 200
        assert pause_res.json()["playing"] is False

        wav_bytes = _make_wav_bytes()
        up_res = client.post(
            "/api/player/upload",
            files={"file": ("test_chime.wav", wav_bytes, "audio/wav")},
        )
        assert up_res.status_code == 200
        up_data = up_res.json()
        assert up_data["track"]["title"] == "test_chime"
        assert up_data["track"]["duration_sec"] > 0.1

        with client.websocket_connect("/ws/telemetry") as ws:
            msg = ws.receive_json()
            assert "master_peak" in msg
            assert "devices_version" in msg
            assert "sync_status" in msg
            assert "dsp_latency_ms" in msg
            assert "xrun_count" in msg
            assert len(msg["spectrum"]) == 32
            assert "device_meters" in msg


def test_device_filter_channel_mode_and_autonomous_sync():
    with TestClient(app) as client:
        mock_ids = _inject_mock_devices()
        eng = get_engine()
        eng.sync_monitor.step(snap_converge=True)

        st = client.get("/api/state").json()
        assert st["sync_status"]["in_sync"] is True
        assert st["sync_status"]["state"] == "locked"
        assert st["sync_status"]["skew_ms"] == 0.0
        assert st["sync_status"]["severity"] == "ok"
        assert st["sync_status"]["hfp_protected"] is True

        # Wired output is automatically held in sub-millisecond compensating delay line vs BT
        devs_map = {d["id"]: d for d in st["devices"]}
        assert devs_map[mock_ids[2]]["compensating_delay_ms"] >= 100.0

        aligned = client.post("/api/sync/auto-align").json()
        assert aligned["sync_status"]["in_sync"] is True
        assert aligned["sync_status"]["skew_ms"] == 0.0

        client.patch("/api/master", json={"device_filter": "earphones", "channel_mode": "auto"})
        devs = {d["id"]: d for d in client.get("/api/state").json()["devices"]}
        assert devs[mock_ids[0]]["enabled"] is True
        assert devs[mock_ids[1]]["enabled"] is False
        assert devs[mock_ids[2]]["enabled"] is False

        client.patch("/api/master", json={"device_filter": "speakers", "channel_mode": "mono"})
        state_after = client.get("/api/state").json()
        assert state_after["master"]["channel_mode"] == "mono"
        devs = {d["id"]: d for d in state_after["devices"]}
        assert devs[mock_ids[0]]["enabled"] is False
        assert devs[mock_ids[1]]["enabled"] is True


def test_bluetooth_classification_with_known_pnp_names():
    known = {"Airdopes 441", "CMF Buds Pro 2", "JBL PartyBox 110"}
    assert classify_device_name("Headphones (Airdopes 441)", known) == ("bluetooth", False)
    assert classify_device_name("Headphones (CMF Buds Pro 2)", known) == ("bluetooth", False)
    assert classify_device_name("Headset (Airdopes 441 Hands-Free)", known) == ("bluetooth", True)
    assert classify_device_name("Speakers (Realtek(R) Audio)", known) == ("wired", False)
    assert classify_device_category("Headphones (Airdopes 441)") == "earphones"
    assert classify_device_category("JBL PartyBox 110") == "speaker"


def test_dj_and_subzero_endpoints(monkeypatch):
    monkeypatch.setattr(audio_engine_mod, "search_ad_free_tracks_sync", lambda **_kwargs: [])
    monkeypatch.setattr(
        audio_engine_mod,
        "race_earliest_track_sync",
        lambda q, **_kwargs: {
            "id": "sz-race-1",
            "title": q,
            "artist": "SubZero Stream",
            "genre": "party",
            "duration_sec": 180.0,
            "stream_url": "",
            "bpm": 124.0,
            "energy": 0.78,
            "provider_hidden": True,
        },
    )
    with TestClient(app) as client:
        init_state = client.get("/api/state").json()
        assert init_state["dj_state"]["enabled"] is False
        assert init_state["dj_state"]["subzero_mode"] == "idle"
        state_genre_ids = {g["id"] for g in init_state.get("subzero_genres", [])}
        assert {"bollywood", "edm"}.issubset(state_genre_ids)

        genres_res = client.get("/api/subzero/genres")
        assert genres_res.status_code == 200
        genre_ids = {g["id"] for g in genres_res.json().get("genres", [])}
        assert {"foryou", "bollywood", "pop", "edm", "hiphop", "party", "chill", "rock"}.issubset(genre_ids)

        af = client.post("/api/subzero/auto-fetch", json={"query": "Starboy", "play_now": False})
        assert af.status_code == 200
        assert af.json()["track"]["title"] == "Starboy"
        assert af.json()["track"]["source"] == "local"  # Platform origin completely hidden!
        res = client.post(
            "/api/dj/control",
            json={"action": "drop", "transition_mode": "bass_swap", "crossfade_sec": 12.0},
        )
        assert res.status_code == 200
        dj = res.json()
        assert dj["enabled"] is True
        assert dj["subzero_mode"] == "drop"
        assert dj["transition_mode"] == "bass_swap"
        assert dj["crossfade_sec"] == 12.0

        res2 = client.post("/api/dj/control", json={"action": "idle"})
        assert res2.status_code == 200
        assert res2.json()["enabled"] is False
        assert res2.json()["subzero_mode"] == "idle"

        # Starters & starter activation
        starters = client.get("/api/subzero/starters").json()["starters"]
        assert len(starters) == 4
        act = client.post(f"/api/subzero/starter/{starters[0]['id']}").json()
        assert act["dj_state"]["subzero_mode"] == "drop"
        assert act["player"]["playing"] is True
        assert len(act["player"]["queue"]) >= 1

        # Behavioral taste signals (+3 positive and -3 suppression)
        sig_pos = client.post(
            "/api/subzero/signal",
            json={"title": "Test Song", "artist": "DJ Test", "genre": "edm", "bpm": 128.0, "energy": 0.85, "event": "like"},
        )
        assert sig_pos.status_code == 200
        assert sig_pos.json()["profile"]["genre_weights"]["edm"] >= 3.0

        sig_neg = client.post(
            "/api/subzero/signal",
            json={"title": "Slow Track", "artist": "Skip Artist", "genre": "chill", "bpm": 90.0, "listen_sec": 8.0, "event": "skip"},
        )
        assert sig_neg.status_code == 200
        assert "chill" in sig_neg.json()["profile"]["suppressed_genres"]

        # Queue add & delete
        q_add = client.post("/api/queue/add", json={"title": "Queued Banger", "bpm": 126.0, "play_next": True})
        assert q_add.status_code == 200
        assert q_add.json()["player"]["queue"][0]["title"] == "Queued Banger"
        qid = q_add.json()["player"]["queue"][0]["id"]
        q_del = client.delete(f"/api/queue/{qid}")
        assert q_del.status_code == 200
        assert all(q["id"] != qid for q in q_del.json()["player"]["queue"])


def test_jam_session_lifecycle():
    with TestClient(app) as client:
        start = client.post("/api/jam/start")
        assert start.status_code == 200
        jam = start.json()
        assert jam["active"] is True
        assert len(jam["room_code"]) == 6

        reg = client.post(
            "/api/jam/guest/register",
            json={"guest_id": "g-123", "name": "Alex", "room_code": jam["room_code"]},
        )
        assert reg.status_code == 200
        assert reg.json()["joined"] is True

        qr = client.get("/api/jam/qr")
        assert qr.status_code == 200
        assert "svg" in qr.text.lower()

        req = client.post(
            "/api/jam/queue",
            json={"track_title": "Party Anthem", "requested_by": "Alex", "guest_id": "g-123"},
        )
        assert req.status_code == 200
        assert len(req.json()["queue"]) == 1

        guest = client.get(f"/api/jam/guest?room_code={jam['room_code']}&guest_id=g-123")
        assert guest.status_code == 200
        assert guest.json()["active"] is True
        assert len(guest.json()["queue"]) == 1

        kick = client.delete("/api/jam/guests/g-123")
        assert kick.status_code == 200
        assert kick.json()["guest_count"] == 0

        guest_page = client.get(f"/jam/{jam['room_code']}")
        assert guest_page.status_code == 200

        stop = client.post("/api/jam/stop")
        assert stop.status_code == 200
        assert stop.json()["active"] is False


def test_music_relevance_and_anti_knockoff_ranking():
    canon_mr = {"title": "Magenta Riddim", "artist": "DJ Snake", "duration_sec": 195.0}
    official = {"title": "Magenta Riddim", "artist": "DJ Snake", "duration_sec": 195.0, "_popularity_boost": 45.0}
    knockoff = {"title": "Magenta Riddim", "artist": "naafi", "duration_sec": 198.0}
    preview_30s = {"title": "Magenta Riddim", "artist": "DJ Snake", "duration_sec": 30.0}
    karaoke = {"title": "Magenta Riddim Karaoke Cover", "artist": "DJ Snake Cover", "duration_sec": 195.0}

    assert score_track_relevance(official, "magenta riddim", canonical=canon_mr) > 250.0
    assert score_track_relevance(knockoff, "magenta riddim", canonical=canon_mr) < -100.0
    assert score_track_relevance(preview_30s, "magenta riddim", canonical=canon_mr) == -500.0
    assert score_track_relevance(karaoke, "magenta riddim", canonical=canon_mr) < score_track_relevance(official, "magenta riddim", canonical=canon_mr) - 100.0

    canon_bol = {"title": "Kesariya", "artist": "Pritam & Arijit Singh", "duration_sec": 268.0}
    bol_official = {"title": 'Kesariya (From "Brahmastra")', "artist": "Arijit Singh", "duration_sec": 269.0, "_popularity_boost": 45.0}
    bol_cover = {"title": "Kesariya", "artist": "Random Unplugged Cover", "duration_sec": 260.0}
    assert score_track_relevance(bol_official, "kesariya", canonical=canon_bol) > score_track_relevance(bol_cover, "kesariya", canonical=canon_bol) + 200.0
