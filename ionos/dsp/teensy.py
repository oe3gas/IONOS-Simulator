"""Nachbau der Teensy-Audio-Bausteine, die die IONOS-Firmware 2.06 verwendet.

Alles rechnet wie das Original im int16-Format mit Blöcken zu 128 Samples
(AUDIO_BLOCK_SAMPLES) bei 44100 Hz (AUDIO_SAMPLE_RATE_EXACT, Teensy-4-Core).

Referenzen (Teensy Audio Library v1.3 im Archiv, src/libraries/Audio):
  filter_fir.*        -> FirQ15            (arm_fir_fast_q15)
  mixer.cpp/.h        -> Mixer4, Amplifier (Q16-Gain, ssat16, qadd16)
  effect_multiply.cpp -> Multiply          ((a*b)>>15, ssat16)
  synth_sine.*        -> Sine, SineModulated
  synth_whitenoise.*  -> NoiseWhite        (Park-Miller, 16807)
  effect_delay.*      -> Delay
Teensy-Core (cores/teensy4): AudioStream.* (Update-Reihenfolge, transmit),
WMath.cpp (random()) -> TeensyRandom. Der Core liegt nicht im Archiv; die
Werte stammen aus PaulStoffregen/cores (Tag 1.62 bzw. master).

Ein Block ist ein numpy-Array int16 der Länge 128 oder None ("kein Block",
wie ein NULL-Pointer im Original).
"""
from __future__ import annotations

from collections import deque
from typing import Optional

import numpy as np

BLOCK = 128
FS = 44100.0
INT16_MIN, INT16_MAX = -32768, 32767

Block = Optional[np.ndarray]


def ssat16(x: np.ndarray) -> np.ndarray:
    return np.clip(x, INT16_MIN, INT16_MAX).astype(np.int16)


def float_to_q16(gain: float) -> int:
    """mixer.h: multiplier = gain * 65536.0f (float, dann Abschneiden Richtung 0)."""
    g = np.float32(gain)
    if g > 32767.0:
        g = np.float32(32767.0)
    elif g < -32767.0:
        g = np.float32(-32767.0)
    return int(np.float32(g) * np.float32(65536.0))


def wrap_int32(x: np.ndarray) -> np.ndarray:
    return ((x.astype(np.int64) + 2**31) % 2**32 - 2**31).astype(np.int64)


# ---------------------------------------------------------------------------
# Zufallsgeneratoren
# ---------------------------------------------------------------------------
class TeensyRandom:
    """random() aus cores/teensy4/WMath.cpp (Algorithmus aus avr-libc 1.6.4).

    Startwert 0 bedeutet wie im Original: erster Aufruf rechnet mit 123459876.
    Die Firmware ruft nie randomSeed() auf.
    """

    def __init__(self, seed: int = 0):
        self.seed = int(seed) & 0xFFFFFFFF

    def next(self) -> int:
        x = self.seed
        if x >= 2**31:
            x -= 2**32
        if x == 0:
            x = 123459876
        # C-Division schneidet Richtung 0 ab
        hi = int(x / 127773) if x >= 0 else -int(-x / 127773)
        lo = x - hi * 127773
        x = 16807 * lo - 2836 * hi
        if x < 0:
            x += 0x7FFFFFFF
        self.seed = x & 0xFFFFFFFF
        return x

    def randint(self, howsmall: int, howbig: int) -> int:
        """random(howsmall, howbig): Ergebnis in [howsmall, howbig)."""
        if howsmall >= howbig:
            return howsmall
        diff = howbig - howsmall
        return (self.next() % diff) + howsmall


_PM_M = 2**31 - 1
_PM_A = 16807


