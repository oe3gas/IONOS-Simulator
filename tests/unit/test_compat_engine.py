import math

import numpy as np
import pytest

from conftest import FS, analytic, tone
from ionos.control.models import ChannelConfig, ConfigError
from ionos.dsp.compat import GAUS_FIR, UPDATE_US, CompatEngine


def engine(**kw):
    return CompatEngine(ChannelConfig(**kw), record_probes=kw.pop("probes", False))


# --- Doppler-Filter -----------------------------------------------------------
@pytest.mark.parametrize("f,ref_db", [(0.5, -2.17), (0.5856, -2.99), (1, -8.95), (2, -36.86), (3, -66.40)])
def test_doppler_fir_response(f, ref_db):
    h = GAUS_FIR.astype(float)
    H = abs(np.sum(h * np.exp(-2j * np.pi * f * np.arange(128) / 64))) / h.sum()
    assert abs(20 * np.log10(H) - ref_db) < 0.1


# --- I/Q ------------------------------------------------------------------------
@pytest.mark.parametrize("freq", [500, 1500, 3000])
def test_iq_quadrature(freq):
    e = CompatEngine(ChannelConfig(channel="WGN", noise_enabled=False), record_probes=True)
    e.process(tone(freq, 1.5))
    i = analytic(e.probe("delayI0")[FS // 2:FS])
    q = analytic(e.probe("delayQ0")[FS // 2:FS])
    phase = np.degrees(np.angle(np.mean(q * np.conj(i))))
    ratio = np.abs(q).mean() / np.abs(i).mean()
    assert abs(phase - 90.0) < 0.5        # Q leads I by 90 degrees (measured)
    assert abs(20 * np.log10(ratio)) < 0.5


def test_iq_no_block_artifacts():
    e = CompatEngine(ChannelConfig(channel="WGN", noise_enabled=False), record_probes=True)
    e.process(tone(1500, 1.0))
    q = e.probe("delayQ0")[FS // 4:]
    env = np.abs(analytic(q))[500:-500]
    assert env.max() / env.min() < 1.01


# --- WGN ------------------------------------------------------------------------
def test_wgn_no_random_amplitude_modulation_and_gain():
    e = engine(channel="WGN", noise_enabled=False, snr_db=40)
    y = e.process(tone(1500, 2.0))[:, 0]
    env = np.abs(analytic(y[FS // 2:]))[1000:-1000]
    assert env.max() / env.min() < 1.01
    sig, _ = CompatEngine.sn_gains(40, 3000)
    expected = 0.3 * 0.5 * 0.8498 * float(sig)
    assert abs(env.mean() / expected - 1) < 0.01


def test_wgn_latency():
    imp = np.zeros(4096)
    imp[1000] = 0.5
    y = engine(channel="WGN", noise_enabled=False).process(imp)[:, 0]
    # 4 blocks graph/buffer latency + LP group delay 59.5 + I delay 59
    assert np.argmax(np.abs(y)) - 1000 == 630


def test_both_outputs_carry_the_same_signal():
    y = engine(channel="MPP", snr_db=5).process(tone(1500, 1.0))
    assert np.array_equal(y[:, 0], y[:, 1])


def test_output_gain_levels():
    y1 = engine(channel="WGN", ch2_out_level=6).process(tone(1500, 0.5))
    assert np.allclose(y1[FS // 4:, 1], y1[FS // 4:, 0] * 0.5, atol=2 / 32768)


# --- S:N -------------------------------------------------------------------------
@pytest.mark.parametrize("bw", [3000, 6000])
def test_snr_gain_formula_exact(bw):
    for snr in range(-40, 41):
        c = 4.28 + 10 * math.log10(bw / (bw + 300))
        r = 10 ** ((snr + c) / 20)
        sig, noise = CompatEngine.sn_gains(snr, bw)
        assert abs(float(sig) - r / (1 + r)) < 1e-6
        assert abs(float(noise) - 1 / (1 + r)) < 1e-6


def test_mixer_receives_snr_gains():
    e = engine(channel="WGN", snr_db=-7, bandwidth_hz=6000)
    sig, noise = CompatEngine.sn_gains(-7, 6000)
    m = e.mix["mixChannels"].multiplier
    assert m[1] == int(sig * np.float32(65536)) and m[0] == int(noise * np.float32(65536))
    assert m[2] == 0 and m[3] == 0


def test_noise_is_bandlimited():
    e = CompatEngine(ChannelConfig(channel="WGN"), record_probes=True)
    e.process(np.zeros(FS * 2))
    n = e.probe("noise")[FS // 2:]
    X = np.abs(np.fft.rfft(n)) ** 2
    f = np.fft.rfftfreq(len(n), 1 / FS)
    inband = X[(f > 500) & (f < 2500)].mean()
    outband = X[(f > 5000) & (f < 15000)].mean()
    assert 10 * np.log10(inband / outband) > 40


# --- Flat Fade ---------------------------------------------------------------------
def test_flat_fade_follows_firmware_formula():
    e = engine(channel="WGN", snr_db=20, fade_depth_db=30, fade_rate_hz=1.0)
    seen = []
    for _ in range(int(2 * FS / 128)):
        e.process(np.zeros(128))
        t_ms = (e._t_samples * 1000) // FS
        t = np.float32(t_ms / 1000.0)
        exp = 20 - int(30 * 0.5 * (1 - math.cos(np.float32(1.0) * 2 * 3.14159 * t)))
        assert e.current_snr_db() == max(exp, -40)
        seen.append(e.current_snr_db())
    assert max(seen) == 20 and min(seen) <= -9


def test_fade_bounded_at_minus_40():
    e = engine(channel="WGN", snr_db=-20, fade_depth_db=40, fade_rate_hz=2.0)
    e.process(np.zeros(FS))
    assert min(e.current_snr_db() for _ in [0]) >= -40


# --- Multipath / Doppler ----------------------------------------------------------
@pytest.mark.parametrize("channel", ["MPG", "MPM", "MPP", "MPD"])
def test_doppler_update_rate(channel):
    e = engine(channel=channel)
    seconds = 4
    e.process(np.zeros(FS * seconds))
    expected = seconds * 1e6 / UPDATE_US[channel]
    assert abs(e.doppler_updates - expected) <= 2


@pytest.mark.parametrize("paths,taps", [(2, [59, 81]), (4, [59, 70, 81, 92])])
def test_mpg_tap_positions(paths, taps):
    e = engine(channel="MPG", paths=paths)
    assert e.delayI.position[:paths] == taps
    assert e.delayQ.position[:paths] == [t - 59 for t in taps]


def test_multipath_fading_varies_and_paths_independent():
    e = engine(channel="MPD", paths=4, noise_enabled=False)
    g = []
    for _ in range(20000):  # drive the control logic directly, about 156 s of channel time
        e._doppler_update()
        m12, m34 = e.mix["mixIQ12"].multiplier, e.mix["mixIQ34"].multiplier
        g.append([m12[1], m12[0], m12[3], m12[2], m34[1], m34[0], m34[3], m34[2]])
    g = np.array(g, float)
    assert np.all(g.std(axis=0) > 0)
    c = np.corrcoef(g.T)
    assert np.max(np.abs(c[np.triu_indices(8, 1)])) < 0.15


def test_wgn_offset_disabled_in_multipath_profile():
    with pytest.raises(ConfigError):
        ChannelConfig(channel="MPM", offset_hz=50).validate()


# --- Offset / FM ----------------------------------------------------------------------
@pytest.mark.parametrize("offset", [100, -100, 200])
def test_offset_sign_and_value(offset):
    y = engine(channel="WGN", offset_hz=offset, noise_enabled=False).process(tone(1500, 2.0))[FS // 2:, 0]
    X = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    f = np.fft.rfftfreq(len(y), 1 / FS)
    assert abs(f[np.argmax(X)] - (1500 + offset)) < 1.0


def test_fm_deviation():
    y = engine(channel="WGN", fm_deviation_hz=100, fm_rate_hz=1.0, noise_enabled=False
               ).process(tone(1500, 4.0))[FS:, 0]
    inst = np.diff(np.unwrap(np.angle(analytic(y)))) * FS / (2 * np.pi)
    inst = inst[2000:-2000]
    assert abs(np.percentile(inst, 99.5) - 1600) < 6
    assert abs(np.percentile(inst, 0.5) - 1400) < 6


def test_offset_path_level_matches_direct_path():
    a = engine(channel="WGN", noise_enabled=False).process(tone(1500, 1.0))[FS // 2:, 0]
    b = engine(channel="WGN", offset_hz=100, noise_enabled=False).process(tone(1500, 1.0))[FS // 2:, 0]
    assert abs(20 * np.log10(np.std(b) / np.std(a))) < 0.5


# --- Reproducibility / block sizes -------------------------------------------------
def _run(blocksize, cfg, x):
    e = CompatEngine(cfg)
    return np.concatenate([e.process(x[i:i + blocksize]) for i in range(0, len(x), blocksize)])


@pytest.mark.parametrize("channel", ["WGN", "MPD"])
def test_block_size_independence(channel):
    cfg = ChannelConfig(channel=channel, paths=4, snr_db=6, fade_depth_db=10, fade_rate_hz=2.0)
    x = tone(1000, 1.0)
    ref = _run(len(x), cfg, x)
    for bs in (1, 37, 128, 256, 1000):
        if bs == 1:
            y = _run(1, cfg, x[:3000])
            assert np.array_equal(y, ref[:3000])
        else:
            assert np.array_equal(_run(bs, cfg, x), ref)


def test_reproducible_with_seed_and_different_with_other_seed():
    x = tone(1500, 1.0)
    a = CompatEngine(ChannelConfig(channel="MPP", seed=1)).process(x)
    b = CompatEngine(ChannelConfig(channel="MPP", seed=1)).process(x)
    c = CompatEngine(ChannelConfig(channel="MPP", seed=2)).process(x)
    assert np.array_equal(a, b)
    assert not np.array_equal(a, c)


def test_reset_restarts_identically():
    x = tone(1500, 0.5)
    e = CompatEngine(ChannelConfig(channel="MPM", seed=5))
    a = e.process(x)
    e.reset()
    assert np.array_equal(e.process(x), a)


def test_original_startup_is_deterministic_and_cold():
    cfg = ChannelConfig(channel="MPD", seed=None, startup="original")
    a = CompatEngine(cfg)
    b = CompatEngine(cfg)
    x = tone(1500, 0.5)
    assert np.array_equal(a.process(x), b.process(x))
    # cold Gaussian FIRs: path weights start very small
    cold = CompatEngine(cfg)
    cold.process(np.zeros(128))  # first Doppler update at the first block boundary
    assert max(abs(v) for v in cold.mix["mixIQ12"].multiplier) < 100


# --- Configuration -----------------------------------------------------------------------
def test_apply_config_takes_effect_at_block_boundary():
    e = engine(channel="WGN", snr_db=10)
    gen = e.apply_config(e.config.with_changes(snr_db=-5))
    assert e.status().applied_generation < gen
    e.process(np.zeros(128))
    assert e.status().applied_generation == gen
    assert e.config.snr_db == -5


@pytest.mark.parametrize("bad", [dict(snr_db=41), dict(paths=3), dict(bandwidth_hz=2400),
                                 dict(fade_rate_hz=0.3), dict(fm_deviation_hz=3),
                                 dict(offset_hz=201), dict(channel="XYZ"), dict(ch1_in_level=9)])
def test_invalid_config_rejected(bad):
    with pytest.raises(ConfigError):
        ChannelConfig(**bad).validate()
