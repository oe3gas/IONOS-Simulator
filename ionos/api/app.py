"""Local HTTP API (FastAPI) and the web GUI.

REST under /api/v1, telemetry over the WebSocket /api/v1/telemetry (10 Hz).
The server is meant for the loopback interface only: requests whose Host
header is not a loopback name, and cross-site requests (Origin of another
site), are refused. That blocks DNS-rebinding and CSRF from web pages that
the user happens to have open in the same browser.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..audio.backend import AudioBackendError
from ..control.flow import signal_flow
from ..control.models import CHANNELS, FM_DEVIATIONS_HZ, GAIN_LEVELS, RATES_HZ, ConfigError
from ..control.standards import f1487_match
from ..dsp.compat import CONSTANTS
from ..dsp.scientific import PROFILE_PATHS
from .session import SIMULATED, LiveSession, SessionConflict, StartParams

STATIC = Path(__file__).parent / "static"
LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}

CHANNEL_TEXT = {
    "WGN": ("Noise only (no multipath)", "White Gaussian Noise: only additive noise, one direct path, no fading "
            "and no delay spread. In the Compatibility profile the only mode with frequency offset/FM."),
    "MPG": ("Good multipath", "Multipath Good: Watterson channel, Rayleigh-fading paths, Doppler spread 0.1 Hz (2 sigma)."),
    "MPM": ("Moderate multipath", "Multipath Moderate: Watterson channel, Doppler spread 0.5 Hz (2 sigma)."),
    "MPP": ("Poor multipath", "Multipath Poor: Watterson channel, Doppler spread 1 Hz (2 sigma)."),
    "MPD": ("Disturbed (very poor) multipath", "Multipath Disturbed: Doppler spread 2 Hz (2 sigma)."),
}


class StartRequest(BaseModel):
    input_device: Optional[str] = SIMULATED
    output_device: Optional[str] = SIMULATED
    rate: int = 44100
    block_size: int = 256
    routing: str = "LR"
    allow_resample: bool = False
    latency: str = Field("low", pattern="^(low|high)$")


class MuteRequest(BaseModel):
    muted: bool


class ToneRequest(BaseModel):
    hz: Optional[float] = None


def _host_ok(host: str, allowed: set) -> bool:
    if not host:
        return False
    name = urlsplit("//" + host).hostname or ""
    return name in allowed


def create_app(session: Optional[LiveSession] = None, allowed_hosts: Optional[set] = None) -> FastAPI:
    session = session or LiveSession()
    allowed = set(allowed_hosts or LOOPBACK_NAMES)
    app = FastAPI(title="IONOS-Sim API", version=__version__, docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json")
    app.state.session = session

    @app.middleware("http")
    async def loopback_only(request: Request, call_next):
        if not _host_ok(request.headers.get("host", ""), allowed):
            return JSONResponse({"detail": "host not allowed (loopback only)"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and not _host_ok(urlsplit(origin).netloc, allowed):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        return await call_next(request)

    def bad(e: Exception, code: int = 422):
        return HTTPException(status_code=code, detail=str(e))

    # ------------------------------------------------------------ info
    @app.get("/api/v1/version")
    def version():
        return {"name": "ionos-sim", "version": __version__, "engine_rate": 44100}

    @app.get("/api/v1/options")
    def options():
        """Value sets of the Compatibility profile (the original's discrete steps)."""
        return {"gain_levels": GAIN_LEVELS, "rates_hz": RATES_HZ, "fm_deviations_hz": FM_DEVIATIONS_HZ,
                "block_sizes": [128, 256, 512, 1024], "device_rates": [44100, 48000, 88200, 96000],
                "routings": ["LR", "L", "R", "duplex"], "test_tone_level_dbfs_rms": -12.7}

    @app.get("/api/v1/channels")
    def channels(paths: int = 2):
        out = []
        for ch in CHANNELS:
            prof = PROFILE_PATHS[ch]
            out.append({"id": ch, "description": CHANNEL_TEXT[ch][0], "tip": CHANNEL_TEXT[ch][1],
                        "spread_hz": prof["spread"], "delays_ms": {2: prof[2], 4: prof[4]},
                        "update_ms": (CONSTANTS["update_us"].get(ch, 0) / 1000) or None,
                        "standard": {2: f1487_match(ch, 2), 4: f1487_match(ch, 4)}})
        return out

    @app.get("/api/v1/devices")
    def devices():
        sim = {"id": SIMULATED, "name": "Simulated device (no audio hardware)", "hostapi": "internal",
               "max_input_channels": 2, "max_output_channels": 2, "default_samplerate": 44100.0}
        try:
            from ..audio.backend import list_devices
            devs = [{"id": str(d.index), **{k: v for k, v in vars(d).items() if k != "index"}}
                    for d in list_devices()]
            return {"available": True, "error": None, "devices": [sim] + devs}
        except AudioBackendError as e:
            return {"available": False, "error": str(e), "devices": [sim]}

    @app.get("/api/v1/rates")
    def rates(rate: int = Query(44100, ge=8000, le=192000)):
        return session.rate_check(rate)

    # ------------------------------------------------------------ configuration
    def cfg_response(route: int):
        st = session.snapshot(spectrum=False)
        tel = st["telemetry"]
        r = tel["routes"][route] if tel and route < len(tel["routes"]) else None
        return {"route": route, "config": session.get_config(route).to_dict(), "generation": st["generation"],
                "requested_generation": r["requested_generation"] if r else None,
                "applied_generation": r["applied_generation"] if r else None}

    @app.get("/api/v1/config")
    def get_config(route: int = 0):
        try:
            return cfg_response(route)
        except ConfigError as e:
            raise bad(e)

    @app.put("/api/v1/config")
    async def put_config(request: Request, route: int = 0, fresh: bool = False):
        try:
            body = await request.json()
        except ValueError:
            raise bad(ValueError("body must be a JSON object"))
        if not isinstance(body, dict):
            raise bad(ValueError("body must be a JSON object"))
        try:
            session.set_config(route, body, fresh=fresh)
        except (ConfigError, TypeError) as e:
            raise bad(e)
        return cfg_response(route)

    @app.get("/api/v1/flow")
    def flow(route: int = 0, rate: Optional[int] = None):
        try:
            cfg = session.get_config(route)
        except ConfigError as e:
            raise bad(e)
        p = session.params
        device_rate = rate or p.rate
        inputs = {"L": "L", "R": "R", "LR": "LR", "duplex": "L" if route == 0 else "R"}[p.routing]
        return signal_flow(cfg, device_rate, inputs)

    # ------------------------------------------------------------ session
    @app.post("/api/v1/start")
    def start(req: StartRequest):
        try:
            session.start(StartParams(**req.model_dump()))
        except SessionConflict as e:
            raise HTTPException(status_code=409, detail={"code": e.code, "message": str(e)})
        except ConfigError as e:
            raise bad(e)
        except AudioBackendError as e:
            raise HTTPException(status_code=503, detail={"code": "audio_device", "message": str(e)})
        return session.snapshot(spectrum=False)

    @app.post("/api/v1/stop")
    def stop():
        session.stop()
        return session.snapshot(spectrum=False)

    @app.post("/api/v1/reset")
    def reset():
        try:
            session.reset()
        except (SessionConflict, AudioBackendError) as e:
            raise HTTPException(status_code=409, detail={"code": "reset_failed", "message": str(e)})
        return session.snapshot(spectrum=False)

    @app.post("/api/v1/mute")
    def mute(req: MuteRequest):
        session.set_muted(req.muted)
        return {"muted": req.muted}

    @app.post("/api/v1/tone")
    def tone(req: ToneRequest):
        try:
            session.set_tone(req.hz)
        except ConfigError as e:
            raise bad(e)
        return {"test_tone_hz": req.hz}

    @app.get("/api/v1/status")
    def status(spectrum: bool = False):
        return session.snapshot(spectrum=spectrum)

    @app.websocket("/api/v1/telemetry")
    async def telemetry(ws: WebSocket):
        host = ws.headers.get("host", "")
        origin = ws.headers.get("origin")
        if not _host_ok(host, allowed) or (origin and not _host_ok(urlsplit(origin).netloc, allowed)):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            while True:
                snap = session.snapshot(spectrum=True)
                await ws.send_json(snap)
                await asyncio.sleep(0.1 if snap["state"] == "running" else 0.5)
        except (WebSocketDisconnect, RuntimeError):
            return

    # ------------------------------------------------------------ GUI
    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
