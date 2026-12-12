"""Live session state behind the API: configuration, start/stop, telemetry snapshots.

The session owns at most one LivePipeline. All control calls take a lock; the
audio callback and the DSP worker never do. Telemetry snapshots (including the
spectra) are computed on request from copies, so a slow browser cannot slow
the DSP down.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional

import numpy as np

from ..audio.backend import AudioBackendError, FakeBackend
from ..audio.pipeline import ENGINE_RATE, LivePipeline, ResampleNotAllowed, Route
from ..control.models import ChannelConfig, ConfigError
from ..control.standards import snr_ref_3khz
from ..dsp.resample import rate_summary, resampling_step

SIMULATED = "simulated"
ROUTINGS = {
    "L": [("L", (0, 1))],            # left input, channel signal to both outputs
    "R": [("R", (0, 1))],
    "LR": [("LR", (0, 1))],          # original half-duplex: L + R mixed, same signal to both outputs
    "duplex": [("L", (0,)), ("R", (1,))],   # two independent engines
}
FFT_N = 1024
SPECTRUM_MAX_HZ = 8000


class SessionConflict(RuntimeError):
    """Raised for requests that conflict with the current state (HTTP 409)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class StartParams:
    input_device: Optional[str] = SIMULATED
    output_device: Optional[str] = SIMULATED
    rate: int = ENGINE_RATE
    block_size: int = 256
    routing: str = "LR"
    allow_resample: bool = False
    latency: str = "low"

    def validate(self) -> "StartParams":
        if self.routing not in ROUTINGS:
            raise ConfigError(f"routing must be one of {sorted(ROUTINGS)}")
        if self.block_size not in (128, 256, 512, 1024):
            raise ConfigError("block_size must be 128, 256, 512 or 1024")
        if not 8000 <= int(self.rate) <= 192000:
            raise ConfigError("rate must be 8000..192000 Hz")
        if (self.input_device == SIMULATED) != (self.output_device == SIMULATED):
            raise ConfigError("the simulated device must be used for input and output together")
        return self


def spectrum_dbfs(x: np.ndarray, fs: int = ENGINE_RATE, max_hz: float = SPECTRUM_MAX_HZ) -> List[float]:
    """1024-point Hann spectrum in dBFS (a full-scale sine reads 0 dBFS), bins 0..max_hz."""
    w = np.hanning(len(x))
    mag = np.abs(np.fft.rfft(x * w)) * 2 / np.sum(w)
    n = int(max_hz / (fs / len(x))) + 1
    return [round(float(v), 1) for v in 20 * np.log10(np.maximum(mag[:n], 1e-7))]