class NoiseWhite:
    """AudioSynthNoiseWhite (Cortex-M7-Zweig).

    Zustand: Lehmer/Park-Miller-LCG, lo <- 16807*lo mod (2^31-1), Startwert
    1 + instance_count (bei der IONOS-Firmware: 1). Ausgabe je Sample:
    (level * int16(lo & 0xFFFF)) >> 16, also GLEICHVERTEILT, nicht gaußförmig.
    """

    # Sprungmultiplikatoren a^k mod M für k = 1..128 (vektorisierte Berechnung)
    _JUMP = np.array([pow(_PM_A, k, _PM_M) for k in range(1, BLOCK + 1)], dtype=np.int64)

    def __init__(self, seed: int = 1):
        if not 0 < seed < _PM_M:
            raise ValueError("Rauschstartwert muss in 1..2^31-2 liegen")
        self.seed = int(seed)
        self.level = 0

    def amplitude(self, n: float) -> None:
        n = min(max(float(n), 0.0), 1.0)
        self.level = int(n * 65536.0)

    def update(self) -> Block:
        if self.level == 0:
            return None
        states = (self._JUMP * self.seed) % _PM_M  # passt in int64 (< 2^62)
        self.seed = int(states[-1])
        low16 = (states & 0xFFFF).astype(np.int64)
        low16 = np.where(low16 >= 0x8000, low16 - 0x10000, low16)
        out = (self.level * low16) >> 16
        return out.astype(np.int16)


# ---------------------------------------------------------------------------
# Signalverarbeitung
# ---------------------------------------------------------------------------
class FirQ15:
    """AudioFilterFIR mit arm_fir_fast_q15.

    CMSIS erwartet die Koeffizienten zeitlich umgekehrt: Das Array c wirkt als
    Impulsantwort h[j] = c[N-1-j]. Akkumulator 32 bit (läuft über, ohne
    Sättigung), Ergebnis (acc >> 15) auf int16 gesättigt.
    begin() setzt den Filterzustand auf 0 (arm_fir_init_q15).
    """

    def __init__(self):
        self.h: Optional[np.ndarray] = None
        self.state = None

    def begin(self, coeffs_q15) -> None:
        c = np.asarray(coeffs_q15, dtype=np.int64)
        if len(c) % 2 or len(c) < 4:
            raise ValueError("Teensy FIR braucht eine gerade Tap-Zahl >= 4")
        self.h = c[::-1].copy()
        self.state = np.zeros(len(c) - 1, dtype=np.int64)

    def end(self) -> None:
        self.h = None

    @property
    def impulse_response(self) -> np.ndarray:
        return self.h.copy()

    def process(self, block: Block) -> Block:
        if block is None or self.h is None:
            return None
        x = np.concatenate([self.state, block.astype(np.int64)])
        acc = np.convolve(x, self.h, mode="valid")  # Länge 128
        self.state = x[-(len(self.h) - 1):]
        acc = wrap_int32(acc)
        return ssat16(acc >> 15)


class Mixer4:
    """AudioMixer4 (Cortex-M7): Gain als Q16, Sättigung je Eingang und je Addition."""

    UNITY = 65536

    def __init__(self):
        self.multiplier = [self.UNITY] * 4

    def gain(self, channel: int, g: float) -> None:
        self.multiplier[channel] = float_to_q16(g)

    @staticmethod
    def _apply(block: np.ndarray, mult: int) -> np.ndarray:
        # signed_multiply_32x16b: (mult * x) >> 16, dann ssat16
        return ssat16((np.int64(mult) * block.astype(np.int64)) >> 16)

    def process(self, inputs) -> Block:
        out = None
        for ch in range(4):
            blk = inputs[ch]
            if blk is None:
                continue
            mult = self.multiplier[ch]
            if out is None:
                out = blk.copy() if mult == self.UNITY else self._apply(blk, mult)
            else:
                add = blk if mult == self.UNITY else self._apply(blk, mult)
                out = ssat16(out.astype(np.int32) + add.astype(np.int32))  # qadd16
        return out


class Amplifier:
    """AudioAmplifier: Gain 0 sendet keinen Block, Gain 1 reicht unverändert durch."""

    def __init__(self):
        self.multiplier = 65536

    def gain(self, g: float) -> None:
        self.multiplier = float_to_q16(g)

    def process(self, block: Block) -> Block:
        if block is None or self.multiplier == 0:
            return None
        if self.multiplier == 65536:
            return block.copy()
        return Mixer4._apply(block, self.multiplier)


def multiply(a: Block, b: Block) -> Block:
    """AudioEffectMultiply: ssat16((a*b) >> 15); ohne beide Eingänge kein Ausgang."""
    if a is None or b is None:
        return None
    return ssat16((a.astype(np.int32) * b.astype(np.int32)) >> 15)


