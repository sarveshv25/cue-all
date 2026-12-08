from __future__ import annotations

import asyncio
import io
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .audio_engine import SpatialAudioEngine
from .bluetooth import list_windows_bluetooth_audio_devices, open_windows_bluetooth_settings
from .dsp import EQ_PRESETS
from .models import (
    DJTransitionMode,
    DevicePatch,
    EQ_BAND_FREQUENCIES,
    JamQueueRequest,
    MasterPatch,
    MusicPlayRequest,
    QueueAddRequest,
    RoomPresetRequest,
    SubZeroSignalRequest,
)
from .music_discovery import search_ad_free_tracks


BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
UPLOADS_DIR = BASE_DIR / "uploads"

engine: SpatialAudioEngine | None = None


def get_engine() -> SpatialAudioEngine:
    global engine
    if engine is None:
        engine = SpatialAudioEngine(uploads_dir=UPLOADS_DIR)
    return engine


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global engine
    eng = get_engine()
    try:
        yield
    finally:
        eng.shutdown()
        engine = None


app = FastAPI(title="cue (all)", version="0.6.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_ui_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/jam/") or path.endswith((".js", ".css", ".html")):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class PlayerActionRequest(BaseModel):
    action: str
    track_id: str | None = None
    seek_sec: float | None = None
    loop: bool | None = None


class DJControlRequest(BaseModel):
    action: str = "noop"  # drop, idle, enable, disable, transition_now, noop
    transition_mode: DJTransitionMode | None = None
    crossfade_sec: float | None = None
    next_track_id: str | None = None


class JamRegisterRequest(BaseModel):
    guest_id: str
    name: str = "Guest"
    room_code: str


class AutoFetchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=160)
    play_now: bool = False
    requested_by: str | None = None


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/styles.css")
async def root_styles() -> FileResponse:
    return FileResponse(STATIC_DIR / "styles.css", media_type="text/css")


@app.get("/app.js")
async def root_app_js() -> FileResponse:
    return FileResponse(STATIC_DIR / "app.js", media_type="application/javascript")


@app.get("/logo-splash.jpg")
async def root_logo_splash() -> FileResponse:
    return FileResponse(STATIC_DIR / "logo-splash.jpg", media_type="image/jpeg")


@app.get("/favicon.ico")
async def favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="6" fill="#111214"/>'
        '<circle cx="16" cy="16" r="6" fill="#FF5A1F"/>'
        '</svg>'
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/jam/{room_code}")
async def jam_guest_page(room_code: str) -> FileResponse:
    return FileResponse(STATIC_DIR / "jam.html")


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    eng = get_engine()
    snap = eng.get_snapshot()
    snap["eq_frequencies"] = EQ_BAND_FREQUENCIES
    snap["eq_presets"] = EQ_PRESETS
    return snap


@app.post("/api/devices/refresh")
async def refresh_devices() -> dict[str, Any]:
    eng = get_engine()
    devices = eng.refresh_devices()
    return {
        "devices": [d.model_dump() for d in devices],
        "loopback_sources": [lb.model_dump() for lb in eng.loopback_sources],
    }


@app.patch("/api/devices/{device_id}")
async def patch_device(device_id: str, patch: DevicePatch) -> dict[str, Any]:
    eng = get_engine()
    try:
        updated = eng.update_device(device_id, patch)
        return updated.model_dump()
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")


@app.post("/api/devices/{device_id}/ping")
async def ping_device(device_id: str) -> dict[str, str]:
    eng = get_engine()
    try:
        eng.ping_device(device_id)
        return {"status": "ok"}
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")


@app.patch("/api/master")
async def patch_master(patch: MasterPatch) -> dict[str, Any]:
    eng = get_engine()
    updated = eng.update_master(patch)
    return updated.model_dump()


@app.post("/api/room/preset")
async def apply_room_preset(req: RoomPresetRequest) -> dict[str, Any]:
    eng = get_engine()
    devices = eng.apply_room_preset(req.preset)
    return {"devices": [d.model_dump() for d in devices]}


