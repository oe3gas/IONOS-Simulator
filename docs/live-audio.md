# Live audio (`ionos live`)

`ionos live` runs a channel engine on live audio: a modem or SDR program sends its audio to a sound card
or a virtual audio cable, the simulator processes it, and a second program receives the faded, noisy
signal. It uses the same engines as the offline tool, so a given configuration sounds the same live and
offline (apart from the device resampling).

## Installation

Live audio needs [python-sounddevice](https://python-sounddevice.readthedocs.io/) and PortAudio:

```bash
pip install -e ".[audio]"        # or: pip install sounddevice
```

* Windows and macOS: the sounddevice wheel bundles PortAudio.
* Linux: install the PortAudio library from the distribution, e.g. `sudo apt install libportaudio2`.

Everything else (offline tool, tests, `ionos live --simulate`) works without it.

## Quick start

```bash
ionos devices                                    # list devices, < marks default input, > default output
ionos live --simulate --test-tone 1000 --unmute --duration 5   # check the pipeline without hardware
ionos live --device "CABLE" --rate 48000 --allow-resample     # device fixed at 48 kHz: resampling approved
ionos live --device "CABLE" --channel MPM --snr 10            # modem A -> channel -> modem B
```

The output starts **muted**, so nothing is transmitted by accident; type `unmute` (or pass `--unmute`).
While it runs, a status line shows levels, latency, DSP load, target and measured SNR per route, and any
clipping, buffer overflow/underflow, drift corrections or device xruns. `--status-json FILE` appends the
same data as JSON lines for logging.

### Commands while running

| Command | Effect |
|---|---|
| `mute` / `unmute` | silence the output / enable it |
| `tone 1000` / `tone off` | replace the input by a test tone at −12.7 dBFS RMS (the Compatibility SNR calibration point) on the left input (CH1); the right input is silenced |
| `set snr_db=6` | change a configuration field on all routes |
| `set channel=MPD route 1` | change a field on one route |
| `status` | print one status line |
| `quit` (or Ctrl-C, Ctrl-D) | stop |

`set` accepts every field of the configuration (`docs/offline-cli.md`); invalid values are rejected and
the running configuration stays as it was. A change takes effect at the engine's next block; the
measured SNR is reset so that it refers to the new setting.

## Routes

A route connects device input channels to one channel engine and that engine's CH1 OUT to one or more
device output channels.

| Route | Meaning |
|---|---|
| `--route L:0` (default) | left input -> channel -> output channel 0 |
| `--route R:1` | right input -> channel -> output channel 1 |
| `--route LR:0,1` | left and right mixed like the original hardware (CH1 + CH2), result to both outputs |
| `--duplex` | shorthand for `--route L:0 --route R:1`: two independent engines for the two directions |
| `--route L:0@a.json` | this route uses the base configuration overlaid with `a.json` |

Routes without their own file use the base configuration with `seed + route index`, so the two
directions of a duplex link never fade identically. Route 0 keeps the seed you gave.

## Devices, sample rate and latency

* `--device` selects input and output by index or by part of the name; `--input-device` and
  `--output-device` select them separately. Without them the system defaults are used.
* Same device for input and output: one duplex stream with one clock, no drift.
* Different devices: separate input and output streams. Their clocks drift slightly apart; the worker
  keeps the output buffer between one and six blocks by dropping or inserting whole blocks of silence
  and counts every correction (`drift -dropped/+inserted` in the status line).
* `--rate` (default 44100) is the device rate. The engines run at 44.1 kHz like the Teensy; at another rate
  (only with `--allow-resample`) the audio is resampled in and out with the band-limited resampler from
  step 4 (error below −90 dB).
* Resampling is never silent: at start `ionos live` prints the rate chain (e.g. `rates: input 48000 Hz
  -> engine 44100 Hz -> output 48000 Hz (RESAMPLED: ...)`), the status line shows
  `48000<->44100 Hz RESAMPLED` or `44100 Hz native`, and the telemetry/JSON status has `engine_rate` and a
  `resampling` list. The default `--rate 44100` needs no resampling; any other rate is refused unless you
  add `--allow-resample`.
* The operating system can also convert rates without telling the simulator: Windows in shared mode
  (WASAPI/MME/DirectSound) resamples to the "Default Format" set in the Sound control panel (device Properties > Advanced), PipeWire and
  PulseAudio resample to the graph rate, and macOS to the device rate in "Audio MIDI Setup". To avoid that,
  set the device or virtual cable itself to the rate you pass with `--rate`, or use WASAPI exclusive mode
  or ASIO. The simulator cannot detect conversions that happen outside it.
* `--block` (default 256 frames) and `--latency low|high` trade latency against robustness. The status
  line shows the total latency: input buffer + engine (Compatibility 630.5 samples at 44.1 kHz) +
  resamplers + output buffer, typically 30–40 ms at 48 kHz and 256 frames.

The audio callback only copies frames into and out of lock-free ring buffers; all DSP runs in a
separate worker thread. Nothing is buffered without limit: input that the worker cannot keep up with is
dropped and counted as overflow, and a late worker shows up as output underflow.

## Routing between programs

You need a virtual cable (or two physical sound cards with a loopback cable) between the modem program
and the simulator.

**Windows.** Install a virtual audio cable such as VB-CABLE. One-way: modem A plays to
"CABLE Input", the simulator records from "CABLE Output" and plays to the speakers or to a second cable
that modem B records from. For a duplex link you need two cables (e.g. VB-CABLE A and B) and either two
routes on a stereo device or two simulator instances. Prefer the WASAPI or ASIO devices that
`ionos devices` lists for lower latency; MME adds latency.

**Linux (PipeWire/PulseAudio).** Create virtual sinks, e.g.
`pactl load-module module-null-sink sink_name=ionos_tx` and `... sink_name=ionos_rx`. Modem A plays to
`ionos_tx`, the simulator records from `ionos_tx.monitor` and plays to `ionos_rx`, modem B records from
`ionos_rx.monitor`. Assign the streams with `pavucontrol` or `qpwgraph`. With plain ALSA the
`snd-aloop` module provides loopback devices.

**macOS.** Install a virtual device such as BlackHole (2ch or 16ch). For a duplex link use a 16-channel
device and separate channel pairs, or create an aggregate device in "Audio MIDI Setup".

### Levels

Set the modem's output so that the simulator's input level reads about −13 dBFS RMS in the status line.
In the Compatibility profile the SNR depends on the input level exactly as on the hardware; it matches
the target at −12.7 dBFS RMS (3 kHz) or −10.4 dBFS RMS (6 kHz), see `docs/compat-deviations.md`. The
Scientific profile calibrates the signal power itself (`signal_rms_dbfs` or automatic calibration).

## Testing without hardware

`ionos live --simulate` replaces the sound card by a simulated device that delivers silence (or the test
tone) in real time. The unit tests (`tests/unit/test_live_audio.py`) drive the pipeline block by block
with the same fake backend: tone pass-through at 44.1 and 48 kHz, duplex independence, start muted,
configuration changes, and drift control with ±5000 ppm clock offset.

Not covered by automatic tests: real devices, host APIs and virtual cables. Those still need a manual
check on each operating system.
