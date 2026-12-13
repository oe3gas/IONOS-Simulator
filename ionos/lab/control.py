"""Channel control for modem tests: sets channel, SNR and seed per direction before each run.

A modem test uses two one-way channels, A->B and B->A, each its own simulator
route. Three implementations:

* HttpControl  - two running `ionos serve` instances (one per direction), controlled
                 over their loopback API; devices are chosen in their web GUI.
* LocalControl - two live sessions inside the test process; devices come from the plan.
* FakeControl  - no audio; stores the settings so the fake TNC pair can read them.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Dict, Optional
from urllib.parse import urlparse

from ..control.models import ChannelConfig, ConfigError

DIRECTIONS = ("a_to_b", "b_to_a")


class ControlError(RuntimeError):
    pass


class ChannelControl:
    kind = "base"

    def open(self) -> "ChannelControl":
        return self

    def close(self) -> None:
        pass

    def configure(self, direction: str, cfg: ChannelConfig) -> None:
        """Applies cfg to one direction and restarts its engine from the seed."""
        raise NotImplementedError

    def status(self, direction: str) -> dict:
        """Route telemetry: snr_measured_db, p_ref_dbfs, calibrated, clip counts, ..."""
        raise NotImplementedError

    def levels(self, direction: str) -> dict:
        """RMS level at the simulator input and output in dBFS (None = no signal or not known)."""
        return {"in_dbfs": None, "out_dbfs": None, "clipped": None, **{k: None for k in GLITCH_COUNTERS}}

    def describe(self) -> dict:
        return {"type": self.kind}


class FakeControl(ChannelControl):
    kind = "fake"

    def __init__(self):
        self.configs: Dict[str, Optional[ChannelConfig]] = {d: None for d in DIRECTIONS}

    def configure(self, direction: str, cfg: ChannelConfig) -> None:
        self.configs[direction] = cfg.validate()

    def status(self, direction: str) -> dict:
        cfg = self.configs[direction]
        peak = cfg.signal_peak_dbfs if cfg else None
        return {"snr_measured_db": cfg.snr_db if cfg else None,
                "p_ref_dbfs": -9.01 if peak is None else peak - 3.01, "calibrated": True}


class HttpControl(ChannelControl):
    kind = "http"

    def __init__(self, urls: Dict[str, str], route: int = 0, timeout: float = 5.0):
        for d in DIRECTIONS:
            if d not in urls:
                raise ConfigError(f"control: URL for {d} missing")
            u = urlparse(urls[d])
            if u.scheme not in ("http", "https") or not u.hostname:
                raise ConfigError(f"control: {urls[d]!r} is not an http URL")
        if urls["a_to_b"].rstrip("/") == urls["b_to_a"].rstrip("/"):
            raise ConfigError("control: A->B and B->A need two simulator instances (two URLs)")
        self.urls = {d: urls[d].rstrip("/") for d in DIRECTIONS}
        self.route, self.timeout = route, timeout

    def _call(self, direction: str, method: str, path: str, body: Optional[dict] = None) -> dict:
        req = urllib.request.Request(self.urls[direction] + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise ControlError(f"{direction}: {method} {path} -> HTTP {e.code}: {e.read().decode(errors='replace')}") from None
        except OSError as e:
            raise ControlError(f"{direction}: simulator at {self.urls[direction]} not reachable ({e})") from None

    def open(self) -> "HttpControl":
        for d in DIRECTIONS:
            st = self._call(d, "GET", "/api/v1/status")
            if st.get("state") != "running":
                raise ControlError(f"{d}: the simulator at {self.urls[d]} is not running; start it in its web GUI")
            if st.get("muted"):
                self._call(d, "POST", "/api/v1/mute", {"muted": False})
        return self

    def configure(self, direction: str, cfg: ChannelConfig) -> None:
        self._call(direction, "PUT", f"/api/v1/config?route={self.route}&fresh=true", cfg.to_dict())

    def status(self, direction: str) -> dict:
        tel = self._call(direction, "GET", "/api/v1/status").get("telemetry") or {}
        routes = tel.get("routes") or [{}]
        return routes[min(self.route, len(routes) - 1)]

    def levels(self, direction: str) -> dict:
        tel = self._call(direction, "GET", "/api/v1/status").get("telemetry") or {}
        return _levels(tel)

    def describe(self) -> dict:
        return {"type": self.kind, **self.urls}


class LocalControl(ChannelControl):
    """Two live sessions in this process, one per direction, each with its own devices."""
    kind = "local"

    # Both directions run in one Python process. Small blocks with "low" latency gave dropouts of up to
    # half the samples in a VM (DSP load 3-4x real time, hundreds of xruns); 1024 / "high" gave none.
    DEFAULT_BLOCK = 1024
    DEFAULT_LATENCY = "high"

    def __init__(self, devices: Dict[str, dict], rate: int = 44100, allow_resample: bool = False,
                 block_size: int = DEFAULT_BLOCK, backend_factory=None, latency=DEFAULT_LATENCY):
        if not (latency in ("low", "high") or (isinstance(latency, (int, float)) and 0 < latency <= 2)):
            raise ConfigError("control: latency must be 'low', 'high' or seconds (0..2)")
        from ..api.session import LiveSession, StartParams
        self.params = {}
        for d in DIRECTIONS:
            dev = devices.get(d)
            if not dev or "input" not in dev or "output" not in dev:
                raise ConfigError(f"control: devices.{d} needs 'input' and 'output'")
            self.params[d] = StartParams(input_device=dev["input"], output_device=dev["output"], rate=rate,
                                         block_size=block_size, routing="L",
                                         allow_resample=allow_resample, latency=latency).validate()
        self.sessions = {d: LiveSession(backend_factory=backend_factory) for d in DIRECTIONS}

    def open(self) -> "LocalControl":
        from ..api.session import SessionConflict
        try:
            for d in DIRECTIONS:
                self.sessions[d].start(self.params[d])
                self.sessions[d].set_muted(False)
        except SessionConflict as e:
            self.close()
            raise ControlError(f"control: {e}") from None
        except Exception:
            self.close()
            raise
        return self

    def close(self) -> None:
        for s in self.sessions.values():
            s.stop()

    def configure(self, direction: str, cfg: ChannelConfig) -> None:
        self.sessions[direction].set_config(0, cfg.to_dict(), fresh=True)

    def status(self, direction: str) -> dict:
        tel = self.sessions[direction].snapshot(spectrum=False).get("telemetry") or {}
        return (tel.get("routes") or [{}])[0]

    def levels(self, direction: str) -> dict:
        return _levels(self.sessions[direction].snapshot(spectrum=False).get("telemetry") or {})

    def describe(self) -> dict:
        return {"type": self.kind, "rate": self.params["a_to_b"].rate,
                "block_size": self.params["a_to_b"].block_size, "latency": self.params["a_to_b"].latency,
                **{d: {"input": p.input_device, "output": p.output_device} for d, p in self.params.items()}}


def _levels(tel: dict) -> dict:
    def first(key):
        v = tel.get(key) or [None]
        return v[0] if isinstance(v, list) and v else None
    return {"in_dbfs": first("input_rms_dbfs"), "out_dbfs": first("output_rms_dbfs"),
            "clipped": tel.get("clipped_samples"),
            **{k: tel.get(k) for k in GLITCH_COUNTERS}}


# telemetry counters that mean lost or repaired audio (dropouts): a run with any of them is suspect
GLITCH_COUNTERS = ("callback_xruns", "input_overflow_frames", "output_underflow_frames",
                   "drift_dropped_frames", "drift_inserted_frames")


def make_control(spec: dict, backend_factory=None) -> ChannelControl:
    kind = (spec or {}).get("type", "http")
    if kind == "fake":
        return FakeControl()
    if kind == "http":
        return HttpControl({d: spec.get(d) for d in DIRECTIONS if spec.get(d)}, route=int(spec.get("route", 0)))
    if kind == "local":
        return LocalControl(spec.get("devices", {}), rate=int(spec.get("rate", 44100)),
                            allow_resample=bool(spec.get("allow_resample", False)),
                            block_size=int(spec.get("block_size", LocalControl.DEFAULT_BLOCK)),
                            latency=spec.get("latency", LocalControl.DEFAULT_LATENCY),
                            backend_factory=backend_factory)
    raise ConfigError(f"control type must be http, local or fake, not {kind!r}")