class Sine:
    """AudioSynthWaveformSine, Tabelleninterpolation, 32-bit Phasenakkumulator."""

    def __init__(self, table, max_freq: float = FS / 2):
        self.table = np.asarray(table, dtype=np.int64)
        self.phase_accumulator = 0
        self.phase_increment = 0
        self.magnitude = 16384
        self._max_freq = max_freq

    def frequency(self, freq: float) -> None:
        f = float(np.float32(freq))
        f = min(max(f, 0.0), self._max_freq)
        self.phase_increment = int(f * (4294967296.0 / FS)) & 0xFFFFFFFF

    def amplitude(self, n: float) -> None:
        n = min(max(float(np.float32(n)), 0.0), 1.0)
        self.magnitude = int(n * 65536.0)

    def _render(self, phases: np.ndarray) -> np.ndarray:
        index = phases >> 24
        scale = (phases >> 8) & 0xFFFF
        val = self.table[index] * (0x10000 - scale) + self.table[index + 1] * scale
        return ((val * self.magnitude) >> 32).astype(np.int16)  # smmul

    def update(self) -> Block:
        n = np.arange(BLOCK, dtype=np.int64)
        phases = (self.phase_accumulator + n * self.phase_increment) & 0xFFFFFFFF
        self.phase_accumulator = (self.phase_accumulator + BLOCK * self.phase_increment) & 0xFFFFFFFF
        if not self.magnitude:
            return None
        return self._render(phases)


class SineModulated(Sine):
    """AudioSynthWaveformSineModulated: lineare FM,
    ph += inc + (smmul(inc, mod << 16) << 1)  ~  inc * (1 + mod/32768)."""

    def __init__(self, table):
        super().__init__(table, max_freq=FS / 4)

    def update_mod(self, mod: Block) -> Block:
        if mod is None:
            return self.update()
        inc = self.phase_increment
        inc_s = inc - 2**32 if inc >= 2**31 else inc  # als int32 übergeben
        m = mod.astype(np.int64) << 16
        delta = ((inc_s * m) >> 32) << 1
        steps = (inc + delta) & 0xFFFFFFFF
        phases = (self.phase_accumulator + np.concatenate([[0], np.cumsum(steps[:-1])])) & 0xFFFFFFFF
        self.phase_accumulator = int((self.phase_accumulator + int(steps.sum())) & 0xFFFFFFFF)
        return self._render(phases)


class Delay:
    """AudioEffectDelay mit bis zu 8 Abgriffen.

    Verzögerung in Samples: n = (ms * 44100/1000) + 0.5, abgeschnitten.
    Fehlende Blöcke in der Warteschlange gelten als Stille; liegt ein
    Abgriff genau auf einer Blockgrenze und fehlt der Block, wird nichts
    gesendet (wie im Original).
    """

    def __init__(self, max_blocks: int = 16):
        self.position = [None] * 8
        self.queue: deque = deque([None] * max_blocks, maxlen=max_blocks)

    @staticmethod
    def ms_to_samples(ms: float) -> int:
        ms = max(float(np.float32(ms)), 0.0)
        return int(ms * (FS / 1000.0) + 0.5)

    def delay(self, channel: int, ms: float) -> None:
        n = self.ms_to_samples(ms)
        needed = n // BLOCK + 2
        if needed > self.queue.maxlen:
            self.queue = deque(list(self.queue), maxlen=needed)
            # vorne mit None auffüllen, Reihenfolge (alt -> neu) bleibt
            while len(self.queue) < needed:
                self.queue.appendleft(None)
        self.position[channel] = n

    def process(self, block: Block):
        self.queue.append(block)
        q = list(self.queue)
        head = len(q) - 1
        outs = [None] * 8
        for ch, pos in enumerate(self.position):
            if pos is None:
                continue
            index, offset = divmod(pos, BLOCK)
            cur = q[head - index]
            if offset == 0:
                outs[ch] = None if cur is None else cur.copy()
                continue
            prev = q[head - index - 1]
            out = np.zeros(BLOCK, dtype=np.int16)
            if prev is not None:
                out[:offset] = prev[BLOCK - offset:]
            if cur is not None:
                out[offset:] = cur[:BLOCK - offset]
            outs[ch] = out
        return outs
