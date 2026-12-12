"""Validierte Kanal-Konfiguration (Schema-Version 1).

Wertebereiche nach Spezifikation Abschnitt 2 und Firmware 2.06
(ParseSimMode/ApplySimParameter). Ungültige Werte lösen ConfigError aus;
es wird nie still korrigiert.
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
    """Ungültiger Parameter (wird später von der API als HTTP 422 gemeldet)."""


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
    # Gain-Stufen als Index in GAIN_LEVELS. Eingang: 100*L, Ausgang: L.
    # Original-Default {4,4,7,7} (Eingang x10 für ~100 mV p-p Hardwarepegel);
    # für Software mit normierten +-1-Signalen ist Index 1 (x1) der neutrale Wert.
    ch1_in_level: int = 1
    ch2_in_level: int = 1
    ch1_out_level: int = 7
    ch2_out_level: int = 7
    seed: Optional[int] = 42          # None = Original-Startwerte (random() Seed 0, Rauschen Seed 1)
    startup: str = "warm"             # "warm": 128 Doppler-Updates vorab; "original": kalter FIR-Zustand
    noise_enabled: bool = True        # nur für Tests/Messungen (False = Rauschzweig aus)
    sample_rate_hz: int = 44100
    block_size: int = 256

    def validate(self) -> "ChannelConfig":
        def need(cond, msg):
            if not cond:
                raise ConfigError(msg)

        need(self.schema_version == 1, "schema_version muss 1 sein")
        need(self.profile in ("compatibility", "scientific"), "profile: compatibility oder scientific")
        need(self.profile == "compatibility", "profile 'scientific' ist noch nicht implementiert (Schritt 3)")
        need(self.channel in CHANNELS, f"channel muss einer von {CHANNELS} sein")
        need(self.paths in (2, 4), "paths muss 2 oder 4 sein")
        need(self.bandwidth_hz in (3000, 6000), "bandwidth_hz muss 3000 oder 6000 sein")
        need(isinstance(self.snr_db, int) and -40 <= self.snr_db <= 40,
             "snr_db: ganze Zahl -40..40 (Compatibility)")
        need(isinstance(self.fade_depth_db, int) and 0 <= self.fade_depth_db <= 40,
             "fade_depth_db: ganze Zahl 0..40")
        need(_in_set(self.fade_rate_hz, RATES_HZ), f"fade_rate_hz muss einer von {RATES_HZ} sein")
        need(isinstance(self.offset_hz, int) and -200 <= self.offset_hz <= 200,
             "offset_hz: ganze Zahl -200..200")
        need(_in_set(self.fm_deviation_hz, FM_DEVIATIONS_HZ),
             f"fm_deviation_hz muss einer von {FM_DEVIATIONS_HZ} sein")
        need(_in_set(self.fm_rate_hz, RATES_HZ), f"fm_rate_hz muss einer von {RATES_HZ} sein")
        if self.channel != "WGN":
            need(self.offset_hz == 0 and self.fm_deviation_hz == 0,
                 "Offset/FM gibt es im Compatibility-Profil nur bei WGN")
        for name in ("ch1_in_level", "ch2_in_level", "ch1_out_level", "ch2_out_level"):
            v = getattr(self, name)
            need(isinstance(v, int) and 0 <= v < len(GAIN_LEVELS), f"{name}: Index 0..8")
        need(self.seed is None or (isinstance(self.seed, int) and self.seed >= 0),
             "seed: ganze Zahl >= 0 oder None")
        need(self.startup in ("warm", "original"), "startup: warm oder original")
        need(self.sample_rate_hz == 44100,
             "Compatibility-Kern läuft mit 44100 Hz; Resampling folgt mit dem Audio-Adapter (Schritt 5)")
        need(128 <= self.block_size <= 1024, "block_size: 128..1024")
        return self

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ChannelConfig":
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ConfigError(f"unbekannte Felder: {sorted(unknown)}")
        return cls(**data).validate()

    def with_changes(self, **changes) -> "ChannelConfig":
        return replace(self, **changes).validate()


def _in_set(value, allowed) -> bool:
    try:
        return any(abs(float(value) - a) < 1e-3 for a in allowed)
    except (TypeError, ValueError):
        return False


def level_index(value: float, allowed) -> int:
    for i, a in enumerate(allowed):
        if abs(float(value) - a) < 1e-3:
            return i
    raise ConfigError(f"{value} nicht in {allowed}")
