"""Live processing: audio callback <-> ring buffers <-> DSP worker <-> channel engines.

The audio callback (`LivePipeline.callback`) only copies frames between the
device buffers and two ring buffers: no locks, logging, allocation-heavy work
or file access. A worker thread takes fixed-size blocks from the input ring,
runs the routes (resample to 44.1 kHz -> engine -> resample to the device
rate) and writes the result to the output ring.

A route connects device input channels to one channel engine and that
engine's output to device output channels. Examples:

* one-way:   Route(inputs="L", outputs=(0,))            modem A -> sim -> modem B
* duplex:    Route("L", (0,)) and Route("R", (1,)), two engines with their own seeds
* original half-duplex: Route(inputs="LR", outputs=(0, 1)) mixes L and R like the
  hardware and sends the same channel signal to both outputs

Clock drift between separate input and output devices is handled by buffer-level
control in the worker: if the output ring holds more than `high_water` frames,
processed frames are dropped; if it falls below `low_water`, silence is inserted.
Both are counted. Nothing is buffered without limit.
"""
from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass, field
from typing import List, Optional, Sequence

import numpy as np

from ..control.models import ChannelConfig
from ..dsp.channel import create_engine
from ..dsp.resample import Resampler, resampling_step
from .ringbuffer import RingBuffer

ENGINE_RATE = 44100
# -12.7 dBFS RMS: the level at which the Compatibility SNR equals its target (3 kHz)
TEST_TONE_AMPLITUDE = float(np.sqrt(2) * 10 ** (-12.7 / 20))


class ResampleNotAllowed(ValueError):
    """The device rate differs from the engine rate and resampling was not approved."""


@dataclass
class Route:
    inputs: str = "L"                 # "L", "R" or "LR" (L->CH1, R->CH2, mixed like the original)
    outputs: Sequence[int] = (0,)     # device output channels that receive CH1 OUT
    config: ChannelConfig = field(default_factory=ChannelConfig)

    def validate(self, in_channels: int, out_channels: int) -> "Route":
        if self.inputs not in ("L", "R", "LR"):
            raise ValueError("route inputs must be 'L', 'R' or 'LR'")
        need = 2 if self.inputs in ("R", "LR") else 1
        if in_channels < need:
            raise ValueError(f"route needs {need} input channel(s), the device has {in_channels}")
        if not self.outputs or any(not 0 <= c < out_channels for c in self.outputs):
            raise ValueError(f"route outputs must be channel numbers 0..{out_channels - 1}")
        self.config.validate()
        return self


@dataclass
class Telemetry:
    running: bool
    muted: bool
    device_rate: int
    block_size: int
    blocks_processed: int
    input_rms_dbfs: List[Optional[float]]
    output_rms_dbfs: List[Optional[float]]
    output_peak: float
    clipped_samples: int
    input_overflow_frames: int
    output_underflow_frames: int
    drift_dropped_frames: int
    drift_inserted_frames: int
    callback_xruns: int
    latency_ms: float
    dsp_load: float                   # DSP time / audio time of the last blocks
    routes: List[dict]
    latency_breakdown_ms: dict = field(default_factory=dict)
    engine_rate: int = ENGINE_RATE
    resampling: List[dict] = field(default_factory=list)   # every active rate conversion

    def to_dict(self) -> dict:
        return asdict(self)


def _dbfs(power: float) -> Optional[float]:
    return None if power <= 1e-12 else float(10 * np.log10(power))


class _RouteRuntime:
    PRIME = 128
    TAP = 1024

    def __init__(self, route: Route, device_rate: int):
        self.route = route
        self.engine = create_engine(route.config)
        self.res_in = [Resampler(device_rate, ENGINE_RATE) for _ in range(2)]
        self.res_out = Resampler(ENGINE_RATE, device_rate)
        # Device-rate output not yet emitted. It is primed with a fixed delay so that
        # the +-1 frame jitter of the resampled block lengths never starves the output.
        self.pending = np.zeros(self.PRIME)
        self.underruns = 0
        # last TAP samples at 44.1 kHz before and after the engine (CH1 IN mix, CH1 OUT),
        # for the spectrum display; read by the telemetry thread, written by the worker
        self.tap_in = np.zeros(self.TAP)
        self.tap_out = np.zeros(self.TAP)
        self.next_engine = None

    def process(self, block: np.ndarray, n_out: int) -> np.ndarray:
        if self.next_engine is not None:
            self.engine, self.next_engine = self.next_engine, None
        r = self.route
        if r.inputs == "L":
            src = [block[:, 0], None]
        elif r.inputs == "R":
            src = [block[:, 1], None]
        else:
            src = [block[:, 0], block[:, 1]]
        x0 = self.res_in[0].process(src[0])
        x1 = self.res_in[1].process(src[1]) if src[1] is not None else np.zeros_like(x0)
        n = min(len(x0), len(x1))
        xin = np.stack([x0[:n], x1[:n]], axis=1)
        y = self.engine.process(xin)[:, 0]
        if n:
            self.tap_in = np.concatenate([self.tap_in, xin[:, 0] + xin[:, 1]])[-self.TAP:]
            self.tap_out = np.concatenate([self.tap_out, y])[-self.TAP:]
        self.pending = np.concatenate([self.pending, self.res_out.process(y)])
        out = self.pending[:n_out]
        self.pending = self.pending[len(out):]
        if len(out) < n_out:  # should not happen after priming; pad and count
            self.underruns += n_out - len(out)
            out = np.concatenate([out, np.zeros(n_out - len(out))])
        return out


