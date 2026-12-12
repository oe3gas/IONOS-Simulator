import math

import numpy as np
import pytest

from conftest import FS, analytic, tone
from ionos.control.models import ChannelConfig, ConfigError
from ionos.dsp.scientific import GaussDoppler, ScientificEngine, hilbert_fir


def sci(**kw):
    return ChannelConfig(profile="scientific", **kw)


def run(cfg, x, block=4096):
    e = ScientificEngine(cfg)
    out, sig, noi = [], [], []
    for i in range(0, len(x), block):
        out.append(e.process(x[i:i + block]))
        c = e.last_components()
        sig.append(c["signal"]); noi.append(c["noise"])
    return e, np.concatenate(out), np.concatenate(sig), np.concatenate(noi)


def snr_db(sig, noi):
    return 10 * np.log10(np.mean(sig ** 2) / np.mean(noi ** 2))


# --- Hilbert / analytic signal ------------------------------------------------------
def test_hilbert_flat_from_300_hz():
    h = hilbert_fir()
    for f in (300, 1000, 3000, 6000):
        H = abs(np.sum(h * np.exp(-2j * np.pi * f * np.arange(len(h)) / FS)))
        assert abs(20 * np.log10(H)) < 0.02


# --- SNR ----------------------------------------------------------------------------
@pytest.mark.parametrize("snr", [-10, 0, 10.5, 30])
@pytest.mark.parametrize("bw", [3000, 6000])
def test_wgn_snr_explicit_reference(snr, bw):
    x = tone(1500, 6.0)
    ref = 10 * math.log10(0.3 ** 2 / 2)
    _, _, s, n = run(sci(channel="WGN", snr_db=snr, bandwidth_hz=bw, signal_rms_dbfs=ref), x)
    assert abs(snr_db(s[FS:], n[FS:]) - snr) < 0.2


def test_wgn_snr_auto_calibration_ignores_silence():
    x = np.concatenate([np.zeros(FS * 2), tone(1500, 6.0)])
    e, _, s, n = run(sci(channel="WGN", snr_db=12, calibration_s=2.0), x)
    assert e.status().calibrated
    assert abs(e.status().p_ref_dbfs - 10 * math.log10(0.045)) < 0.1
    assert abs(snr_db(s[5 * FS:], n[5 * FS:]) - 12) < 0.2


def test_noise_not_readjusted_during_pauses():
    x = np.concatenate([tone(1500, 3.0), np.zeros(FS * 2)])
    _, _, _, n = run(sci(channel="WGN", snr_db=10), x)
    a = np.mean(n[FS:3 * FS] ** 2)
    b = np.mean(n[3 * FS + 1000:] ** 2)
    assert abs(10 * np.log10(b / a)) < 0.3


@pytest.mark.parametrize("paths", [2, 4])
def test_multipath_long_term_snr(paths):
    x = tone(1500, 90.0, amp=0.2)
    ref = 10 * math.log10(0.2 ** 2 / 2)
    _, _, s, n = run(sci(channel="MPD", paths=paths, snr_db=10, signal_rms_dbfs=ref), x, block=44100)
    assert abs(snr_db(s, n) - 10) < 0.5


# --- Fading statistics ----------------------------------------------------------------
@pytest.mark.parametrize("spread", [0.5, 2.0])
def test_path_power_and_rayleigh_distribution(spread):
    g = GaussDoppler(0.5, spread, 0.0, np.random.default_rng(3))
    n = 40000
    pos = np.arange(n)
    g._ensure(n + 1)
    c = g.coeffs[:n]
    assert abs(np.mean(np.abs(c) ** 2) / 0.5 - 1) < 0.1
    # Rayleigh CDF: P(|c|^2 <= x) = 1 - exp(-x/p)
    r2 = np.sort(np.abs(c) ** 2)
    emp = np.arange(1, n + 1) / n
    theo = 1 - np.exp(-r2 / np.mean(r2))
    assert np.max(np.abs(emp - theo)) < 0.05


