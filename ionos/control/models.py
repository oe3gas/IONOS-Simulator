"""Validated channel configuration (schema version 1).

Value ranges per specification section 2 and firmware 2.06
(ParseSimMode/ApplySimParameter). Invalid values raise ConfigError; nothing
is ever corrected silently.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Optional

CHANNELS = ("WGN", "MPG", "MPM", "MPP", "MPD")
CHANNEL_INDEX = {name: i for i, name in enumerate(CHANNELS)}
GAIN_LEVELS = (0.0, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0)
RATES_HZ = tuple(round(10 * g, 6) for g in GAIN_LEVELS)          # 0 .. 20 Hz
FM_DEVIATIONS_HZ = tuple(round(100 * g, 6) for g in GAIN_LEVELS)  # 0 .. 200 Hz


class ConfigError(ValueError):
    """Invalid parameter (reported by the API as HTTP 422 later on)."""


@dataclass(frozen=True)
class ChannelConfig:
    schema_version: int = 1
    profile: str = "compatibility"
    channel: str = "WGN"
    paths: int = 2
    bandwidth_hz: int = 3000
    snr_db: int = 10
    fade_depth_db: int = 0
    fade_rate_hz: float = 0.0
    offset_hz: int = 0
    fm_deviation_hz: float = 0.0
    fm_rate_hz: float = 0.0
    # Gain steps as index into GAIN_LEVELS. Input: 100*L, output: L.
    # Original default {4,4,7,7} (input x10 for ~100 mV p-p hardware levels);
    # for software with normalized +-1 signals, index 1 (x1) is the neutral value.
    ch1_in_level: int = 1
    ch2_in_level: int = 1
    ch1_out_level: int = 7
    ch2_out_level: int = 7
    # Scientific only: reference power of the wanted signal as RMS in dBFS (in the
    # measurement band, before the channel). None = automatic calibration over the first
    # calibration_s seconds that contain signal.
    signal_rms_dbfs: Optional[float] = None
    calibration_s: float = 2.0
    # Scientific only: what the SNR refers to. "rms": long-term average signal power.
    # "peak" ("equal peak power"): the power of a sine with the signal's peak amplitude,
    # A_peak^2 / 2, so that modems with a high crest factor are not favoured.
    snr_reference: str = "rms"
    # Scientific, snr_reference="peak": peak amplitude of the wanted signal in dBFS (in the
    # measurement band, before the channel). None = measured during calibration_s, then frozen.
    signal_peak_dbfs: Optional[float] = None
    # Scientific only: user-defined paths as a tuple of dicts with the keys
    # delay_ms, power_db, spread_hz (2-sigma width) and optionally shift_hz.
    custom_paths: Optional[tuple] = None
    seed: Optional[int] = 42          # None = original seeds (random() seed 0, noise seed 1)
    startup: str = "warm"             # "warm": 128 Doppler updates in advance; "original": cold FIR state
    noise_enabled: bool = True        # for tests/measurements only (False = noise branch off)
    sample_rate_hz: int = 44100
    block_size: int = 256

    def validate(self) -> "ChannelConfig":
        def need(cond, msg):
            if not cond:
                raise ConfigError(msg)

        need(self.schema_version == 1, "schema_version must be 1")
        need(self.profile in ("compatibility", "scientific"), "profile: compatibility or scientific")
        if self.profile == "compatibility":
            self._validate_compat(need)
        else:
            self._validate_scientific(need)
        for name in ("ch1_in_level", "ch2_in_level", "ch1_out_level", "ch2_out_level"):
            v = getattr(self, name)
            need(isinstance(v, int) and 0 <= v < len(GAIN_LEVELS), f"{name}: Index 0..8")
        need(self.seed is None or (isinstance(self.seed, int) and self.seed >= 0),
             "seed: integer >= 0 or None")
        need(self.startup in ("warm", "original"), "startup: warm or original")
        need(self.sample_rate_hz == 44100,
             "the DSP cores run at 44100 Hz; resampling comes with the audio adapter (step 5)")
        need(128 <= self.block_size <= 1024, "block_size: 128..1024")
        return self

    def _validate_compat(self, need):
        need(self.channel in CHANNELS, f"channel must be one of {CHANNELS}")
        need(self.paths in (2, 4), "paths must be 2 or 4")
        need(self.bandwidth_hz in (3000, 6000), "bandwidth_hz must be 3000 or 6000")
        need(isinstance(self.snr_db, int) and -40 <= self.snr_db <= 40,
             "snr_db: integer -40..40 (compatibility)")
        need(isinstance(self.fade_depth_db, int) and 0 <= self.fade_depth_db <= 40,
             "fade_depth_db: integer 0..40")
        need(_in_set(self.fade_rate_hz, RATES_HZ), f"fade_rate_hz must be one of {RATES_HZ}")
        need(isinstance(self.offset_hz, int) and -200 <= self.offset_hz <= 200,
             "offset_hz: integer -200..200")
        need(_in_set(self.fm_deviation_hz, FM_DEVIATIONS_HZ),
             f"fm_deviation_hz must be one of {FM_DEVIATIONS_HZ}")
        need(_in_set(self.fm_rate_hz, RATES_HZ), f"fm_rate_hz must be one of {RATES_HZ}")
        if self.channel != "WGN":
            need(self.offset_hz == 0 and self.fm_deviation_hz == 0,
                 "in the compatibility profile offset/FM exist only for WGN")
        need(self.custom_paths is None, "custom_paths is only available in the scientific profile")
        need(self.signal_rms_dbfs is None, "signal_rms_dbfs is only available in the scientific profile")
        need(self.snr_reference == "rms",
             "snr_reference 'peak' (equal peak power) is only available in the scientific profile")
        need(self.signal_peak_dbfs is None, "signal_peak_dbfs is only available in the scientific profile")

    def _validate_scientific(self, need):
        need(self.channel in CHANNELS + ("CUSTOM",), f"channel must be one of {CHANNELS} or CUSTOM")
        need((self.channel == "CUSTOM") == (self.custom_paths is not None),
             "channel is CUSTOM exactly when custom_paths is set")
        if self.channel != "CUSTOM":
            need(self.paths in (2, 4), "paths must be 2 or 4")
        need(self.bandwidth_hz in (3000, 6000), "bandwidth_hz must be 3000 or 6000")
        need(_num(self.snr_db) and -40 <= self.snr_db <= 40, "snr_db: -40..40")
        need(_num(self.fade_depth_db) and 0 <= self.fade_depth_db <= 40, "fade_depth_db: 0..40")
        need(_num(self.fade_rate_hz) and 0 <= self.fade_rate_hz <= 20, "fade_rate_hz: 0..20")
        need(_num(self.offset_hz) and -200 <= self.offset_hz <= 200, "offset_hz: -200..200")
        need(_num(self.fm_deviation_hz) and 0 <= self.fm_deviation_hz <= 200, "fm_deviation_hz: 0..200")
        need(_num(self.fm_rate_hz) and 0 <= self.fm_rate_hz <= 20, "fm_rate_hz: 0..20")
        need(self.signal_rms_dbfs is None or (_num(self.signal_rms_dbfs) and -100 <= self.signal_rms_dbfs <= 0),
             "signal_rms_dbfs: -100..0 dBFS or None")
        need(_num(self.calibration_s) and 0.1 <= self.calibration_s <= 60, "calibration_s: 0.1..60")
        need(self.snr_reference in ("rms", "peak"), "snr_reference: rms or peak")
        need(self.signal_peak_dbfs is None or (_num(self.signal_peak_dbfs) and -100 <= self.signal_peak_dbfs <= 0),
             "signal_peak_dbfs: -100..0 dBFS or None")
        need(self.snr_reference == "peak" or self.signal_peak_dbfs is None,
             "signal_peak_dbfs needs snr_reference='peak'")
        need(self.snr_reference == "rms" or self.signal_rms_dbfs is None,
             "signal_rms_dbfs needs snr_reference='rms' (use signal_peak_dbfs for 'peak')")
        need(self.startup == "warm", "scientific always starts settled (startup=warm)")
        if self.custom_paths is not None:
            need(isinstance(self.custom_paths, (tuple, list)) and 1 <= len(self.custom_paths) <= 8,
                 "custom_paths: 1 to 8 paths")
            for p in self.custom_paths:
                need(isinstance(p, dict) and set(p) <= {"delay_ms", "power_db", "spread_hz", "shift_hz"}
                     and {"delay_ms", "power_db", "spread_hz"} <= set(p), "path: delay_ms, power_db, spread_hz[, shift_hz]")
                need(_num(p["delay_ms"]) and 0 <= p["delay_ms"] <= 20, "delay_ms: 0..20")
                need(_num(p["power_db"]) and -40 <= p["power_db"] <= 0, "power_db: -40..0 (relative)")
                need(_num(p["spread_hz"]) and 0 <= p["spread_hz"] <= 20, "spread_hz: 0..20")
                need(_num(p.get("shift_hz", 0.0)) and -50 <= p.get("shift_hz", 0.0) <= 50, "shift_hz: -50..50")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ChannelConfig":
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ConfigError(f"unknown fields: {sorted(unknown)}")
        return cls(**data).validate()

    def with_changes(self, **changes) -> "ChannelConfig":
        return replace(self, **changes).validate()


def _in_set(value, allowed) -> bool:
    try:
        return any(abs(float(value) - a) < 1e-3 for a in allowed)
    except (TypeError, ValueError):
        return False


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v


def level_index(value: float, allowed) -> int:
    for i, a in enumerate(allowed):
        if abs(float(value) - a) < 1e-3:
            return i
    raise ConfigError(f"{value} not in {allowed}")
