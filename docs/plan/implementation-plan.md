# IONOS software simulator: implementation plan (8 steps)

Basis: `IONOS_Software_Implementierungsspezifikation.md` (spec) and `HFSimulator-master.zip`,
firmware `src/HFSim_BFD_2_06/HFSim_BFD_2_06.ino` (F, 2793 lines) with the bundled
Teensy Audio Library `src/libraries/Audio` (v1.3).
Created 2026-12-12; step 8 added 2026-12-12; modem test lab (6b) added 2026-12-12.

| Step | Status |
|---|---|
| 1. Foundation and Teensy building blocks | done (PR 1) |
| 2. Offline DSP core "IONOS Compatibility" | done (PR 1) |
| 3. "Scientific Watterson" profile | done (PR 2) |
| 4. Offline tool | done (PR 3) |
| 5. Live audio | done (PR 4) |
| 6. API and web GUI | part 1 (live page, API) done (PR 6) |
| 6b. Modem test lab | 6b.1 equal peak power SNR in PR 7; 6b.2 `ionos modemtest` (ARDOP) in PR 8; 6b.3 `ionos report` in PR 9; 6b.4 test lab page in PR 10; VARA HF adapter in PR 11 |
| 6. part 2 (offline page, presets, diagnostics, help) | open, after 6b |
| 7–8 | open (test lab of step 7 moved to 6b) |

## Steps

### 1. Foundation and Teensy building blocks
**Goal:** project skeleton (Python, `pyproject.toml`, pytest), `dsp/constants.json`, license notices
(MIT, ARSFI), a short architecture decision record (ADR). Small, individually tested re-implementations
of the Teensy building blocks on which the compatibility mode is built.
**Reference:** spec appendix A (constants, checked against F: all 5 arrays identical). Audio library:
`filter_fir.*` (arm_fir_fast_q15, Q15), `mixer.h` (Q16 gain, clamping), `effect_delay.h`
(rounding `ms*Fs/1000+0.5`), `synth_sine.cpp` (phase accumulator, linear FM), `synth_whitenoise.cpp`
(Park-Miller LCG 16807), `analyze_fft1024`, `analyze_rms/peak`. Block size 128 samples.

### 2. Offline DSP core "IONOS Compatibility"
**Goal:** complete signal flow as `ChannelEngine`, block-wise with persistent state: input mixer,
LP FIR, I delay (59 samples) / Q Hilbert, delay taps, path weighting, WGN path (.5·.8498), noise,
SNR gains, flat fade (2.06 logic per PR-7), offset/FM via 7700 Hz up/downmix. Sample-accurate
coefficient updates instead of `micros()`.
**Reference:** F 184–235 (AudioConnections), 849–978 (bandwidth, tap delays, ApplyChannelMode),
590–770 (fir_float, QuadGauss12/34FIR128, polar method), 440–524 (AdjustS_N, Fade),
1160–1205 (offset/FM), 1843–1905 (setup, Hilbert reversal ×33702), 2552–2589 (update timers).
**Tests:** FIR impulse response, 1500 Hz I/Q, delay ±1 sample, Doppler FIR ±0.1 dB, exact SNR gain
formula, block size independence.

### 3. "Scientific Watterson" profile
**Goal:** true normal distribution, normalized path power (Σp=1), calibrated SNR via P_ref,
fractional delay, analytic frequency offset, independent seeds from a master seed, user-defined paths.
**Reference:** spec 3.2–3.4; `doc/Reference Documentation` (ITU-R F.520/F.1487, Watterson/Furman,
PathSim documentation) as background.
**Tests:** SNR ±0.5 dB, Rayleigh amplitude CDF, Doppler PSD, path independence.

### 4. Offline tool (first usable milestone)
**Goal:** CLI `ionos render` (WAV in/out, PCM16/24/float) and `ionos sweep`; result JSON with config,
seed, version, input hash, measured SNR, clipping. Modems can then be tested with files.
**Reference:** spec 4, 8.

### 5. Live audio
**Goal:** device list, separate input/output, ring buffer + DSP worker (callback without locks/logs),
stateful resampler (48 kHz ↔ 44.1 kHz), XRun/latency counters, duplex with two engines. Tests with
virtual cables on Windows/Linux/macOS.
**Reference:** spec 4–5; PR-8 (blocking output as a warning example).

### 6. Local API and web GUI
**Goal:** FastAPI (REST + telemetry WebSocket, applied configuration generation), Svelte UI with
4-step start, spectrum, presets, offline page, diagnostics; loopback only.
**Reference:** spec 6–7; FFT display F `PlotSpectrum` (1024 points, Hann).