@pytest.mark.parametrize("spread", [0.1, 1.0, 2.0])
def test_doppler_spread_is_two_sigma(spread):
    g = GaussDoppler(1.0, spread, 0.0, np.random.default_rng(5))
    n = 2 ** 18
    g._ensure(n + 1)
    c = g.coeffs[:n]
    seg = 4096
    psd = np.zeros(seg)
    for k in range(0, n - seg + 1, seg // 2):
        psd += np.abs(np.fft.fft(c[k:k + seg] * np.hanning(seg))) ** 2
    f = np.fft.fftfreq(seg, 1 / g.fu)
    sigma = math.sqrt(np.sum(psd * f ** 2) / np.sum(psd))
    assert abs(2 * sigma / spread - 1) < 0.1


def test_paths_are_independent():
    e = ScientificEngine(sci(channel="MPP", paths=4))
    for p in e._paths:
        p._ensure(60000)          # 60000 coefficients at 50 Hz = 20 min of channel time
    vals = np.array([p.coeffs[:60000] for p in e._paths])
    c = np.abs(np.corrcoef(np.abs(vals) ** 2))
    assert np.max(c[np.triu_indices(4, 1)]) < 0.15


def test_path_powers_sum_to_one():
    from ionos.dsp.scientific import path_specs
    for ch in ("MPG", "MPM", "MPP", "MPD"):
        for paths in (2, 4):
            assert abs(sum(p.power for p in path_specs(sci(channel=ch, paths=paths))) - 1) < 1e-12
    custom = sci(channel="CUSTOM", custom_paths=({"delay_ms": 0, "power_db": 0, "spread_hz": 1},
                                                 {"delay_ms": 2, "power_db": -6, "spread_hz": 1}))
    p = [q.power for q in path_specs(custom)]
    assert abs(sum(p) - 1) < 1e-12 and abs(10 * math.log10(p[1] / p[0]) + 6) < 1e-9


# --- Delay ---------------------------------------------------------------------------
@pytest.mark.parametrize("delay_ms", [0.25, 0.5, 1.3, 6.0])
def test_fractional_delay(delay_ms):
    x = tone(1000, 1.0)
    paths = lambda d: ({"delay_ms": d, "power_db": 0, "spread_hz": 0},)
    _, _, a, _ = run(sci(channel="CUSTOM", custom_paths=paths(0.0), noise_enabled=False), x)
    _, _, b, _ = run(sci(channel="CUSTOM", custom_paths=paths(delay_ms), noise_enabled=False), x)
    za, zb = analytic(a[FS // 4:-FS // 4]), analytic(b[FS // 4:-FS // 4])
    phase = np.angle(np.mean(za * np.conj(zb)))
    tau = phase / (2 * np.pi * 1000) * FS
    expected = delay_ms * FS / 1000
    expected -= round(expected / 44.1) * 44.1  # the phase is only known modulo one period
    assert abs(tau - expected) < 0.02


# --- Offset / FM / Doppler shift / fade --------------------------------------------------
def _peak(y):
    X = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    return np.fft.rfftfreq(len(y), 1 / FS)[np.argmax(X)]


@pytest.mark.parametrize("channel", ["WGN", "MPG"])
def test_offset_in_all_channels(channel):
    _, _, s, _ = run(sci(channel=channel, offset_hz=100, noise_enabled=False), tone(1500, 2.0))
    assert abs(_peak(s[FS // 2:]) - 1600) < 1.0


def test_fm_deviation():
    _, _, s, _ = run(sci(channel="WGN", fm_deviation_hz=50, fm_rate_hz=2, noise_enabled=False), tone(1500, 3.0))
    inst = np.diff(np.unwrap(np.angle(analytic(s[FS // 2:])))) * FS / (2 * np.pi)
    inst = inst[2000:-2000]
    assert abs(np.percentile(inst, 99.5) - 1550) < 3 and abs(np.percentile(inst, 0.5) - 1450) < 3


def test_custom_path_doppler_shift():
    paths = ({"delay_ms": 0, "power_db": 0, "spread_hz": 0, "shift_hz": -20},)
    _, _, s, _ = run(sci(channel="CUSTOM", custom_paths=paths, noise_enabled=False), tone(1500, 2.0))
    assert abs(_peak(s[FS // 2:]) - 1480) < 1.0


def test_flat_fade_on_signal_only():
    x = tone(1500, 4.0)
    e, _, s, n = run(sci(channel="WGN", snr_db=10, fade_depth_db=20, fade_rate_hz=0.5), x, block=1000)
    env = np.abs(analytic(s))
    t = np.arange(len(s)) / FS
    exp_db = -20 * 0.5 * (1 - np.cos(2 * np.pi * 0.5 * t))
    sl = slice(FS // 2, -FS // 2)
    got_db = 20 * np.log10(env[sl] / env[sl].max())
    # shift by the engine latency before comparing
    lat = int(round(e.latency_samples))
    assert np.max(np.abs(got_db[lat:] - exp_db[sl][:-lat])) < 0.5
    nr = [np.mean(n[k:k + FS // 2] ** 2) for k in range(FS, 3 * FS, FS // 2)]
    assert max(nr) / min(nr) < 1.1


# --- Reproducibility / block size ---------------------------------------------------------
def test_block_size_independence():
    cfg = sci(channel="MPD", paths=4, snr_db=5, fade_depth_db=6, fade_rate_hz=1, offset_hz=30)
    x = tone(1200, 1.5)
    ref = run(cfg, x, block=len(x))[1]
    for bs in (1, 37, 256, 1000):
        y = run(cfg, x[:5000] if bs == 1 else x, block=bs)[1]
        assert np.allclose(y, ref[:len(y)], atol=1e-12, rtol=0)


def test_seed_reproducible():
    x = tone(1500, 1.0)
    a = run(sci(channel="MPP", seed=7), x)[1]
    b = run(sci(channel="MPP", seed=7), x)[1]
    c = run(sci(channel="MPP", seed=8), x)[1]
    assert np.array_equal(a, b) and not np.allclose(a, c)


def test_clipping_is_counted_not_limited():
    e, y, _, _ = run(sci(channel="WGN", snr_db=40, ch1_in_level=3), tone(1500, 0.5, amp=0.5))
    assert e.status().clip_count > 0 and np.abs(y).max() > 1.0


def test_apply_config_generation():
    e = ScientificEngine(sci(channel="WGN"))
    gen = e.apply_config(e.config.with_changes(snr_db=3))
    e.process(np.zeros(64))
    assert e.status().applied_generation == gen and e.config.snr_db == 3


@pytest.mark.parametrize("bad", [dict(channel="CUSTOM"), dict(snr_db=50), dict(startup="original"),
                                 dict(custom_paths=({"delay_ms": 0, "power_db": 0, "spread_hz": 0},))])
def test_scientific_validation(bad):
    with pytest.raises(ConfigError):
        sci(**bad).validate()


def test_factory_picks_profile():
    from ionos.dsp.channel import create_engine
    from ionos.dsp.compat import CompatEngine
    assert isinstance(create_engine(ChannelConfig()), CompatEngine)
    assert isinstance(create_engine(sci()), ScientificEngine)


# ------------------------------------------------------------------ equal peak power
def _multitone(n, fs=44100, seed=3):
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    f = np.arange(600, 2700, 50.0)                      # OFDM-like: 42 tones, random phases
    x = np.sum(np.sin(2 * np.pi * f[:, None] * t + rng.uniform(0, 2 * np.pi, (len(f), 1))), axis=0)
    return 0.3 * x / np.max(np.abs(x))


@pytest.mark.parametrize("signal", ["sine", "multitone"])
def test_snr_peak_reference(signal):
    from ionos.dsp.scientific import ScientificEngine
    n = 44100 * 8
    x = 0.3 * np.sin(2 * np.pi * 1500 * np.arange(n) / 44100) if signal == "sine" else _multitone(n)
    cfg = ChannelConfig(profile="scientific", channel="WGN", snr_db=10.0, snr_reference="peak", calibration_s=1.0)
    eng = ScientificEngine(cfg)
    eng.process(x[:44100 * 2])              # calibration
    eng.reset_meter()
    eng.process(x[44100 * 2:])
    peak_snr = eng.measured_snr_db()
    rms_snr = eng.measured_snr_db("rms")
    crest_db = 20 * np.log10(np.max(np.abs(x[2000:])) / np.sqrt(np.mean(x[2000:] ** 2)))
    assert abs(peak_snr - 10.0) < 0.5
    # rms SNR is lower than the peak SNR by (crest factor - 3.01 dB), the crest of a sine
    assert abs(rms_snr - (10.0 - (crest_db - 3.0103))) < 0.6
    if signal == "multitone":
        assert crest_db > 8 and rms_snr < 6


def test_snr_peak_fixed_level_and_validation():
    from ionos.dsp.scientific import ScientificEngine
    x = 0.5 * np.sin(2 * np.pi * 1000 * np.arange(44100 * 3) / 44100)
    cfg = ChannelConfig(profile="scientific", channel="WGN", snr_db=6.0, snr_reference="peak",
                        signal_peak_dbfs=20 * np.log10(0.5))
    eng = ScientificEngine(cfg)
    eng.process(x)
    assert eng.status().calibrated and abs(eng.measured_snr_db() - 6.0) < 0.4
    with pytest.raises(ConfigError):
        ChannelConfig(snr_reference="peak").validate()            # compatibility: rms only
    with pytest.raises(ConfigError):
        ChannelConfig(profile="scientific", signal_peak_dbfs=-6.0).validate()  # needs snr_reference=peak
    with pytest.raises(ConfigError):
        ChannelConfig(profile="scientific", snr_reference="peak", signal_rms_dbfs=-12.0).validate()
