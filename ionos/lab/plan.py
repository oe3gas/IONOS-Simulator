"""Test plan for modem comparisons: what is run, in which order, with which payloads and limits."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ..control.models import CHANNELS, ChannelConfig, ConfigError

# Payload per SNR as in common modem comparisons: small payloads where the modem is slow
DEFAULT_PAYLOADS = {-10: 256, -5: 256, 0: 2048, 5: 4096, 10: 8192, 15: 16384, 20: 32768, 25: 49152, 30: 65536}
CHANNEL_TITLES = {"WGN": "WGN (no fading)", "MPG": "MPG (ITU good)", "MPM": "MPM (ITU moderate)",
                  "MPP": "MPP (ITU poor)", "MPD": "MPD (disturbed, IONOS)"}


@dataclass
class Endpoint:
    host: str = "127.0.0.1"
    port: int = 8515
    data_port: Optional[int] = None


@dataclass
class ModemSpec:
    name: str = "ARDOP"
    type: str = "ardop"                 # ardop, vara (VARA HF), fake (tests and demos)
    a: Endpoint = field(default_factory=Endpoint)                       # calling station
    b: Endpoint = field(default_factory=lambda: Endpoint(port=8517))    # answering station
    call_a: str = "TEST1"
    call_b: str = "TEST2"
    arqbw: str = "2000MAX"              # ARDOP only
    vara_bw: int = 2300                 # VARA HF only: 500, 2300 or 2750 Hz
    fake_protocol: str = "ardop"        # fake only: which host protocol the fake TNCs speak
    call_repeats: int = 5
    arq_timeout_s: int = 120
    time_scale: float = 1.0             # fake modems only: how much faster than real time

    @staticmethod
    def from_dict(d: dict) -> "ModemSpec":
        d = dict(d)
        for k in ("a", "b"):
            if isinstance(d.get(k), dict):
                d[k] = Endpoint(**d[k])
        return ModemSpec(**d)


@dataclass
class TestPlan:
    __test__ = False                    # not a pytest test class
    modems: List[ModemSpec] = field(default_factory=lambda: [ModemSpec()])
    channels: List[str] = field(default_factory=lambda: ["WGN", "MPG", "MPM", "MPP"])
    snr_db: List[float] = field(default_factory=lambda: [30, 25, 20, 15, 10, 5, 0, -5, -10])
    seeds: List[int] = field(default_factory=lambda: [1, 2, 3, 4, 5, 6])
    paths: int = 2
    bandwidth_hz: int = 3000
    profile: str = "scientific"
    snr_reference: str = "peak"         # equal peak power
    payload_bytes: Dict[str, int] = field(default_factory=lambda: {str(k): v for k, v in DEFAULT_PAYLOADS.items()})
    connect_timeout_s: float = 120.0
    # run limit: base + payload / min_rate (a run that does not finish in time counts with its time)
    run_timeout_base_s: float = 120.0
    run_timeout_min_rate_bps: float = 40.0
    settle_s: float = 3.0
    reverse_seed_offset: int = 1000     # seed of the B->A channel = seed + offset
    signal_peak_dbfs: Optional[Dict[str, float]] = None   # {"a_to_b": -6, "b_to_a": -6}; None = calibrate
    # how the two one-way channels are controlled (see ionos/lab/control.py)
    control: Dict[str, object] = field(default_factory=lambda: {
        "type": "http", "a_to_b": "http://127.0.0.1:8765", "b_to_a": "http://127.0.0.1:8766"})
    title: str = ""
    notes: str = ""

    # ------------------------------------------------------------ helpers
    def validate(self) -> "TestPlan":
        if not self.modems:
            raise ConfigError("the plan needs at least one modem")
        names = [m.name for m in self.modems]
        if len(set(names)) != len(names):
            raise ConfigError("modem names must be unique")
        for ch in self.channels:
            if ch not in CHANNELS:
                raise ConfigError(f"unknown channel {ch!r}")
        for m in self.modems:
            if m.type not in ("ardop", "vara", "fake"):
                raise ConfigError(f"modem {m.name}: type must be 'ardop', 'vara' or 'fake'")
            if m.vara_bw not in (500, 2300, 2750):
                raise ConfigError(f"modem {m.name}: vara_bw must be 500, 2300 or 2750")
            if m.fake_protocol not in ("ardop", "vara"):
                raise ConfigError(f"modem {m.name}: fake_protocol must be 'ardop' or 'vara'")
        if self.control.get("type") not in ("http", "local", "fake"):
            raise ConfigError("control.type must be http, local or fake")
        for m in self.modems:
            if m.type == "fake" and self.control.get("type") != "fake":
                raise ConfigError(f"modem {m.name}: fake modems need control type 'fake'")
            if m.type != "fake" and self.control.get("type") == "fake":
                raise ConfigError(f"modem {m.name}: a real modem needs a real channel (control http or local)")
            if m.type != "fake" and m.time_scale != 1.0:
                raise ConfigError(f"modem {m.name}: time_scale is only for fake modems")
        if not self.seeds or not self.snr_db:
            raise ConfigError("seeds and snr_db must not be empty")
        for s in self.snr_db:
            self.payload_for(s)
        self.channel_config(self.channels[0], self.snr_db[0], self.seeds[0])   # validates profile etc.
        return self

    def payload_for(self, snr: float) -> int:
        table = {float(k): int(v) for k, v in self.payload_bytes.items()}
        if float(snr) in table:
            return table[float(snr)]
        lower = [k for k in table if k <= float(snr)]
        if not lower:
            raise ConfigError(f"no payload size for {snr} dB (payload_bytes)")
        return table[max(lower)]

    def run_timeout(self, payload: int) -> float:
        return self.run_timeout_base_s + payload / self.run_timeout_min_rate_bps

    def channel_config(self, channel: str, snr: float, seed: int, peak_dbfs: Optional[float] = None) -> ChannelConfig:
        d = dict(profile=self.profile, channel=channel, paths=self.paths, bandwidth_hz=self.bandwidth_hz,
                 snr_db=int(snr) if self.profile == "compatibility" else float(snr), seed=int(seed))
        if self.profile == "scientific":
            d["snr_reference"] = self.snr_reference
            if peak_dbfs is not None and self.snr_reference == "peak":
                d["signal_peak_dbfs"] = float(peak_dbfs)
        return ChannelConfig.from_dict(d)

    def runs(self) -> List[dict]:
        """All runs in execution order: per modem, channel, SNR (high to low), seed."""
        out = []
        for m in self.modems:
            for ch in self.channels:
                for snr in self.snr_db:
                    for seed in self.seeds:
                        out.append({"modem": m.name, "channel": ch, "paths": self.paths, "snr_db": snr,
                                    "seed": seed, "payload_bytes": self.payload_for(snr)})
        return out

    def estimated_duration_s(self, rate_bps: Optional[Dict[float, float]] = None) -> float:
        """Rough real-time estimate: connect + payload at an assumed rate (or the timeout) + settle."""
        total = 0.0
        scale = {m.name: m.time_scale for m in self.modems}
        for r in self.runs():
            p = r["payload_bytes"]
            rate = (rate_bps or {}).get(float(r["snr_db"]))
            t = 20 + p / rate if rate else min(self.run_timeout(p), 30 + p / 300)
            total += (t + self.settle_s) / scale.get(r["modem"], 1.0)
        return total

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "TestPlan":
        d = dict(d)
        d["modems"] = [ModemSpec.from_dict(m) for m in d.get("modems", [asdict(ModemSpec())])]
        unknown = set(d) - set(TestPlan.__dataclass_fields__)
        if unknown:
            raise ConfigError(f"unknown plan fields: {sorted(unknown)}")
        return TestPlan(**d).validate()

    @staticmethod
    def load(path) -> "TestPlan":
        return TestPlan.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
