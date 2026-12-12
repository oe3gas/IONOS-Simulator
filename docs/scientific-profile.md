# "Scientific Watterson" profile

A float64 implementation of the Watterson model with physically normalized channel and noise power. Use it for
absolute SNR tests; use the Compatibility profile to compare against an IONOS unit.

## Signal flow

```
input L/R -> input gains -> LP FIR (original 3/6 kHz design = measurement band)
  -> I: delay 191 samples / Q: Hilbert FIR 383 taps (Kaiser beta 7)  => z = I + jQ
  -> per path k: fractional delay d_k (3rd-order Lagrange) and complex gain c_k[n]
  -> sum -> optional offset/FM e^{j phi[n]} -> real part -> flat fade
  -> + Gaussian noise (LP-filtered, scaled to P_ref * 10^(-SNR/10)) -> output gains
```

## Definitions

| Quantity | Definition |
|---|---|
| Doppler spread | 2σ of the Gaussian Doppler PSD (ITU-R F.1487). MPG 0.1, MPM 0.5, MPP 1, MPD 2 Hz. |
| Path powers | Equal powers p_k = 1/N for the presets; CUSTOM paths use `power_db`, normalized so Σp_k = 1. |
| Fading process | complex N(0,1) innovations at f_u = max(50 Hz, 20 × spread), Gaussian FIR (±4σ_t), scaled to E\|c_k\|² = p_k, linear interpolation to 44.1 kHz. No instantaneous normalization. |
| SNR | Long-term signal power before flat fade over noise power, both after the LP (measurement band = LP output, 3 or 6 kHz). |
| P_ref | `signal_rms_dbfs` if given, otherwise measured once over `calibration_s` seconds of frames above −70 dBFS (fixed 256-sample grid), then frozen. Pauses do not change the noise level. |
| Flat fade | Signal only: 10^(−D(t)/20), D(t) = depth·(1−cos 2πft)/2. |
| Offset/FM | Allowed in all channels: φ(t) for f(t) = offset + dev·sin(2πf_m t), closed form, continuous across config changes. |
| Seeds | `SeedSequence(seed)` spawns independent PCG64 streams for noise and for each path. `seed=None` means seed 0. |

To convert the SNR to another noise bandwidth for white noise: SNR(B2) = SNR(B1) + 10·log10(B1/B2), e.g.
3000 → 2500 Hz: +0.79 dB.

## SNR reference: average or equal peak power

`snr_reference` selects what the SNR refers to:

* `"rms"` (default): the long-term average power of the wanted signal, P_ref (as above).
* `"peak"` (equal peak power): the power of a sine with the signal's peak amplitude, P_ref = A_peak²/2.
  A_peak is measured in the measurement band (after the input low-pass) during `calibration_s` and then
  frozen, or given as `signal_peak_dbfs`. Modem comparisons use this so that a modem with a high crest
  factor (e.g. OFDM) gets no advantage: at the same peak level it has less average power, and the
  noise does not follow it down.

For a sine both references give the same SNR. For a signal with crest factor C (dB) the average-power
SNR is lower than the peak SNR by C − 3.01 dB; reports give both (`measured_db_rms`,
`measured_db_peak`). The Compatibility profile always uses the average (like the hardware).

```bash
ionos render --profile scientific --snr-reference peak --channel MPM --snr 10 --input tx.wav --output rx.wav
```

## Latency

59.5 (LP) + 191 (Hilbert) + 1 (Lagrange look-ahead) = 251.5 samples (5.7 ms) plus the path delays.

## Validation (unit tests)

* WGN SNR within ±0.2 dB at −10…30 dB for 3 and 6 kHz, with explicit and automatic reference.
* MPD long-term SNR (90 s, 2 and 4 paths) within ±0.5 dB.
* Path power within ±10 %, Rayleigh CDF (max. deviation < 0.05), Doppler spread 2σ within ±10 %.
* Paths uncorrelated (|ρ| < 0.15 over 20 min channel time).
* Fractional delay error < 0.02 samples; offset, FM deviation and per-path Doppler shift by spectrum/phase.
* Bit-identical output for different block sizes (noise and calibration on a fixed sample grid).
