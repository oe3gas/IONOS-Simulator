# Offline tool: `ionos render` and `ionos sweep`

The offline tool sends WAV files through the same DSP engines that live operation will use. No audio hardware
is needed.

## Install

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
ionos version
```

## Render one file

```bash
# IONOS compatibility, multipath "moderate", SNR 10 dB
ionos render --input modem_tx.wav --output rx_mpm10.wav --channel MPM --snr 10

# Scientific profile with a fixed reference level and 16-bit output
ionos render --input modem_tx.wav --output rx.wav --profile scientific --channel MPD --snr 7.5 \
             --set signal_rms_dbfs=-16 --format pcm16

# Any configuration field via a JSON file and/or --set
ionos render --config my_channel.json --set fade_depth_db=10 --set fade_rate_hz=0.5 \
             --input tx.wav --output rx.wav
```

Each run writes a JSON report next to the output (or to `--report`). It contains the full configuration, the seed,
the software version, the SHA-256 of the input, sample rates, latency, clipping counters and the measured SNR.

| Option | Meaning |
|---|---|
| `--input-map stereo/left/right` | Required for multi-channel files. `stereo` feeds L to CH1 and R to CH2 and mixes them like the original. Mono files always feed CH1. |
| `--out-channels 1/2` | CH1 OUT only (default) or both outputs (both carry the same channel signal, as in the original). |
| `--format float32/pcm16/pcm24` | float32 is the reference format and keeps values above full scale. PCM is rounded and clipped, without dither. |
| `--output-rate` | Output sample rate; default is the input rate. The engines run at 44.1 kHz, other rates are resampled (Kaiser-windowed sinc, error below −90 dB). |
| `--allow-resample` | Required when the input or output rate is not 44100 Hz; without it such a file is rejected (exit code 2). |
| `--tail` | Seconds of silence appended so that the channel's latency and echoes are flushed (default 0.05). |
| `--compensate-latency` | Removes the simulator latency so input and output line up sample by sample. |

## Sample rates: no silent resampling

The engines run at 44.1 kHz, like the Teensy. A file at another rate is converted only with
`--allow-resample`; otherwise `render` and `sweep` stop with an error. Every conversion is shown: `render` prints a line such as

```
rates: input 48000 Hz -> engine 44100 Hz -> output 48000 Hz (RESAMPLED: input 48000->44100, output 44100->48000)
```

and the JSON report has a `resampling` section with `applied`, one entry per step (`stage`, `from_hz`,
`to_hz`, `ratio`, `taps`, `method`) and the same summary line. `sweep` prints the line once and adds a
`resampled` column to `summary.csv`.

## ITU-R F.1487 and the 3 kHz SNR reference

The report's `standard` section says whether the configuration is an ITU-R F.1487 condition: MPG, MPM and MPP
with 2 paths are the F.1487 mid-latitude quiet, moderate and disturbed conditions; MPD and the 4-path variants
are IONOS-specific. F.1487 does not fix an SNR reference bandwidth, so the `snr` section also gives
`target_db_3khz` and `measured_db_3khz`, the SNR referred to a 3 kHz noise bandwidth
(SNR + 10·log10(B/3000), i.e. +3.0 dB at 6 kHz). `summary.csv` has `snr_measured_db_3khz` and
`itu_r_f1487` columns.

## Parameter sweeps

```bash
ionos sweep --input tx.wav --outdir results/ --snr -10:30:2 --channels WGN,MPG,MPP \
            --paths 2,4 --bandwidths 3000 --seeds 1,2,3
```

Every combination is rendered (WGN only once per SNR and seed, since it has one path). The output directory gets one
WAV and one JSON report per run plus `summary.csv` and `summary.json`. `--no-audio` keeps only the reports,
`--max-runtime` stops the sweep after a given number of seconds.

## What "measured SNR" means

* **Scientific:** long-term signal power (after flat fade) over noise power, both in the simulator's LP band. With
  `signal_rms_dbfs` set, the measured value matches the target within the statistics of the fading.
* **Compatibility:** ratio of the signal and noise components at the output mixer, exactly as the firmware combines
  them. Like the hardware, the result depends on the input level, because the firmware sets the gains from the
  target SNR only. In WGN mode the measured SNR equals the target when the input tone has an RMS level of about
  **−12.7 dBFS (3 kHz)** or **−10.4 dBFS (6 kHz)** with input gain step 1; louder input gives a higher SNR.
  Multipath channels add about +1 dB (see `compat-deviations.md`).

For a modem test, the measured SNR in the report is the value to use when plotting results.
