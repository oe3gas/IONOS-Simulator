"""DSP-Kern „IONOS Compatibility“: Nachbildung des Teensy-Audiographen der
Firmware 2.06 (F = src/HFSim_BFD_2_06/HFSim_BFD_2_06.ino).

Aufbau
------
* Der Audiograph (F 184–235) wird Block für Block in der Reihenfolge
  ausgeführt, in der die Firmware die Audio-Objekte anlegt (F 140–181).
  Wie im Teensy-Core (AudioStream::update_all) bekommt ein Objekt, das vor
  seiner Quelle aktualisiert wird, deren Block erst im nächsten Zyklus.
  Diese Blockverzögerungen entstehen hier automatisch.
* Die Steuerlogik aus loop() läuft zwischen zwei Blöcken: Doppler-Updates
  (QuadGauss12/34FIR128, F 590–770, Timer F 2552–2568) und S:N/Fade
  (AdjustS_N, Fade, F 440–524, Timer F 2577–2589).
* Statt micros() zählt ein samplegenauer Zeitakkumulator. Damit sind
  Offline- und Echtzeitbetrieb identisch und unabhängig von der Blockgröße
  des Aufrufers.

Bekannte, dokumentierte Vereinfachungen: siehe docs/compat-abweichungen.md.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from ..control.models import (CHANNEL_INDEX, FM_DEVIATIONS_HZ, GAIN_LEVELS, RATES_HZ,
                              ChannelConfig, level_index)
from . import teensy as T

CONSTANTS = json.loads((Path(__file__).with_name("constants.json")).read_text(encoding="utf-8"))
_A = CONSTANTS["arrays"]
GAUS_FIR = np.asarray(_A["gaus_fir_coeffs"], dtype=np.float32)
HP7500 = [int(v) for v in _A["sht7500HzHPCoef"]]
LP3K = [int(v) for v in _A["sht3KHzLPFIRCoeffRev2"]]
LP6K = [int(v) for v in _A["sht6KHzLPFIRCoeffRev2"]]
SINE_TABLE = CONSTANTS["teensy_sine_table"]
I_DELAY_MS = CONSTANTS["I_delay_ms"]
UPDATE_US = CONSTANTS["update_us"]


def hilbert_q15() -> List[int]:
    """F 1884–1888: shtHilbert[119-i] = (short)(dbl[i] * 33702).
    C++ wandelt double -> short durch Abschneiden Richtung 0."""
    dbl = _A["dblHilbertFIR_IowaHills_119TapsCoeff"]
    out = [0] * 120
    for i in range(120):
        out[119 - i] = int(dbl[i] * CONSTANTS["hilbert_scale"])
    return out


# Pfadverzögerungen in ms relativ zu Pfad 1 (F 876–932)
PATH_DELAYS_MS = {
    2: {1: [0.0, 0.5], 2: [0.0, 1.0], 3: [0.0, 2.0], 4: [0.0, 4.0]},
    4: {1: [0.0, 0.25, 0.5, 0.75], 2: [0.0, 0.5, 1.0, 1.5],
        3: [0.0, 1.0, 2.0, 3.0], 4: [0.0, 2.0, 4.0, 6.0]},
}

# Anlage-Reihenfolge der aktiven Audio-Objekte in F 140–181 (Analysatoren ohne
# Einfluss auf das Signal sind weggelassen, Messabgriffe stehen am Ende).
UPDATE_ORDER = [
    "i2s0", "i2s1", "filLPIn", "filLPWhite", "filHP7500", "filLPDownMix", "filHilQ",
    "testTone", "sineUpmix", "sineDnmix", "whiteOut", "sineVLF",
    "delayI", "delayQ", "multUpmix", "multDnmix",
    "mixIQ12", "mixIQ34", "mixIQ1234", "mixChannels", "mixInpSel", "mixPathSel",
    "ampLeft", "ampRight",
]

# (Quelle, Ausgang, Ziel, Eingang) nach F 184–235
CONNECTIONS = [
    ("testTone", 0, "mixInpSel", 0), ("i2s0", 0, "mixInpSel", 2), ("i2s0", 1, "mixInpSel", 3),
    ("mixInpSel", 0, "filLPIn", 0), ("filLPIn", 0, "multUpmix", 0), ("filLPIn", 0, "mixPathSel", 0),
    ("sineUpmix", 0, "multUpmix", 1), ("multUpmix", 0, "filHP7500", 0),
    ("sineVLF", 0, "sineDnmix", 0), ("sineDnmix", 0, "multDnmix", 1),
    ("filHP7500", 0, "multDnmix", 0), ("multDnmix", 0, "filLPDownMix", 0),
    ("filLPDownMix", 0, "mixPathSel", 1),
    ("mixPathSel", 0, "delayI", 0), ("mixPathSel", 0, "filHilQ", 0), ("filHilQ", 0, "delayQ", 0),
    ("delayI", 0, "mixIQ12", 1), ("delayI", 1, "mixIQ12", 3),
    ("delayQ", 0, "mixIQ12", 0), ("delayQ", 1, "mixIQ12", 2),
    ("mixIQ12", 0, "mixIQ1234", 0),
    ("delayI", 2, "mixIQ34", 1), ("delayI", 3, "mixIQ34", 3),
    ("delayQ", 2, "mixIQ34", 0), ("delayQ", 3, "mixIQ34", 2),
    ("mixIQ34", 0, "mixIQ1234", 1),
    ("mixIQ1234", 0, "mixChannels", 1), ("whiteOut", 0, "filLPWhite", 0),
    ("filLPWhite", 0, "mixChannels", 0), ("filLPIn", 0, "mixChannels", 3),
    ("mixChannels", 0, "ampLeft", 0), ("mixChannels", 0, "ampRight", 0),
    ("ampLeft", 0, "i2s1", 0), ("ampRight", 0, "i2s1", 1),
]

PROBES = {  # Name -> (Quelle, Ausgang); Abgriffe wie die Analysatoren der Firmware
    "filLPIn": ("filLPIn", 0), "delayI0": ("delayI", 0), "delayQ0": ("delayQ", 0),
    "mixIQ1234": ("mixIQ1234", 0), "noise": ("filLPWhite", 0), "mixChannels": ("mixChannels", 0),
}


@dataclass
class EngineStatus:
    requested_generation: int
    applied_generation: int
    samples_processed: int
    doppler_updates: int
    latency_samples: int
    clip_count: int




class CompatEngine:
    """ChannelEngine für das Profil „IONOS Compatibility“.

    process() nimmt float-Samples (mono (n,) oder Stereo (n,2), Bereich +-1)
    und liefert Stereo (n,2) für CH1/CH2 OUT. Intern wird in Teensy-Blöcken zu
    128 Samples gerechnet; die feste Zusatzlatenz beträgt dadurch 128 Samples.
    """

    def __init__(self, config: ChannelConfig, record_probes: bool = False):
        config.validate()
        self.record_probes = record_probes
        self.probes: Dict[str, List[np.ndarray]] = {k: [] for k in PROBES}
        self._build_graph()
        self._cfg: Optional[ChannelConfig] = None
        self._pending: Optional[ChannelConfig] = None
        self.requested_generation = 0
        self.applied_generation = 0
        self.reset(config)

    # ------------------------------------------------------------------ Aufbau
    def _build_graph(self):
        self.firLPIn, self.firLPWhite, self.firHP, self.firLPDn, self.firHil = (
            T.FirQ15() for _ in range(5))
        self.testTone = T.Sine(SINE_TABLE)
        self.sineUpmix = T.Sine(SINE_TABLE)
        self.sineDnmix = T.SineModulated(SINE_TABLE)
        self.sineVLF = T.Sine(SINE_TABLE)
        self.whiteOut = T.NoiseWhite(1)
        self.delayI, self.delayQ = T.Delay(), T.Delay()
        self.mix = {k: T.Mixer4() for k in ("mixIQ12", "mixIQ34", "mixIQ1234", "mixChannels",
                                             "mixInpSel", "mixPathSel")}
        self.ampLeft, self.ampRight = T.Amplifier(), T.Amplifier()
        self._dest: Dict[tuple, list] = {}
        for src, so, dst, di in CONNECTIONS:
            self._dest.setdefault((src, so), []).append((dst, di))
        nin = {"i2s1": 2, "filLPIn": 1, "filLPWhite": 1, "filHP7500": 1, "filLPDownMix": 1,
               "filHilQ": 1, "sineDnmix": 1, "delayI": 1, "delayQ": 1, "multUpmix": 2,
               "multDnmix": 2, "ampLeft": 1, "ampRight": 1}
        nin.update({k: 4 for k in self.mix})
        self._queues = {name: [None] * nin.get(name, 0) for name in UPDATE_ORDER}

    def reset(self, config: Optional[ChannelConfig] = None) -> None:
        cfg = (config or self._cfg).validate()
        self._build_graph()
        self._cfg = None
        self._pending = None
        self._t_samples = 0
        self._cycle = 0
        self._in_fifo = np.zeros((0, 2), dtype=np.int16)
        self._out_fifo = np.zeros((T.BLOCK, 2), dtype=np.float64)
        self.doppler_updates = 0
        self.clip_count = 0
        self.probes = {k: [] for k in PROBES}
        doppler_seed, noise_seed = self._derive_seeds(cfg.seed)
        self.rng = T.TeensyRandom(doppler_seed)
        self.whiteOut = T.NoiseWhite(noise_seed)
        self._fir_state = {k: np.zeros(128, dtype=np.float32) for k in
                           ("I1", "Q1", "I2", "Q2", "I3", "Q3", "I4", "Q4")}
        self._warm = {"12": False, "34": False}
        self._setup(cfg)
        self.requested_generation += 1
        self.applied_generation = self.requested_generation

    @staticmethod
    def _derive_seeds(seed):
        if seed is None:
            return 0, 1  # Original: random() ohne randomSeed(), NoiseWhite seed = 1
        a, b = np.random.SeedSequence([seed, 0x10_05]).generate_state(2, dtype=np.uint32)
        return int(a) % (2**31 - 2) + 1, int(b) % (2**31 - 2) + 1

    # ------------------------------------------------ Firmware-Setup / Modi
    def _setup(self, cfg: ChannelConfig):
        """Entspricht setup() F 1843–1905 und ApplyChannelMode F 944–978."""
        self.whiteOut.amplitude(CONSTANTS["noise_amplitude"] if cfg.noise_enabled else 0.0)
        self.firHil.begin(hilbert_q15())
        self.firHP.begin(HP7500)
        self.testTone.amplitude(0)
        self._cfg = None
        self._apply(cfg)

    def _apply(self, cfg: ChannelConfig):
        old = self._cfg
        mode = CHANNEL_INDEX[cfg.channel]
        if old is None or old.bandwidth_hz != cfg.bandwidth_hz:
            coeffs = LP3K if cfg.bandwidth_hz == 3000 else LP6K
            for f in (self.firLPIn, self.firLPWhite, self.firLPDn):  # SetFilterBandwidth
                f.end()
                f.begin(coeffs)
        if old is None or old.noise_enabled != cfg.noise_enabled:
            self.whiteOut.amplitude(CONSTANTS["noise_amplitude"] if cfg.noise_enabled else 0.0)
        # Ein-/Ausgangspegel (ClearTestSource F 935–942)
        mi = self.mix["mixInpSel"]
        mi.gain(0, 0.0); mi.gain(1, 0.0)
        mi.gain(2, 100 * GAIN_LEVELS[cfg.ch1_in_level])
        mi.gain(3, 100 * GAIN_LEVELS[cfg.ch2_in_level])
        self.ampLeft.gain(GAIN_LEVELS[cfg.ch1_out_level])
        self.ampRight.gain(GAIN_LEVELS[cfg.ch2_out_level])
        # Offset / FM (F 1160–1205, setup F 1894–1903)
        self.sineUpmix.frequency(CONSTANTS["lo_hz"]); self.sineUpmix.amplitude(1.0)
        self.sineDnmix.frequency(CONSTANTS["lo_hz"] - cfg.offset_hz); self.sineDnmix.amplitude(1.0)
        dev_level = GAIN_LEVELS[level_index(cfg.fm_deviation_hz, FM_DEVIATIONS_HZ)]
        rate_level = GAIN_LEVELS[level_index(cfg.fm_rate_hz, RATES_HZ)]
        self.sineVLF.frequency(10 * rate_level)
        if rate_level == 0 or dev_level < 0.01:
            self.sineVLF.amplitude(0.0)
        else:
            self.sineVLF.amplitude(dev_level * CONSTANTS["fm_amplitude_per_level"])
        # Kanalmodus
        mode_changed = old is None or old.channel != cfg.channel or old.paths != cfg.paths
        if mode_changed:
            self._set_tap_delays(mode, cfg.paths)
        mx = self.mix
        if mode == 0:
            if mode_changed:
                mx["mixIQ12"].gain(0, 0.0); mx["mixIQ12"].gain(1, CONSTANTS["wgn_i0_gain"])
                mx["mixIQ12"].gain(2, 0.0); mx["mixIQ12"].gain(3, 0.0)
                for ch, g in enumerate((1.0, 0.0, 0.0, 0.0)):
                    mx["mixIQ1234"].gain(ch, g)
            if cfg.offset_hz != 0 or cfg.fm_deviation_hz != 0:
                gains = (0.0, CONSTANTS["downmix_path_gain"], 0.0, 0.0)
            else:
                gains = (CONSTANTS["direct_path_gain"], 0.0, 0.0, 0.0)
        else:
            gains = (CONSTANTS["direct_path_gain"], 0.0, 0.0, 0.0)
            if mode_changed:
                second = 0.0 if cfg.paths == 2 else 1.0
                for ch, g in enumerate((1.0, second, 0.0, 0.0)):
                    mx["mixIQ1234"].gain(ch, g)
        for ch, g in enumerate(gains):
            mx["mixPathSel"].gain(ch, g)
        self._cfg = cfg
        if mode != 0 and cfg.startup == "warm":
            self._warmup(cfg.paths)
        if mode_changed and mode != 0:
            self._next_doppler_us = self._now_us()  # erstes Update sofort (wie nach dem Booten)
        self._adjust_sn()

    def _set_tap_delays(self, mode: int, paths: int):
        """SetIQTapDelays F 876–932."""
        self.delayI.delay(0, I_DELAY_MS)
        self.delayQ.delay(0, 0.0)
        if mode == 0:
            return
        for k, d in enumerate(PATH_DELAYS_MS[4 if paths == 4 else 2][mode]):
            if k == 0:
                continue
            self.delayI.delay(k, I_DELAY_MS + d)
            self.delayQ.delay(k, d)

    # ---------------------------------------------------------- Konfiguration
    def apply_config(self, config: ChannelConfig, generation: Optional[int] = None) -> int:
        """Übernimmt eine neue Konfiguration atomar an der nächsten Blockgrenze."""
        config.validate()
        if config.seed != self._cfg.seed:
            # Seed-Wechsel bedeutet neue Zufallsfolgen: nur über reset() sauber definiert
            raise ValueError("Seed-Wechsel bitte über reset(config)")
        self.requested_generation = generation if generation is not None else self.requested_generation + 1
        self._pending = config
        return self.requested_generation

    @property
    def config(self) -> ChannelConfig:
        return self._cfg

    def status(self) -> EngineStatus:
        return EngineStatus(self.requested_generation, self.applied_generation, self._t_samples,
                            self.doppler_updates, T.BLOCK, self.clip_count)

    # ---------------------------------------------------- Doppler (Fading)
    def _now_us(self) -> int:
        return (self._t_samples * 1_000_000) // int(T.FS)

    def _gauss_pair(self, sigma: np.float32):
        """Abgeschnittene Polarmethode aus QuadGauss12FIR128 (F 640–651)."""
        while True:
            u = np.float32(0.00001 * self.rng.randint(-100000, 100001))
            v = np.float32(0.00001 * self.rng.randint(-100000, 100001))
            s = np.float32(u * u + v * v)
            if 0.1 <= s < 1.0:
                break
        mag = np.float32(math.sqrt(s))
        root = np.float32(math.sqrt(-2.0 * math.log(s)))
        return (np.float32(u * root * sigma / mag), np.float32(v * root * sigma / mag))

    def _fir_float(self, key: str, x: np.float32) -> np.float32:
        """fir_float F 590–613: delayx[0] = neuester Wert, sum += delayx[i]*h[i]."""
        buf = self._fir_state[key]
        buf[1:] = buf[:-1].copy()
        buf[0] = x
        return np.float32(np.dot(buf, GAUS_FIR))

    def _quad_gauss(self, pair: str, paths: int):
        sigma = np.float32(4.0) if (pair == "12" and paths == 2) else np.float32(4.0 / 1.41421)
        mags = [self._gauss_pair(sigma) for _ in range(2)]
        keys = ("I1", "Q1", "I2", "Q2") if pair == "12" else ("I3", "Q3", "I4", "Q4")
        out = [self._fir_float(keys[0], mags[0][0]), self._fir_float(keys[1], mags[0][1]),
               self._fir_float(keys[2], mags[1][0]), self._fir_float(keys[3], mags[1][1])]
        return out

    def _doppler_update(self):
        cfg = self._cfg
        i1, q1, i2, q2 = self._quad_gauss("12", cfg.paths)
        m = self.mix["mixIQ12"]
        m.gain(1, i1); m.gain(0, -q1); m.gain(3, i2); m.gain(2, -q2)
        if cfg.paths == 4:
            i3, q3, i4, q4 = self._quad_gauss("34", cfg.paths)
            m = self.mix["mixIQ34"]
            m.gain(1, i3); m.gain(0, -q3); m.gain(3, i4); m.gain(2, -q4)
        for ch, g in enumerate((CONSTANTS["direct_path_gain"], 0.0, 0.0, 0.0)):
            self.mix["mixPathSel"].gain(ch, g)
        self.doppler_updates += 1

    def _warmup(self, paths: int):
        """128 Doppler-Updates vorab, damit die Gauß-FIRs eingeschwungen sind."""
        pairs = ["12"] + (["34"] if paths == 4 else [])
        for pair in pairs:
            if not self._warm[pair]:
                for _ in range(128):
                    self._quad_gauss(pair, paths)
                self._warm[pair] = True

    # ------------------------------------------------------- S:N und Fade
    @staticmethod
    def sn_gains(snr_db: int, bandwidth_hz: int):
        """AdjustS_N F 440–473: liefert (Signalgain, Rauschgain) als float32."""
        bw_corr = np.float32(10 * math.log10(np.float32(bandwidth_hz) / np.float32(bandwidth_hz + 300)))
        corr = np.float32(CONSTANTS["snr_calibration_db"])
        exponent = float(np.float32(np.float32(snr_db) + corr + bw_corr)) / 20.0
        ratio = math.pow(10.0, exponent)
        sig = np.float32(ratio / (1.0 + ratio))
        noise = np.float32(np.float32(1.0) - sig)
        return sig, noise

    def current_snr_db(self) -> int:
        cfg = self._cfg
        if cfg.fade_depth_db > 0 and cfg.fade_rate_hz > 0.01:
            # Fade F 514–524; Zeitbasis millis() ab Engine-Start
            t_ms = (self._t_samples * 1000) // int(T.FS)
            t = np.float32(t_ms / 1000.0)
            depth = cfg.fade_depth_db * 0.5 * (1 - math.cos(np.float32(cfg.fade_rate_hz) * 2 * 3.14159 * t))
            snr = cfg.snr_db - int(depth)
            return max(snr, -40)
        return cfg.snr_db

    def _adjust_sn(self):
        sig, noise = self.sn_gains(self.current_snr_db(), self._cfg.bandwidth_hz)
        m = self.mix["mixChannels"]
        m.gain(0, noise); m.gain(1, sig); m.gain(2, 0.0); m.gain(3, 0.0)

    # ---------------------------------------------------------- Zyklus
    def _control_loop(self):
        if self._pending is not None:
            self._apply(self._pending)
            self._pending = None
            self.applied_generation = self.requested_generation
        if CHANNEL_INDEX[self._cfg.channel] != 0:
            interval = UPDATE_US[self._cfg.channel]
            if self._now_us() >= self._next_doppler_us:
                self._doppler_update()
                self._next_doppler_us += interval
        # S:N-Update: im Original alle 2–5 ms, wirksam ab dem nächsten Audioblock
        # (2,9 ms). Hier an jeder Blockgrenze.
        self._adjust_sn()

    def _transmit(self, src: str, out: int, block):
        if block is None:
            return
        for dst, di in self._dest.get((src, out), ()):
            q = self._queues[dst]
            if q[di] is None:
                q[di] = block

    def _receive(self, name: str):
        q = self._queues[name]
        vals = list(q)
        for i in range(len(q)):
            q[i] = None
        return vals

    def _run_cycle(self, io_in: np.ndarray) -> np.ndarray:
        self._control_loop()
        out_block = np.zeros((T.BLOCK, 2), dtype=np.int16)
        for name in UPDATE_ORDER:
            ins = self._receive(name)
            if name == "i2s0":
                self._transmit(name, 0, io_in[:, 0].copy())
                self._transmit(name, 1, io_in[:, 1].copy())
            elif name == "i2s1":
                for ch in (0, 1):
                    if ins[ch] is not None:
                        out_block[:, ch] = ins[ch]
            elif name == "filLPIn":
                self._emit(name, self.firLPIn.process(ins[0]))
            elif name == "filLPWhite":
                self._emit(name, self.firLPWhite.process(ins[0]))
            elif name == "filHP7500":
                self._emit(name, self.firHP.process(ins[0]))
            elif name == "filLPDownMix":
                self._emit(name, self.firLPDn.process(ins[0]))
            elif name == "filHilQ":
                self._emit(name, self.firHil.process(ins[0]))
            elif name == "testTone":
                self._emit(name, self.testTone.update())
            elif name == "sineUpmix":
                self._emit(name, self.sineUpmix.update())
            elif name == "sineDnmix":
                self._emit(name, self.sineDnmix.update_mod(ins[0]))
            elif name == "whiteOut":
                self._emit(name, self.whiteOut.update())
            elif name == "sineVLF":
                self._emit(name, self.sineVLF.update())
            elif name in ("delayI", "delayQ"):
                outs = (self.delayI if name == "delayI" else self.delayQ).process(ins[0])
                for k, blk in enumerate(outs):
                    self._emit(name, blk, k)
            elif name in ("multUpmix", "multDnmix"):
                self._emit(name, T.multiply(ins[0], ins[1]))
            elif name in self.mix:
                self._emit(name, self.mix[name].process(ins))
            elif name == "ampLeft":
                self._emit(name, self.ampLeft.process(ins[0]))
            elif name == "ampRight":
                self._emit(name, self.ampRight.process(ins[0]))
        self._cycle += 1
        self._t_samples += T.BLOCK
        return out_block

    def _emit(self, name: str, block, out: int = 0):
        if self.record_probes:
            for pname, (src, so) in PROBES.items():
                if src == name and so == out:
                    self.probes[pname].append(np.zeros(T.BLOCK, np.int16) if block is None else block)
        self._transmit(name, out, block)

    # ------------------------------------------------------------ Öffentlich
    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float64)
        if x.ndim == 1:
            x = np.stack([x, np.zeros_like(x)], axis=1)
        if x.ndim != 2 or x.shape[1] != 2:
            raise ValueError("Eingang: mono (n,) oder Stereo (n,2)")
        scaled = np.round(x * 32768.0)
        self.clip_count += int(np.count_nonzero((scaled > 32767) | (scaled < -32768)))
        q = np.clip(scaled, -32768, 32767).astype(np.int16)
        self._in_fifo = np.concatenate([self._in_fifo, q])
        outs = [self._out_fifo]
        while len(self._in_fifo) >= T.BLOCK:
            blk = self._in_fifo[:T.BLOCK]
            self._in_fifo = self._in_fifo[T.BLOCK:]
            outs.append(self._run_cycle(blk).astype(np.float64) / 32768.0)
        buf = np.concatenate(outs)
        n = len(x)
        self._out_fifo = buf[n:]
        return buf[:n]

    def probe(self, name: str) -> np.ndarray:
        """Aufgezeichnete Abgriffe (nur mit record_probes=True) als float."""
        return np.concatenate(self.probes[name]).astype(np.float64) / 32768.0
