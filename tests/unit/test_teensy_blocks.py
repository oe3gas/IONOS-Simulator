import numpy as np
import pytest

from ionos.dsp import teensy as T
from ionos.dsp.compat import HP7500, LP3K, SINE_TABLE, hilbert_q15


# --- Random generators ------------------------------------------------------
def test_teensy_random_minimal_standard():
    # Park-Miller "minimal standard": from seed 1 the 10000th value is 1043618065
    r = T.TeensyRandom(1)
    for _ in range(10000):
        v = r.next()
    assert v == 1043618065


def test_teensy_random_seed_zero_uses_123459876():
    a, b = T.TeensyRandom(0), T.TeensyRandom(123459876)
    assert [a.next() for _ in range(5)] == [b.next() for _ in range(5)]


def test_teensy_random_range():
    r = T.TeensyRandom(7)
    vals = [r.randint(-100000, 100001) for _ in range(20000)]
    assert min(vals) >= -100000 and max(vals) <= 100000


def _carta_scalar(lo):
    """Literal translation of the Cortex-M7 branch of synth_whitenoise.cpp."""
    hi = 16807 * (lo >> 16)
    lo = 16807 * (lo & 0xFFFF)
    lo += (hi & 0x7FFF) << 16
    lo += hi >> 15
    lo = (lo & 0x7FFFFFFF) + (lo >> 31)
    return lo & 0xFFFFFFFF


def test_noise_white_matches_scalar_reference():
    n = T.NoiseWhite(1)
    n.amplitude(0.6452)
    level = int(0.6452 * 65536.0)
    lo, ref = 1, []
    for _ in range(3 * T.BLOCK):
        lo = _carta_scalar(lo)
        s = lo & 0xFFFF
        s = s - 0x10000 if s >= 0x8000 else s
        ref.append((level * s) >> 16)
    got = np.concatenate([n.update() for _ in range(3)])
    assert got.tolist() == ref


def test_noise_white_is_uniform():
    n = T.NoiseWhite(1)
    n.amplitude(0.6452)
    x = np.concatenate([n.update() for _ in range(400)]).astype(float)
    lim = 0.6452 * 32768
    hist, _ = np.histogram(x, bins=10, range=(-lim, lim))
    assert hist.min() > 0.9 * hist.mean() and hist.max() < 1.1 * hist.mean()


# --- FIR ----------------------------------------------------------------------
@pytest.mark.parametrize("coeffs", [LP3K, HP7500])
def test_fir_impulse_response(coeffs):
    f = T.FirQ15()
    f.begin(coeffs)
    imp = np.zeros(T.BLOCK, np.int16)
    imp[0] = 32767
    out = np.concatenate([f.process(imp), f.process(np.zeros(T.BLOCK, np.int16))])
    expected = (32767 * np.asarray(coeffs, dtype=np.int64)[::-1]) >> 15
    assert out[:120].tolist() == expected.tolist()


def test_hilbert_effective_order_equals_design_order():
    f = T.FirQ15()
    q = hilbert_q15()
    f.begin(q)
    # Because of the CMSIS time reversal the array acts in its original design order
    assert f.impulse_response.tolist() == q[::-1]


def test_fir_saturates():
    f = T.FirQ15()
    f.begin([16384] * 4)  # Summe 2.0
    out = f.process(np.full(T.BLOCK, 30000, np.int16))
    assert out.max() == 32767


def test_fir_state_survives_blocks():
    f1, f2 = T.FirQ15(), T.FirQ15()
    f1.begin(LP3K); f2.begin(LP3K)
    x = (np.random.default_rng(1).uniform(-1, 1, 4 * T.BLOCK) * 20000).astype(np.int16)
    y = np.concatenate([f1.process(x[i:i + T.BLOCK]) for i in range(0, len(x), T.BLOCK)])
    full = np.convolve(x.astype(np.int64), np.asarray(LP3K[::-1], np.int64))[:len(x)] >> 15
    assert y.tolist() == np.clip(full, -32768, 32767).tolist()


# --- Mixer / Multiply ----------------------------------------------------------
def test_mixer_q16_truncation_and_saturation():
    m = T.Mixer4()
    m.gain(0, 0.8498)
    assert m.multiplier[0] == int(np.float32(0.8498) * np.float32(65536))
    m.gain(1, 2.0)
    a = np.full(T.BLOCK, 20000, np.int16)
    out = m.process([a, a, None, None])
    assert out[0] == 32767  # saturated


def test_mixer_negative_rounds_toward_minus_infinity():
    m = T.Mixer4()
    m.gain(0, 0.5)
    out = m.process([np.full(T.BLOCK, -3, np.int16), None, None, None])
    assert out[0] == -2  # (-3*32768)>>16 = -1.5 -> -2


def test_multiply():
    a = np.full(T.BLOCK, 16384, np.int16)
    b = np.full(T.BLOCK, -32768, np.int16)
    assert T.multiply(a, b)[0] == -16384
    assert T.multiply(a, None) is None


# --- Delay -----------------------------------------------------------------------
@pytest.mark.parametrize("ms,samples", [(0.0, 0), (0.25, 11), (0.5, 22), (1.3378684807, 59),
                                        (1.3378684807 + 6.0, 324)])
def test_delay_rounding(ms, samples):
    assert T.Delay.ms_to_samples(ms) == samples


def test_delay_taps():
    d = T.Delay()
    d.delay(0, 0.0)
    d.delay(1, 1.3378684807 + 4.0)  # 235 Samples
    x = np.arange(5 * T.BLOCK, dtype=np.int64) % 30000
    outs0, outs1 = [], []
    for i in range(5):
        o = d.process(x[i * T.BLOCK:(i + 1) * T.BLOCK].astype(np.int16))
        outs0.append(o[0]); outs1.append(o[1])
    y0, y1 = np.concatenate(outs0), np.concatenate(outs1)
    assert np.array_equal(y0, x.astype(np.int16))
    assert np.array_equal(y1[235:], x[:-235].astype(np.int16))
    assert not y1[:235].any()


# --- Oscillators ---------------------------------------------------------------
def _peak_freq(x, fs=44100):
    X = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    k = np.argmax(X)
    # parabolische Interpolation
    a, b, c = np.log(X[k - 1:k + 2])
    return (k + 0.5 * (a - c) / (a - 2 * b + c)) * fs / len(x)


def test_sine_frequency_and_amplitude():
    s = T.Sine(SINE_TABLE)
    s.frequency(7700); s.amplitude(1.0)
    x = np.concatenate([s.update() for _ in range(200)]).astype(float)
    assert abs(_peak_freq(x) - 7700) < 0.05
    assert 32700 <= x.max() <= 32767


def test_sine_modulated_linear_fm():
    s = T.SineModulated(SINE_TABLE)
    s.frequency(7700); s.amplitude(1.0)
    mod = np.full(T.BLOCK, 3277, np.int16)  # ~ +0.1 -> +770 Hz
    x = np.concatenate([s.update_mod(mod) for _ in range(200)]).astype(float)
    assert abs(_peak_freq(x) - 7700 * (1 + 3277 / 32768)) < 0.5


def test_sine_zero_amplitude_sends_nothing_but_advances_phase():
    s = T.Sine(SINE_TABLE)
    s.frequency(1000); s.amplitude(0)
    assert s.update() is None
    assert s.phase_accumulator == (T.BLOCK * s.phase_increment) & 0xFFFFFFFF
