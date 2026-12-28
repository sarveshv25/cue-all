from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .audio_engine import SpatialAudioEngine
from .bluetooth import list_windows_bluetooth_audio_devices, open_windows_bluetooth_settings
from .dsp import EQ_PRESETS
from .models import (
    DevicePatch,
    EQ_BAND_FREQUENCIES,
    RoomPresetRequest,
    SubZeroChatRequest,
    SystemAudioPatch,
)


BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "uploads"

engine: SpatialAudioEngine | None = None


def get_engine() -> SpatialAudioEngine:
    global engine
    if engine is None:
        engine = SpatialAudioEngine(data_dir=DATA_DIR)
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


app = FastAPI(title="cue (all)", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_ui_middleware(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith((".js", ".css", ".html", ".json")):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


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


@app.get("/ota-config.json")
async def root_ota_config() -> FileResponse:
    return FileResponse(STATIC_DIR / "ota-config.json", media_type="application/json")


@app.get("/favicon.ico")
async def favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="6" fill="#0B0C0E"/>'
        '<circle cx="16" cy="16" r="5" fill="#10B981"/>'
        "</svg>"
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    snap = get_engine().get_snapshot()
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
        "sync_status": eng.compute_sync_status().model_dump(),
        "system_config": eng.system_config.model_dump(),
    }


@app.patch("/api/devices/{device_id}")
async def patch_device(device_id: str, patch: DevicePatch) -> dict[str, Any]:
    eng = get_engine()
    try:
        updated = eng.update_device(device_id, patch)
        return updated.model_dump()
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")


@app.patch("/api/system")
async def patch_system_audio(patch: SystemAudioPatch) -> dict[str, Any]:
    return get_engine().update_system_config(patch).model_dump()


@app.post("/api/room/preset")
async def apply_room_preset(req: RoomPresetRequest) -> dict[str, Any]:
    devices = get_engine().apply_room_preset(req.preset)
    return {"devices": [d.model_dump() for d in devices]}


@app.get("/api/bluetooth/devices")
async def get_bluetooth_devices() -> dict[str, Any]:
    devices = await asyncio.to_thread(list_windows_bluetooth_audio_devices)
    return {"bluetooth_devices": [d.model_dump() for d in devices]}


@app.post("/api/bluetooth/settings")
async def open_bt_settings() -> dict[str, bool]:
    return {"opened": open_windows_bluetooth_settings()}


# SubZero Chatbot & Structured Ideas/Feedback API
@app.get("/api/subzero/chat")
async def get_subzero_history() -> dict[str, Any]:
    eng = get_engine()
    return {
        "messages": [m.model_dump() for m in eng.subzero.get_messages()],
        "ideas": [i.model_dump() for i in eng.subzero.get_ideas()],
    }


@app.post("/api/subzero/chat")
async def post_subzero_chat(req: SubZeroChatRequest) -> dict[str, Any]:
    eng = get_engine()
    return await asyncio.to_thread(
        eng.chat_subzero,
        req.message,
        req.category,
        req.sync_to_github,
    )


@app.delete("/api/subzero/chat")
async def clear_subzero_chat() -> dict[str, Any]:
    eng = get_engine()
    return {
        "messages": [m.model_dump() for m in eng.subzero.clear_messages()],
        "ideas": [i.model_dump() for i in eng.subzero.get_ideas()],
    }


@app.get("/api/subzero/ideas")
async def get_subzero_ideas() -> dict[str, Any]:
    return {"ideas": [i.model_dump() for i in get_engine().subzero.get_ideas()]}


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
                    "sync_status": snap["sync_status"],
                    "system_config": snap["system_config"],
                    "dsp_latency_ms": snap["dsp_latency_ms"],
                    "xrun_count": snap["xrun_count"],
                    "device_meters": [
                        {
                            "id": d["id"],
                            "peak_level": d["peak_level"],
                            "buffer_health_ms": d["buffer_health_ms"],
                            "compensating_delay_ms": d["compensating_delay_ms"],
                            "active_stream": d["active_stream"],
                            "driver_mode": d["driver_mode"],
                            "codec_label": d["codec_label"],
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