class LivePipeline:
    def __init__(self, routes: Sequence[Route], device_rate: int, in_channels: int, out_channels: int,
                 block_size: int = 256, ring_blocks: int = 16, target_blocks: int = 3,
                 allow_resample: bool = False):
        if not 32 <= block_size <= 4096:
            raise ValueError("block_size must be 32..4096 frames")
        if int(device_rate) != ENGINE_RATE and not allow_resample:
            raise ResampleNotAllowed(
                f"resampling needed but not allowed: device rate {int(device_rate)} Hz, engine {ENGINE_RATE} Hz."
                f" Set the device to {ENGINE_RATE} Hz or allow resampling explicitly (--allow-resample).")
        self.device_rate = int(device_rate)
        self.in_channels, self.out_channels = int(in_channels), int(out_channels)
        self.block_size = int(block_size)
        self.routes = [r.validate(in_channels, out_channels) for r in routes]
        if not self.routes:
            raise ValueError("at least one route is needed")
        self.in_ring = RingBuffer(block_size * ring_blocks, in_channels)
        self.out_ring = RingBuffer(block_size * ring_blocks, out_channels)
        self.target = block_size * target_blocks
        self.low_water = block_size
        self.high_water = block_size * (target_blocks + 3)
        self.out_ring.write(np.zeros((self.target, out_channels), np.float32))  # pre-fill
        self._rt = [_RouteRuntime(r, device_rate) for r in self.routes]
        self.muted = True             # start muted until deliberately enabled
        self.test_tone_hz: Optional[float] = None
        self._tone_phase = 0.0
        self.callback_xruns = 0
        self.blocks_processed = 0
        self.drift_dropped = 0
        self.drift_inserted = 0
        self.clipped = 0
        self._in_pow = np.zeros(in_channels)
        self._out_pow = np.zeros(out_channels)
        self._out_peak = 0.0
        self._load = 0.0
        self._running = False
        self._thread: Optional[threading.Thread] = None

    @property
    def resampling(self) -> List[dict]:
        """The rate conversions this pipeline performs (empty at a 44.1 kHz device rate)."""
        return [st for st in (resampling_step("input", self.device_rate, ENGINE_RATE),
                              resampling_step("output", ENGINE_RATE, self.device_rate)) if st]

    # ------------------------------------------------------------ audio callback
    def callback(self, indata: Optional[np.ndarray], outdata: Optional[np.ndarray], frames: int,
                 status_flags: bool = False) -> None:
        """Called by the audio backend. Copies only; never blocks."""
        if status_flags:
            self.callback_xruns += 1
        if indata is not None:
            self.in_ring.write(indata)
        if outdata is not None:
            outdata[:] = self.out_ring.read(frames)

    # ------------------------------------------------------------ worker
    def _tone(self, n: int) -> np.ndarray:
        k = np.arange(n)
        ph = self._tone_phase + 2 * np.pi * self.test_tone_hz * k / self.device_rate
        self._tone_phase = float((ph[-1] + 2 * np.pi * self.test_tone_hz / self.device_rate) % (2 * np.pi))
        return TEST_TONE_AMPLITUDE * np.sin(ph)

    def step(self) -> bool:
        """Processes one block if enough input is available. Returns True if it did."""
        if self.in_ring.available < self.block_size:
            return False
        t0 = time.perf_counter()
        block = self.in_ring.read(self.block_size).astype(np.float64)
        if self.test_tone_hz:
            block[:, 0] = self._tone(self.block_size)   # tone on the left input only (CH1)
            block[:, 1:] = 0.0
        out = np.zeros((self.block_size, self.out_channels))
        for rt in self._rt:
            y = rt.process(block, self.block_size)
            for ch in rt.route.outputs:
                out[:, ch] += y
        self.clipped += int(np.count_nonzero(np.abs(out) > 1.0))
        a = 0.2   # smoothing of the level meters
        self._in_pow = (1 - a) * self._in_pow + a * np.mean(block ** 2, axis=0)
        self._out_pow = (1 - a) * self._out_pow + a * np.mean(out ** 2, axis=0)
        self._out_peak = max(self._out_peak * 0.95, float(np.max(np.abs(out))))
        if self.muted:
            out[:] = 0.0
        self._write_with_drift_control(out.astype(np.float32))
        self.blocks_processed += 1
        dt = time.perf_counter() - t0
        self._load = 0.9 * self._load + 0.1 * dt / (self.block_size / self.device_rate)
        return True

    def _write_with_drift_control(self, out: np.ndarray) -> None:
        level = self.out_ring.available
        if level + len(out) > self.high_water:
            drop = min(len(out), level + len(out) - self.target)
            self.drift_dropped += drop
            out = out[drop:]
        elif level < self.low_water:
            pad = self.target - level - len(out)
            if pad > 0:
                self.drift_inserted += pad
                self.out_ring.write(np.zeros((pad, self.out_channels), np.float32))
        self.out_ring.write(out)

    def _run(self) -> None:
        idle = self.block_size / self.device_rate / 4
        while self._running:
            if not self.step():
                time.sleep(idle)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, name="ionos-dsp", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    # ------------------------------------------------------------ control
    def apply_config(self, route_index: int, config: ChannelConfig, fresh: bool = False) -> int:
        """Hands a new configuration to one route; the engine applies it at its next block.
        fresh=True starts a new engine (fading realisation from the seed, new calibration),
        as the modem test lab does before every run."""
        rt = self._rt[route_index]
        config.validate()
        old = rt.route.config
        if fresh or config.profile != old.profile or config.seed != old.seed:
            # a new profile or seed needs a fresh engine (new fading realisation); the worker
            # swaps it in at the next block boundary
            gen = rt.engine.requested_generation + 1
            new = create_engine(config)
            new.requested_generation = new.applied_generation = gen
            rt.engine.requested_generation = gen
            rt.next_engine = new
        else:
            gen = rt.engine.apply_config(config)
            rt.engine.reset_meter()   # measured SNR then refers to the new setting
        rt.route.config = config
        return gen

    def latency_breakdown(self) -> dict:
        """Latency inside the simulator in ms, by stage (worst route). Device drivers and
        virtual cables add their own latency, which the simulator cannot see."""
        rt = max(self._rt, key=lambda r: float(r.engine.latency_samples))
        fs = self.device_rate
        parts = {
            "input_buffer": (self.in_ring.available + self.block_size) / fs,
            "resampler_in": 0.0 if rt.res_in[0].identity else rt.res_in[0].L / fs,
            "engine": float(rt.engine.latency_samples) / ENGINE_RATE,
            "resampler_out": 0.0 if rt.res_out.identity else rt.res_out.L / ENGINE_RATE,
            "route_buffer": len(rt.pending) / fs,
            "output_buffer": self.out_ring.available / fs,
        }
        out = {k: round(v * 1000, 2) for k, v in parts.items()}
        out["total"] = round(sum(parts.values()) * 1000, 2)
        return out

    def taps(self, route_index: int = 0):
        rt = self._rt[route_index]
        return rt.tap_in.copy(), rt.tap_out.copy()

    def telemetry(self) -> Telemetry:
        breakdown = self.latency_breakdown()
        latency_ms = breakdown["total"]
        routes = []
        for rt in self._rt:
            st = rt.engine.status()
            snr = rt.engine.measured_snr_db()
            routes.append({"inputs": rt.route.inputs, "outputs": list(rt.route.outputs),
                           "profile": rt.route.config.profile, "channel": rt.route.config.channel,
                           "snr_target_db": rt.route.config.snr_db,
                           "snr_measured_db": None if snr is None else float(snr),
                           "route_underrun_frames": rt.underruns,
                           "requested_generation": st.requested_generation,
                           "applied_generation": st.applied_generation})
        return Telemetry(self._running, self.muted, self.device_rate, self.block_size,
                         self.blocks_processed, [_dbfs(p) for p in self._in_pow],
                         [_dbfs(p) for p in self._out_pow], float(self._out_peak), self.clipped,
                         self.in_ring.overflow_frames, self.out_ring.underflow_frames,
                         self.drift_dropped, self.drift_inserted, self.callback_xruns,
                         float(latency_ms), float(self._load), routes, breakdown, ENGINE_RATE,
                         self.resampling)