### 6b. Modem test lab (modem comparison reports)
**Why:** the main use of the simulator is comparing HF data modems: ARQ throughput (bytes per minute)
versus SNR in 3 kHz for WGN/MPG/MPM/MPP/MPD with several channel seeds per point, failed runs counted
against the modem, payload growing with the SNR, as in the user's reference report (ARDOP vs. Data2g vs.
VARA). Replaces the "test lab" part of step 6 part 2 and step 7.
1. **Equal peak power SNR** (Scientific): `snr_reference = "rms" | "peak"`; peak = power of a sine with
   the signal's peak amplitude (A²/2), measured during calibration or given (`signal_peak_dbfs`).
2. **`ionos modemtest`**: drives two modem instances over their TCP host interfaces (ARDOP first:
   command port 8515 / data port 8516; VARA 8300/8301 later) through the live duplex simulator; per run
   channel, SNR, seed, payload, timeouts; results as JSONL/CSV with start/end, bytes delivered, session
   time, outcome; resumable; fake modem for CI.
3. **`ionos report`**: per channel a plot of bytes/min versus SNR (dB in 3 kHz) per modem, table with
   B/min, ratios between modems and "runs done", conditions as footnote; PDF and PNG/CSV.
4. **Test lab page** in the GUI: plan (modems, channels, SNR grid, seeds, payload table), estimated
   duration in real time, progress, results and report.

### 7. Legacy adapter, busy detector, release
**Goal:** TCP line adapter with the original command syntax (STATUS/LEVEL/HELP, ACK, TEST3K/TEST6K),
busy detector, test lab (sweeps with spread), PyInstaller packages per OS, documentation and test report.
**Reference:** F 1030–1255, 1257–1380, 1569–1640, 2610 ff., 2693–2793 (parser, busy, PrintHelp);
`tests/*.py` in the archive (39 source tests) as behavioral reference; release notes PR-4/5/7/8 and the
later additions (BUSY ACK fix, `TEST3K:<300..3300>`, `TEST6K:<300..6300>`).

### 8. VHF/UHF mobile channel profile (extension beyond the original)
**Why:** IONOS calls itself an HF/VHF simulator, but for VHF/UHF it only offers WGN plus sinusoidal flat
fade and FM offset/deviation (F line 73). It does not model multipath reflections, Rayleigh/Rice fading
or environments.
**Goal:** a separate profile "VHF Mobile" (not part of the compatibility mode):
- Rayleigh and Rice fading with K factor (line-of-sight component) and a Jakes (classic U-shaped)
  Doppler spectrum derived from carrier frequency and speed (f_D = v·f_c/c).
- Tapped-delay-line presets for environments, based on COST 207 profiles and adapted to VHF/UHF:
  dense urban (Bad Urban, BU), lightly built-up / suburban (Typical Urban, TU), open field (Rural Area,
  RA, Rice with high K), hilly terrain (HT). These delay spreads are in the µs range, far below one
  audio sample at 44.1 kHz. For narrow-band FM voice/data they therefore act almost like flat
  Rayleigh/Rice fading. Where the frequency selectivity matters (wider signals, discriminator distortion),
  the channel is applied at complex RF baseband to the FM signal (modulate → channel → demodulate);
  otherwise the equivalent flat fading model is used.
- Optional: FM effects after demodulation (threshold effect, click noise at low CNR, capture effect,
  de-emphasis), selectable as a "post-demodulation" model.
**Reference:** COST 207 final report (1989) channel models; Jakes, "Microwave Mobile Communications";
ITU-R P.1406 and M.1225 as background. Re-uses the fading and noise components from step 3.
**Tests:** Rice amplitude CDF for the given K, Jakes PSD (U shape, cut-off at f_D), level crossing rate and
average fade duration against theory, preset tap powers sum to 1.

## Gaps and contradictions between spec and code

1. **Many "open points" in the spec are already answered by the archive**, because Teensy Audio
   Library v1.3 is bundled: NoiseWhite is **uniformly** distributed (Park-Miller LCG, seed
   `1 + instance_count`); delay rounding `round(ms·Fs/1000)` → I delay 59 samples; FM is linear;
   mixer gains are truncated to Q16 and outputs saturate to int16. Only the Teensy core is missing
   (fetched separately: 44100 Hz, 128 samples per block; core 1.62.0 per release notes).
2. **The original RNG is deterministic** (no `randomSeed()`), but the S:N timer draws from the same
   generator in every loop pass, so the exact fading sequence cannot be reproduced. Recommendation:
   reproduce the distribution, not the sequence.
3. **Fade time base:** `Fade()` uses `millis()` since power-on. The software defines the zero point as
   engine start.
4. **Commit hash in the spec** has 37 instead of 40 hex digits and the ZIP contains no `.git`. Use REV 2.06 /
   build `e1eb36e` from the release notes plus the SHA-256 of the firmware file.
5. **The archive is newer than parts of the spec:** TEST3K/TEST6K reachable over serial, BUSY ACK fixed,
   test suite in `tests/`.
6. **Minor points:** the Hilbert FIR attenuates below 300 Hz. In multipath mode every Doppler update forces
   the direct branch (0.5), which silently disables offset/FM; this matches the spec but should be visible in
   the GUI.
