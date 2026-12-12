# Compatibility profile: sources, measurements, deviations

## Resolved points (spec section 10 "open")

| Point | Result | Source |
|---|---|---|
| Sample rate / block size | 44100.0 Hz, 128 samples | cores/teensy4/AudioStream.h (tag 1.62) |
| Q15 FIR order | CMSIS reverses: effective h[j] = c[N-1-j]. For the Hilbert this yields exactly the Iowa Hills design order. | filter_fir.*, F 1884–1888 |
| FIR arithmetic | 32-bit accumulator (wraps), >>15, saturation to int16 | arm_fir_fast_q15 |
| Hilbert | Q leads I by +90.0°; level Q/I 0 dB ±0.2 dB from 500 to 3000 Hz, −0.8 dB at 300 Hz | test `test_iq_quadrature` |
| Delay rounding | n = (ms·44.1)+0.5 truncated: I 59, 0.25 ms → 11, 0.5 ms → 22 | effect_delay.h |
| NoiseWhite | Park-Miller LCG (16807), seed 1, output (level·int16(lo))>>16: **uniform** | synth_whitenoise.* |
| FM characteristic | linear: f = f0·(1+mod/32768); deviation = 100·L Hz | synth_sine.cpp, F 1181 |
| Mixer | gain → int(gain·65536) (float32), ssat16 per input, qadd16 | mixer.* |
| Doppler RNG | avr-libc random(), seed 0 → 123459876 | cores/teensy4/WMath.cpp |
| Offset sign | +100 Hz: 1500 → 1600 Hz | test `test_offset_sign_and_value` |

## Measurements from the emulation

* **Total latency WGN: 630 samples (14.3 ms):** 3 blocks of graph latency (input LP, delayI, i2s output)
  plus 1 block of buffering, LP group delay 59.5 and I delay 59.
* **SNR calibration point:** the firmware sets the gains from the target SNR only, so the actual SNR depends on the
  input level. In WGN mode the measured SNR equals the target at an input RMS of about −12.7 dBFS (3 kHz) or
  −10.4 dBFS (6 kHz), input gain step 1.
* **Offset branch** (up/downmix ×2.0819) and direct branch (×0.5) have the same level at 1500 Hz
  (< 0.5 dB difference).
* **Mean channel power multipath vs. WGN:** Σ E|c_k|² = 0.906 (2 paths) or 0.935 (4 paths), WGN
  0.8498² = 0.722. Multipath channels are thus **about +1.0 dB (2 paths) / +1.1 dB (4 paths)** above WGN
  at the same noise power. The original SNR in MP modes is therefore slightly better than set (valid only if
  the emulation is right; a hardware measurement is pending).

## Deliberate simplifications (documented, not silent)

1. **S:N update at every block boundary.** The original checks `elapsed > random(2000,5000)` µs in every
   loop() pass; the gain takes effect with the next block (2.9 ms). Without flat fade the gains are constant,
   so the result is identical. With flat fade the original may hold the old gain for single blocks longer.
2. **Random sequence of the Doppler values.** In the device the S:N timer consumes the same random()
   sequence in every loop() pass, so the exact sequence depends on the loop speed and is not reproducible.
   The emulation uses a dedicated random() stream for Doppler only: same distribution, different realization.
3. **Gaussian FIR in float32 with np.dot.** The summation order differs from the C loop; differences are in
   the last float32 digit.
4. **Fade time zero = engine start** (original: millis() since power-on).
5. **Start state.** `startup="warm"` pre-fills the Gaussian FIRs with 128 updates. `startup="original"`
   starts cold as after boot (MPG: about 20 s to settle).
6. **Not emulated:** analyzers (peak/RMS/FFT) as graph objects, TEST3K/TEST6K test modes, busy detector,
   EEPROM, display. Test tone and test modes come with the legacy adapter (step 7).
7. **Command order effects.** In the original, e.g., the OFFSET command switches FM modulation off
   (`sine_VLF.amplitude(0)`) until FM RATE is set again. The engine always applies the complete
   configuration state instead. The legacy adapter must reproduce this effect if needed.
8. **Input level.** Default is step 1 (×1) instead of the original {4,4,7,7} (×10 at the input). The original
   value assumes hardware levels around 100 mV p-p. The steps themselves are unchanged.

## Still open

* Hardware comparison (frequency response, latency, SNR, Doppler PSD) with a real IONOS 2.06.
* Saturation behavior of the SGTL5000 codec (input/output levels) is not part of the DSP emulation.
