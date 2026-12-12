"""Stateful band-limited resampler (Kaiser-windowed sinc, polyphase).

The ratio fs_out/fs_in is reduced to up/down (e.g. 44100/48000 = 147/160).
Each output sample m sits at input time t = m * down / up; its phase
(m * down) mod up selects one of `up` precomputed kernels with 2*L taps.
The object keeps its input history, so feeding a stream in arbitrary chunks
gives the same result as one call (block size independent). Output m is
aligned with input time m*down/up (zero group delay); the streaming latency is
L input samples. process() returns only outputs whose kernel is complete,
flush() pads with zeros at the end.
"""
from __future__ import annotations

from math import gcd

import numpy as np


class Resampler:
    def __init__(self, fs_in: int, fs_out: int, half_taps: int = 32, beta: float = 8.6,
                 rolloff: float = 0.94):
        if fs_in <= 0 or fs_out <= 0:
            raise ValueError("sample rates must be positive")
        g = gcd(int(fs_in), int(fs_out))
        self.up, self.down = int(fs_out) // g, int(fs_in) // g
        self.fs_in, self.fs_out = int(fs_in), int(fs_out)
        self.identity = self.up == self.down
        c = rolloff * min(1.0, self.up / self.down)          # cut-off relative to the input Nyquist
        L = int(np.ceil(half_taps / min(1.0, self.up / self.down)))
        self.L = L
        offs = np.arange(-L + 1, L + 1)                       # taps relative to floor(t)
        phases = np.arange(self.up) / self.up                 # fractional part of t
        u = phases[:, None] - offs[None, :]                   # t - k
        r = np.clip(u / L, -1.0, 1.0)
        w = np.i0(beta * np.sqrt(1.0 - r ** 2)) / np.i0(beta)  # continuous Kaiser window
        self.table = c * np.sinc(c * u) * w                   # (up, 2L)
        self.offs = offs
        self._buf = np.zeros(L - 1)                           # history: sample index -(L-1) .. -1
        self._buf_start = -(L - 1)
        self._m = 0                                           # next output index

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float64)
        if self.identity:
            return x.copy()
        self._buf = np.concatenate([self._buf, x])
        last = self._buf_start + len(self._buf) - 1           # newest available input index
        # outputs m need inputs up to floor(m*down/up) + L
        m_end = ((last - self.L) * self.up) // self.down + 1  # first m that is not yet computable
        if m_end <= self._m:
            return np.zeros(0)
        out = np.empty(m_end - self._m)
        chunk = 65536
        for s in range(self._m, m_end, chunk):
            m = np.arange(s, min(s + chunk, m_end), dtype=np.int64)
            num = m * self.down
            base = num // self.up
            phase = num % self.up
            idx = base[:, None] + self.offs[None, :] - self._buf_start
            out[s - self._m:s - self._m + len(m)] = np.einsum(
                "ij,ij->i", self._buf[idx], self.table[phase])
        self._m = m_end
        # drop history that no future output needs
        first_needed = (self._m * self.down) // self.up - self.L + 1
        drop = first_needed - self._buf_start
        if drop > 0:
            self._buf = self._buf[drop:]
            self._buf_start += drop
        return out

    def flush(self) -> np.ndarray:
        """Pads with zeros so that every output belonging to the input so far is produced."""
        if self.identity:
            return np.zeros(0)
        return self.process(np.zeros(self.L + 1))


def resample(x: np.ndarray, fs_in: int, fs_out: int) -> np.ndarray:
    """Whole-signal resampling with the output length round(len(x) * fs_out / fs_in)."""
    r = Resampler(fs_in, fs_out)
    y = np.concatenate([r.process(x), r.flush()])
    n_out = int(round(len(x) * fs_out / fs_in))
    if len(y) < n_out:
        y = np.concatenate([y, np.zeros(n_out - len(y))])
    return y[:n_out]


METHOD = "Kaiser-windowed sinc, polyphase (beta 8.6, cut-off 0.94 x lower Nyquist)"


def resampling_step(stage: str, fs_in: int, fs_out: int):
    """Describes one sample-rate conversion for reports, or returns None if the rates are equal.

    Every conversion the software performs is reported this way, so that no
    resampling happens silently."""
    if int(fs_in) == int(fs_out):
        return None
    r = Resampler(fs_in, fs_out)
    return {"stage": stage, "from_hz": int(fs_in), "to_hz": int(fs_out),
            "ratio": f"{r.up}/{r.down}", "taps": 2 * r.L, "method": METHOD}


def rate_summary(fs_in: int, fs_engine: int, fs_out: int) -> str:
    """One line for console output, e.g. 'rates: input 48000 Hz -> engine 44100 Hz -> output
    48000 Hz (RESAMPLED: input 48000->44100, output 44100->48000)'."""
    steps = [st for st in (resampling_step("input", fs_in, fs_engine),
                           resampling_step("output", fs_engine, fs_out)) if st]
    note = ("RESAMPLED: " + ", ".join(f"{st['stage']} {st['from_hz']}->{st['to_hz']}" for st in steps)
            if steps else "no resampling")
    return f"rates: input {fs_in} Hz -> engine {fs_engine} Hz -> output {fs_out} Hz ({note})"