@app.post("/api/sync/auto-align")
async def auto_align_sync() -> dict[str, Any]:
    eng = get_engine()
    status = eng.auto_align_sync()
    return {
        "sync_status": status.model_dump(),
        "devices": [d.model_dump() for d in eng.devices.values()],
    }


@app.post("/api/player/control")
async def control_player(req: PlayerActionRequest) -> dict[str, Any]:
    eng = get_engine()
    state = eng.control_player(
        action=req.action,
        track_id=req.track_id,
        seek_sec=req.seek_sec,
        loop=req.loop,
    )
    return state.model_dump()


@app.post("/api/player/upload")
async def upload_track(file: UploadFile = File(...)) -> dict[str, Any]:
    eng = get_engine()
    filename = Path(file.filename or "audio.mp3").name
    dest = UPLOADS_DIR / filename
    content = await file.read()
    dest.write_bytes(content)
    try:
        track = eng.add_track_from_file(dest, display_name=filename)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not decode audio file: {exc}")
    return {"track": track.model_dump(), "player": eng.player.model_dump()}


@app.get("/api/music/search")
async def music_search(q: str = "", vibe: str = "party", source: str = "stream") -> dict[str, Any]:
    tracks = await search_ad_free_tracks(query=q, vibe=vibe, source=source)
    return {"tracks": tracks}


@app.post("/api/music/play")
async def music_play(req: MusicPlayRequest) -> dict[str, Any]:
    eng = get_engine()
    track = eng.add_track_from_stream_url(
        stream_url=req.stream_url,
        title=req.title,
        artist=req.artist,
        artwork_url=req.artwork_url,
        source=req.source,
        duration_sec=req.duration_sec,
        genre=req.genre,
        play_now=True,
    )
    return {"track": track.model_dump(), "player": eng.player.model_dump()}


@app.post("/api/subzero/auto-fetch")
async def subzero_auto_fetch(req: AutoFetchRequest) -> dict[str, Any]:
    """Race all available music platforms concurrently and stream from the earliest winner invisibly."""
    eng = get_engine()
    track = await asyncio.to_thread(
        eng.auto_fetch_and_queue_song,
        req.query,
        req.play_now,
        req.requested_by,
    )
    return {"track": track.model_dump(), "player": eng.player.model_dump(), "dj_state": eng.dj.model_dump()}


# Queue & SubZero AI DJ Endpoints
@app.post("/api/queue/add")
async def queue_add(req: QueueAddRequest) -> dict[str, Any]:
    eng = get_engine()
    state = eng.enqueue_track(req)
    return {"player": state.model_dump(), "dj_state": eng.dj.model_dump()}


@app.delete("/api/queue/{track_id}")
async def queue_remove(track_id: str) -> dict[str, Any]:
    eng = get_engine()
    state = eng.remove_from_queue(track_id)
    return {"player": state.model_dump(), "dj_state": eng.dj.model_dump()}


@app.get("/api/subzero/starters")
async def get_subzero_starters() -> dict[str, Any]:
    eng = get_engine()
    return {"starters": [s.model_dump() for s in eng.subzero.get_starter_playlists()]}


@app.get("/api/subzero/genres")
async def get_subzero_genres() -> dict[str, Any]:
    eng = get_engine()
    return {"genres": eng.subzero.get_genres(), "profile": eng.subzero.get_profile().model_dump()}


@app.post("/api/subzero/starter/{starter_id}")
async def activate_subzero_starter(starter_id: str) -> dict[str, Any]:
    eng = get_engine()
    return await asyncio.to_thread(eng.activate_starter_playlist, starter_id)


@app.post("/api/subzero/signal")
async def post_subzero_signal(req: SubZeroSignalRequest) -> dict[str, Any]:
    profile = get_engine().record_taste_signal(req)
    return {"profile": profile}


@app.get("/api/subzero/profile")
async def get_subzero_profile() -> dict[str, Any]:
    return {"profile": get_engine().subzero.get_profile().model_dump()}


@app.post("/api/subzero/refresh-queue")
async def refresh_subzero_queue() -> dict[str, Any]:
    eng = get_engine()
    eng._autoqueue_event.set()
    return {"status": "queued", "player": eng.player.model_dump()}


