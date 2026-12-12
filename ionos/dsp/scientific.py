"""DSP core "Scientific Watterson" (float64).

Physically normalized Watterson model (ITU-R F.520 / F.1487):

    y[n] = Re( g_fade[n] * e^{j phi[n]} * sum_k c_k[n] z[n - d_k] ) + noise[n]

* z: analytic signal of the band-limited input (original 3/6 kHz LP as the
  measurement band, followed by a 383-tap Kaiser-windowed Hilbert FIR).
* c_k: complex Gaussian processes with a Gaussian Doppler PSD. As in
  ITU-R F.1487 the Doppler spread is the 2-sigma width of the spectrum.
  Independent N(0,1) innovations are filtered and scaled to E|c_k|^2 = p_k
  with sum(p_k) = 1. There is no instantaneous normalization.
* d_k: fractional delay (3rd-order Lagrange, +1 sample extra latency).
* SNR: P_noise = P_ref * 10^(-SNR/10). P_ref is the long-term power of the
  band-limited input (equal to the expected power after the channel because
  sum(p_k) = 1), or with snr_reference="peak" ("equal peak power") the power
  of a sine with the signal's peak amplitude, A_peak^2/2 (signal_peak_dbfs).
  Either given (signal_rms_dbfs / signal_peak_dbfs) or measured once over
  calibration_s seconds of signal and then frozen.
* Flat fade acts on the wanted signal only: 10^(-D(t)/20) with
  D(t) = depth * (1 - cos(2 pi f t)) / 2.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional

import numpy as np

from ..control.models import CHANNELS, GAIN_LEVELS, ChannelConfig
from .compat import LP3K, LP6K

FS = 44100.0
HILBERT_TAPS = 383
HILBERT_BETA = 7.0
RNG_NAME = f"numpy.random.PCG64 (numpy {np.__version__})"

# path table (specification section 2, same values as firmware 2.06)
PROFILE_PATHS = {
    "WGN": {"spread": 0.0, 2: [0.0], 4: [0.0]},
    "MPG": {"spread": 0.1, 2: [0.0, 0.5], 4: [0.0, 0.25, 0.5, 0.75]},
    "MPM": {"spread": 0.5, 2: [0.0, 1.0], 4: [0.0, 0.5, 1.0, 1.5]},
    "MPP": {"spread": 1.0, 2: [0.0, 2.0], 4: [0.0, 1.0, 2.0, 3.0]},
    "MPD": {"spread": 2.0, 2: [0.0, 4.0], 4: [0.0, 2.0, 4.0, 6.0]},
}


def hilbert_fir(taps: int = HILBERT_TAPS, beta: float = HILBERT_BETA) -> np.ndarray:
    n = np.arange(taps) - (taps - 1) // 2
    h = np.zeros(taps)
    odd = n % 2 != 0
    h[odd] = 2.0 / (np.pi * n[odd])
    return h * np.kaiser(taps, beta)


@dataclass
class PathSpec:
    delay_ms: float
    power: float        # linear, sum over all paths = 1
    spread_hz: float    # 2-sigma width of the Doppler PSD
    shift_hz: float = 0.0


def path_specs(cfg: ChannelConfig) -> List[PathSpec]:
    if cfg.channel == "CUSTOM":
        lin = [10 ** (p["power_db"] / 10) for p in cfg.custom_paths]
        tot = sum(lin)
        return [PathSpec(p["delay_ms"], w / tot, p["spread_hz"], p.get("shift_hz", 0.0))
                for p, w in zip(cfg.custom_paths, lin)]
    prof = PROFILE_PATHS[cfg.channel]
    delays = prof[cfg.paths]
    return [PathSpec(d, 1.0 / len(delays), prof["spread"]) for d in delays]


class _StatefulFir:
    """Real or complex FIR with state across block boundaries."""

    def __init__(self, h: np.ndarray):
        self.h = np.asarray(h, dtype=np.float64)
        self.state = np.zeros(len(h) - 1)

    def process(self, x: np.ndarray) -> np.ndarray:
        buf = np.concatenate([self.state, x])
        self.state = buf[len(x):]
        return np.convolve(buf, self.h, mode="valid")


class GaussDoppler:
    """Complex Gaussian process with Gaussian PSD, power p, spread 2*sigma_f.

    Coefficients are generated at the rate f_u = max(50, 20 * spread) Hz from
    filtered complex white noise and linearly interpolated to the sample rate.
    They are addressed by absolute sample index, so the result does not depend
    on the block size.
    """

    def __init__(self, power: float, spread_hz: float, shift_hz: float, rng: np.random.Generator):
        self.power = power
        self.shift_hz = shift_hz
        self.rng = rng
        self.static = spread_hz <= 0
        if self.static:
            # no fading: fixed path with power p (phase 0)
            return
        sigma_f = spread_hz / 2.0
        self.fu = max(50.0, 20.0 * spread_hz)
        sigma_t = 1.0 / (2.0 * math.sqrt(2.0) * math.pi * sigma_f)  # |H|^2 ~ exp(-f^2/(2 sigma_f^2))
        half = int(math.ceil(4.0 * sigma_t * self.fu))
        t = np.arange(-half, half + 1) / self.fu
        h = np.exp(-t ** 2 / (2 * sigma_t ** 2))
        self.h = h / math.sqrt(np.sum(h ** 2))          # output variance = innovation variance
        self.scale = math.sqrt(power)
        self.innov = self._draw(len(self.h) - 1)          # warm-up: filter completely filled
        self.coeffs = np.zeros(0, dtype=np.complex128)
        self.first_index = 0                               # index of the first stored coefficient

    def _draw(self, n: int) -> np.ndarray:
        z = self.rng.standard_normal((n, 2))
        return (z[:, 0] + 1j * z[:, 1]) / math.sqrt(2.0)  # E|w|^2 = 1

    def _ensure(self, last_index: int):
        have = self.first_index + len(self.coeffs)
        if last_index < have:
            return
        need = last_index - have + 1 + 64
        w = np.concatenate([self.innov, self._draw(need)])
        new = np.convolve(w, self.h, mode="valid") * self.scale
        self.innov = w[-(len(self.h) - 1):]
        self.coeffs = np.concatenate([self.coeffs, new])

    def values(self, n0: int, n: int) -> np.ndarray:
        idx = n0 + np.arange(n)
        if self.static:
            c = np.full(n, math.sqrt(self.power), dtype=np.complex128)
        else:
            pos = idx * (self.fu / FS)
            m = np.floor(pos).astype(np.int64)
            frac = pos - m
            self._ensure(int(m[-1]) + 1)
            base = m - self.first_index
            c = self.coeffs[base] * (1 - frac) + self.coeffs[base + 1] * frac
            # drop coefficients that are no longer needed
            drop = int(m[-1]) - self.first_index - 4
            if drop > 1024:
                self.coeffs = self.coeffs[drop:]
                self.first_index += drop
        if self.shift_hz:
            c = c * np.exp(2j * np.pi * self.shift_hz * idx / FS)
        return c


@dataclass
class ScientificStatus:
    requested_generation: int
    applied_generation: int
    samples_processed: int
    latency_samples: float
    clip_count: int
    p_ref_dbfs: Optional[float]
    calibrated: bool
    rng: str


class ScientificEngine:
    """ChannelEngine for the "Scientific Watterson" profile."""

    def __init__(self, config: ChannelConfig):
        self.requested_generation = 0
        self.applied_generation = 0
        self.reset(config)

    # ----------------------------------------------------------------- Setup
    def reset(self, config: Optional[ChannelConfig] = None) -> None:
        cfg = (config or self._cfg).validate()
        if cfg.profile != "scientific":
            raise ValueError("ScientificEngine needs profile='scientific'")
        self._cfg = cfg
        self._pending = None
        self._n = 0
        self.clip_count = 0
        seq = np.random.SeedSequence(0 if cfg.seed is None else cfg.seed)
        self._noise_seq, self._path_seq = seq.spawn(2)
        self._noise_rng = np.random.Generator(np.random.PCG64(self._noise_seq))
        self._osc_anchor = (0, 0.0)
        self._lp_in = None
        self._lp_noise = None
        self._hilbert = _StatefulFir(hilbert_fir())
        self._i_delay = np.zeros((HILBERT_TAPS - 1) // 2)
        self._p_ref = self._fixed_ref(cfg)
        self._cal_energy = 0.0
        self._cal_peak = 0.0
        self._cal_count = 0
        self._frame_energy, self._frame_fill, self._frame_peak = 0.0, 0, 0.0
        self.reset_meter()
        self._apply(cfg, initial=True)
        self.requested_generation += 1
        self.applied_generation = self.requested_generation

    def _apply(self, cfg: ChannelConfig, initial: bool = False):
        old = None if initial else self._cfg
        if not initial and (old.offset_hz, old.fm_deviation_hz, old.fm_rate_hz) != (
                cfg.offset_hz, cfg.fm_deviation_hz, cfg.fm_rate_hz):
            phi = float(self._osc_phase(np.array([float(self._n)]), old)[0]) % (2 * np.pi)
            self._osc_anchor = (self._n, phi)
        if initial or old.bandwidth_hz != cfg.bandwidth_hz:
            h = np.asarray(LP3K if cfg.bandwidth_hz == 3000 else LP6K, dtype=np.float64) / 32768.0
            self._lp_in = _StatefulFir(h)
            self._lp_noise = _StatefulFir(h)
            self._noise_raw_power = float(np.sum(h ** 2))   # variance after the LP for N(0,1) input
        if (initial or old.channel != cfg.channel or old.paths != cfg.paths
                or old.custom_paths != cfg.custom_paths):
            specs = path_specs(cfg)
            rngs = [np.random.Generator(np.random.PCG64(s)) for s in self._path_seq.spawn(len(specs))]
            self._paths = [GaussDoppler(p.power, p.spread_hz, p.shift_hz, r) for p, r in zip(specs, rngs)]
            self._delays = np.array([1.0 + p.delay_ms * FS / 1000.0 for p in specs])
            hist = int(math.ceil(self._delays.max())) + 3
            if initial or not hasattr(self, "_zhist") or len(self._zhist) < hist:
                old_hist = getattr(self, "_zhist", np.zeros(0, np.complex128))
                self._zhist = np.concatenate([np.zeros(max(0, hist - len(old_hist)), np.complex128),
                                              old_hist])[-hist:] if len(old_hist) else np.zeros(hist, np.complex128)
        if not initial and (old.signal_rms_dbfs, old.signal_peak_dbfs, old.snr_reference) != (
                cfg.signal_rms_dbfs, cfg.signal_peak_dbfs, cfg.snr_reference):
            self._p_ref = self._fixed_ref(cfg)
            self._cal_energy, self._cal_peak, self._cal_count = 0.0, 0.0, 0
            self._frame_energy, self._frame_fill, self._frame_peak = 0.0, 0, 0.0
        self._cfg = cfg

    def apply_config(self, config: ChannelConfig, generation: Optional[int] = None) -> int:
        config.validate()
        if config.profile != "scientific" or config.seed != self._cfg.seed:
            raise ValueError("change profile or seed via reset(config)")
        self.requested_generation = generation if generation is not None else self.requested_generation + 1
        self._pending = config
        return self.requested_generation

    @property
    def config(self) -> ChannelConfig:
        return self._cfg

    @property
    def latency_samples(self) -> float:
        # LP group delay (119/2) + Hilbert (191) + Lagrange look-ahead (1)
        return 59.5 + (HILBERT_TAPS - 1) // 2 + 1.0

    def status(self) -> ScientificStatus:
        p = self._p_ref
        return ScientificStatus(self.requested_generation, self.applied_generation, self._n,
                                self.latency_samples, self.clip_count,
                                None if p is None else 10 * math.log10(max(p, 1e-30)),
                                self._calibrated(), RNG_NAME)

    # ------------------------------------------------------------ processing
    @staticmethod
    def _fixed_ref(cfg: ChannelConfig) -> Optional[float]:
        """Reference power from the configuration, or None for automatic calibration."""
        if cfg.snr_reference == "peak":
            return None if cfg.signal_peak_dbfs is None else 10 ** (cfg.signal_peak_dbfs / 10) / 2
        return None if cfg.signal_rms_dbfs is None else 10 ** (cfg.signal_rms_dbfs / 10)

    def _calibrated(self) -> bool:
        return self._fixed_ref(self._cfg) is not None or self._cal_count >= self._cfg.calibration_s * FS

    CAL_FRAME = 256

    def _noise_scale(self, x_lp: np.ndarray) -> np.ndarray:
        """Per-sample noise scale; updates the auto calibration on a fixed grid.

        The calibration works on frames of CAL_FRAME samples addressed by absolute
        sample index. Only frames with signal (> -70 dBFS) count, so pauses do not
        bias the estimate. The scale changes only at frame boundaries, which keeps
        the result independent of the caller's block size.
        """
        cfg = self._cfg
        n = len(x_lp)
        scale = np.empty(n)

        def current():
            if not cfg.noise_enabled or not self._p_ref:
                return 0.0   # no signal seen yet: noise reference unknown
            return math.sqrt(self._p_ref * 10 ** (-cfg.snr_db / 10) / self._noise_raw_power)

        if self._calibrated():
            scale[:] = current()
            return scale
        pos = 0
        while pos < n:
            room = self.CAL_FRAME - self._frame_fill
            take = min(room, n - pos)
            scale[pos:pos + take] = current()
            seg = x_lp[pos:pos + take]
            self._frame_energy += float(np.sum(seg ** 2))
            self._frame_peak = max(self._frame_peak, float(np.max(np.abs(seg))) if take else 0.0)
            self._frame_fill += take
            pos += take
            if self._frame_fill == self.CAL_FRAME:
                if self._frame_energy / self.CAL_FRAME > 1e-7 and not self._calibrated():
                    self._cal_energy += self._frame_energy
                    self._cal_count += self.CAL_FRAME
                    self._cal_peak = max(self._cal_peak, self._frame_peak)
                    self._p_ref = (self._cal_peak ** 2 / 2 if cfg.snr_reference == "peak"
                                   else self._cal_energy / self._cal_count)
                self._frame_energy, self._frame_fill, self._frame_peak = 0.0, 0, 0.0
        return scale

    def _fractional_delay(self, z: np.ndarray) -> np.ndarray:
        """Sum of the delayed, weighted paths (3rd-order Lagrange)."""
        n = len(z)
        H = len(self._zhist)
        buf = np.concatenate([self._zhist, z])
        self._zhist = buf[-H:]
        acc = np.zeros(n, dtype=np.complex128)
        base = H + np.arange(n)
        for path, d in zip(self._paths, self._delays):
            K = int(math.floor(d))
            mu = d - K
            w_m1 = -mu * (mu - 1) * (mu - 2) / 6
            w0 = (mu + 1) * (mu - 1) * (mu - 2) / 2
            w1 = -(mu + 1) * mu * (mu - 2) / 2
            w2 = (mu + 1) * mu * (mu - 1) / 6
            zd = (w_m1 * buf[base - K + 1] + w0 * buf[base - K]
                  + w1 * buf[base - K - 1] + w2 * buf[base - K - 2])
            acc += path.values(self._n, n) * zd
        return acc

    def _fade_gain(self, n: int) -> np.ndarray:
        cfg = self._cfg
        if cfg.fade_depth_db <= 0 or cfg.fade_rate_hz <= 0:
            return np.ones(n)
        t = (self._n + np.arange(n)) / FS
        depth = cfg.fade_depth_db * 0.5 * (1 - np.cos(2 * np.pi * cfg.fade_rate_hz * t))
        return 10 ** (-depth / 20)

    def _osc_phase(self, k: np.ndarray, cfg: ChannelConfig) -> np.ndarray:
        """Closed-form phase for f(t) = offset + dev * sin(2 pi f_m t), anchored at
        (n0, phi0) so it stays continuous across configuration changes."""
        n0, phi0 = self._osc_anchor
        phi = phi0 + 2 * np.pi * cfg.offset_hz * (k - n0) / FS
        if cfg.fm_deviation_hz and cfg.fm_rate_hz:
            w = 2 * np.pi * cfg.fm_rate_hz / FS
            phi = phi + (cfg.fm_deviation_hz / cfg.fm_rate_hz) * (np.cos(w * n0) - np.cos(w * k))
        return phi

    def _osc(self, n: int):
        cfg = self._cfg
        if cfg.offset_hz == 0 and (cfg.fm_deviation_hz == 0 or cfg.fm_rate_hz == 0):
            return None
        k = self._n + np.arange(n, dtype=np.float64)
        return np.exp(1j * self._osc_phase(k, cfg))

    def current_snr_db(self) -> float:
        return float(self._cfg.snr_db)

    def process(self, x: np.ndarray) -> np.ndarray:
        if self._pending is not None:
            self._apply(self._pending)
            self._pending = None
            self.applied_generation = self.requested_generation
        cfg = self._cfg
        x = np.asarray(x, dtype=np.float64)
        if x.ndim == 1:
            x = np.stack([x, np.zeros_like(x)], axis=1)
        n = len(x)
        if n == 0:
            return np.zeros((0, 2))
        mixed = 100 * GAIN_LEVELS[cfg.ch1_in_level] * x[:, 0] + 100 * GAIN_LEVELS[cfg.ch2_in_level] * x[:, 1]
        x_lp = self._lp_in.process(mixed)
        noise_scale = self._noise_scale(x_lp)
        q = self._hilbert.process(x_lp)
        idl = np.concatenate([self._i_delay, x_lp])
        i = idl[:n]
        self._i_delay = idl[n:]
        y = self._fractional_delay(i + 1j * q)
        osc = self._osc(n)
        if osc is not None:
            y = y * osc
        sig = y.real * self._fade_gain(n)
        noise = self._lp_noise.process(self._noise_rng.standard_normal(n)) * noise_scale
        out = sig + noise
        self.clip_count += int(np.count_nonzero(np.abs(out) > 1.0))
        self._n += n
        self._last = {"signal": sig, "noise": noise}
        self.meter["signal_energy"] += float(np.dot(sig, sig))
        self.meter["noise_energy"] += float(np.dot(noise, noise))
        self.meter["input_peak"] = max(self.meter["input_peak"], float(np.max(np.abs(x_lp))))
        self.meter["samples"] += n
        return np.stack([out * GAIN_LEVELS[cfg.ch1_out_level], out * GAIN_LEVELS[cfg.ch2_out_level]], axis=1)

    def reset_meter(self) -> None:
        """Clears the signal/noise energy meter (e.g. after a warm-up section)."""
        self.meter = {"signal_energy": 0.0, "noise_energy": 0.0, "input_peak": 0.0, "samples": 0}

    def measured_snr_db(self, reference: Optional[str] = None):
        """Measured SNR for the configured reference (or the one given), or None.

        rms:  metered signal energy (after flat fade) over noise energy.
        peak: power of a sine with the metered input peak, A^2/2, over the mean noise power."""
        ref = reference or self._cfg.snr_reference
        s, n, k = self.meter["signal_energy"], self.meter["noise_energy"], self.meter["samples"]
        if n <= 0 or k <= 0:
            return None
        if ref == "peak":
            a = self.meter["input_peak"]
            return None if a <= 0 else 10 * math.log10((a * a / 2) / (n / k))
        return None if s <= 0 else 10 * math.log10(s / n)

    def last_components(self):
        """Signal and noise components of the last process() call (for measurements)."""
        return self._last