@dataclass
class LiveSession:
    backend_factory: Optional[Callable[[StartParams, int, int], object]] = None
    configs: List[ChannelConfig] = field(default_factory=lambda: [ChannelConfig(), ChannelConfig(seed=43)])
    params: StartParams = field(default_factory=StartParams)

    def __post_init__(self):
        self._lock = threading.RLock()
        self.state = "stopped"
        self.error: Optional[str] = None
        self.generation = 1                  # configuration changes requested through the API
        self.pipe: Optional[LivePipeline] = None
        self.backend = None
        self.started_at: Optional[float] = None
        self._muted = True
        self._tone: Optional[float] = None

    # ------------------------------------------------------------ configuration
    def get_config(self, route: int = 0) -> ChannelConfig:
        self._check_route(route)
        return self.configs[route]

    def set_config(self, route: int, changes: dict, fresh: bool = False) -> ChannelConfig:
        """Validates the merged configuration as a whole; nothing is applied if it is invalid.
        fresh=True restarts the route's engine from its seed (reproducible runs)."""
        self._check_route(route)
        with self._lock:
            data = {**self.configs[route].to_dict(), **changes}
            if isinstance(data.get("custom_paths"), list):
                data["custom_paths"] = tuple(data["custom_paths"])
            cfg = ChannelConfig.from_dict(data)
            self.configs[route] = cfg
            self.generation += 1
            if self.pipe is not None and route < len(self.pipe.routes):
                self.pipe.apply_config(route, cfg, fresh=fresh)
            return cfg

    def _check_route(self, route: int) -> None:
        if route not in (0, 1):
            raise ConfigError("route must be 0 or 1")

    # ------------------------------------------------------------ rates
    @staticmethod
    def rate_check(rate: int) -> dict:
        steps = [s for s in (resampling_step("input", rate, ENGINE_RATE),
                             resampling_step("output", ENGINE_RATE, rate)) if s]
        return {"device_rate": int(rate), "engine_rate": ENGINE_RATE, "needs_approval": bool(steps),
                "resampling": steps, "summary": rate_summary(rate, ENGINE_RATE, rate)}

    # ------------------------------------------------------------ start / stop
    def start(self, params: StartParams) -> None:
        params.validate()
        with self._lock:
            if self.state == "running":
                raise SessionConflict("already_running", "the session is already running; stop it first")
            routes = [Route(ins, outs, self.configs[i]) for i, (ins, outs) in enumerate(ROUTINGS[params.routing])]
            cin = 2 if params.routing in ("R", "LR", "duplex") else 1
            cout = 2
            try:
                pipe = LivePipeline(routes, params.rate, cin, cout, block_size=params.block_size,
                                    allow_resample=params.allow_resample)
            except ResampleNotAllowed as e:
                raise SessionConflict("resample_not_allowed", str(e)) from None
            pipe.muted = self._muted
            pipe.test_tone_hz = self._tone
            backend = self._make_backend(params, cin, cout)
            try:
                pipe.start()
                backend.start(pipe.callback)
            except AudioBackendError as e:
                pipe.stop()
                self.state, self.error = "error", str(e)
                raise
            self.pipe, self.backend, self.params = pipe, backend, params
            self.state, self.error, self.started_at = "running", None, time.monotonic()

    def _make_backend(self, p: StartParams, cin: int, cout: int):
        if self.backend_factory is not None:
            return self.backend_factory(p, cin, cout)
        if p.input_device == SIMULATED:
            fb = FakeBackend(p.rate, cin, cout, p.block_size)
            start = fb.start
            fb.start = lambda cb: start(cb, realtime=True)
            return fb
        from ..audio.backend import SoundDeviceBackend, resolve_device
        return SoundDeviceBackend(resolve_device(p.input_device, "input"),
                                  resolve_device(p.output_device, "output"),
                                  p.rate, cin, cout, p.block_size, p.latency)

    def stop(self) -> None:
        with self._lock:
            if self.backend is not None:
                self.backend.stop()
            if self.pipe is not None:
                self.pipe.stop()
            self.backend = self.pipe = None
            if self.state == "running":
                self.state = "stopped"

    def reset(self) -> None:
        """Restarts the engines with the current configuration (fresh fading realisation from the seed)."""
        with self._lock:
            running = self.state == "running"
            self.stop()
            self.state, self.error = "stopped", None
            if running:
                self.start(self.params)

    # ------------------------------------------------------------ output control
    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)
            if self.pipe is not None:
                self.pipe.muted = self._muted

    def set_tone(self, hz: Optional[float]) -> None:
        if hz is not None and not 20 <= hz <= 10000:
            raise ConfigError("test tone must be 20..10000 Hz")
        with self._lock:
            self._tone = hz
            if self.pipe is not None:
                self.pipe.test_tone_hz = hz

    # ------------------------------------------------------------ telemetry
    def snapshot(self, spectrum: bool = True) -> dict:
        with self._lock:
            pipe = self.pipe
            out = {"state": self.state, "error": self.error, "muted": self._muted, "test_tone_hz": self._tone,
                   "generation": self.generation, "params": vars(self.params).copy(),
                   "configs": [c.to_dict() for c in self.configs],
                   "uptime_s": round(time.monotonic() - self.started_at, 1) if pipe and self.started_at else 0.0}
        if pipe is None:
            out["telemetry"] = None
            return out
        tel = pipe.telemetry().to_dict()
        for i, (r, cfg) in enumerate(zip(tel["routes"], self.configs)):
            rt = pipe._rt[i]
            st = (rt.next_engine or rt.engine).status()   # a pending fresh engine already counts
            r["p_ref_dbfs"] = getattr(st, "p_ref_dbfs", None)
            r["calibrated"] = getattr(st, "calibrated", None)
            r["seed"] = cfg.seed
            r["snr_measured_db_3khz"] = snr_ref_3khz(r["snr_measured_db"], cfg.bandwidth_hz)
            r["snr_target_db_3khz"] = snr_ref_3khz(cfg.snr_db, cfg.bandwidth_hz)
        out["telemetry"] = tel
        if spectrum:
            x_in, x_out = pipe.taps(0)
            out["spectrum"] = {"fft_n": FFT_N, "window": "hann", "fs": ENGINE_RATE,
                               "bin_hz": ENGINE_RATE / FFT_N, "tap": "core input (CH1 + CH2) and CH1 OUT of route 0 at 44.1 kHz",
                               "input_dbfs": spectrum_dbfs(x_in), "output_dbfs": spectrum_dbfs(x_out)}
        return out