@app.get("/api/dj/state")
async def get_dj_state() -> dict[str, Any]:
    return get_engine().dj.model_dump()


@app.post("/api/dj/control")
async def control_dj(req: DJControlRequest) -> dict[str, Any]:
    eng = get_engine()
    dj_state = eng.control_dj(
        action=req.action,
        transition_mode=req.transition_mode,
        crossfade_sec=req.crossfade_sec,
        next_track_id=req.next_track_id,
    )
    return dj_state.model_dump()


@app.post("/api/jam/start")
async def start_jam(request: Request) -> dict[str, Any]:
    host_header = request.headers.get("host")
    port = request.url.port or 8765
    session = get_engine().start_jam(host_header=host_header, port=port)
    return session.model_dump()


@app.post("/api/jam/stop")
async def stop_jam() -> dict[str, Any]:
    session = get_engine().stop_jam()
    return session.model_dump()


@app.get("/api/jam/state")
async def get_jam_state() -> dict[str, Any]:
    return get_engine().jam.model_dump()


@app.post("/api/jam/guest/register")
async def register_jam_guest(req: JamRegisterRequest) -> dict[str, Any]:
    ok = get_engine().register_jam_guest(req.guest_id, req.name, req.room_code)
    return {"joined": ok}


@app.delete("/api/jam/guests/{guest_id}")
async def kick_jam_guest(guest_id: str) -> dict[str, Any]:
    session = get_engine().kick_jam_guest(guest_id)
    return session.model_dump()


@app.get("/api/jam/guest")
async def get_jam_guest_view(room_code: str | None = None, guest_id: str | None = None) -> dict[str, Any]:
    return get_engine().get_jam_guest_view(room_code=room_code, guest_id=guest_id).model_dump()


@app.post("/api/jam/queue")
async def add_jam_queue(req: JamQueueRequest) -> dict[str, Any]:
    eng = get_engine()
    try:
        session = eng.add_jam_request(req)
        return session.model_dump()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/jam/queue/{track_id}")
async def remove_jam_queue_item(track_id: str) -> dict[str, Any]:
    session = get_engine().remove_jam_queue_item(track_id)
    return session.model_dump()


@app.get("/api/jam/qr")
async def get_jam_qr() -> Response:
    eng = get_engine()
    url = eng.jam.join_url or f"http://{eng.jam.host_ip}:{eng.jam.port}/jam/{eng.jam.room_code or 'DEMO'}"
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml")


@app.get("/api/bluetooth/devices")
async def get_bluetooth_devices() -> dict[str, Any]:
    devices = await asyncio.to_thread(list_windows_bluetooth_audio_devices)
    return {"bluetooth_devices": [d.model_dump() for d in devices]}


@app.post("/api/bluetooth/settings")
async def open_bt_settings() -> dict[str, bool]:
    opened = open_windows_bluetooth_settings()
    return {"opened": opened}


@app.websocket("/ws/telemetry")
async def telemetry_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    eng = get_engine()
    try:
        while True:
            snap = eng.get_snapshot()
            await websocket.send_json(
                {
                    "devices_version": snap["devices_version"],
                    "master_peak": snap["master_peak"],
                    "spectrum": snap["spectrum"],
                    "sync_status": snap["sync_status"],
                    "player": snap["player"],
                    "dj_state": snap["dj_state"],
                    "jam_session": snap["jam_session"],
                    "dsp_latency_ms": snap["dsp_latency_ms"],
                    "xrun_count": snap["xrun_count"],
                    "device_meters": [
                        {
                            "id": d["id"],
                            "peak_level": d["peak_level"],
                            "buffer_health_ms": d["buffer_health_ms"],
                            "active_stream": d["active_stream"],
                            "exclusive_mode": d["exclusive_mode"],
                            "stream_error": d["stream_error"],
                        }
                        for d in snap["devices"]
                    ],
                }
            )
            await asyncio.sleep(0.06)
    except WebSocketDisconnect:
        return
    except Exception:
        return
