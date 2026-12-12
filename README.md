# IONOS-Sim

Software re-implementation of the IONOS HF channel simulator (firmware 2.06) for modem testing.
Status: steps 1–5 and the first part of step 6 of the implementation plan (`docs/plan/implementation-plan.md`): the offline DSP cores
in the profiles **IONOS Compatibility** (bit-level emulation of the Teensy firmware) and **Scientific Watterson**
(physically normalized float64 model, see `docs/scientific-profile.md`), and the offline command line tool
(`ionos render`, `ionos sweep`, see `docs/offline-cli.md`) and live audio through a sound card or virtual
audio cable (`ionos live`, see `docs/live-audio.md`), and a local web GUI with REST/WebSocket API
(`ionos serve`, see `docs/web-gui.md`), and the modem test lab (`ionos modemtest`, ARDOP and VARA HF over their TCP host
interfaces, see `docs/modem-test.md`).

## Installation (development)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"          # live audio, GUI, reports: pip install -e ".[dev,audio,gui,report]"
python -m pytest -q
# optionally including the comparison against the firmware:
IONOS_REF=/path/to/HFSimulator-master python -m pytest -q
```

## Command line

```bash
ionos render --input modem_tx.wav --output rx.wav --channel MPP --snr 10
ionos sweep  --input modem_tx.wav --outdir results/ --snr -10:30:2 --channels WGN,MPG,MPP --seeds 1,2,3
ionos devices
ionos live --device "CABLE" --channel MPM --snr 10 --unmute      # modem A -> channel -> modem B
ionos live --simulate --test-tone 1000 --duration 5             # no hardware needed
ionos serve                                                     # web GUI on http://127.0.0.1:8765/
ionos modemtest plan.json --out results/                        # ARDOP throughput runs (docs/modem-test.md)
ionos report results/ --out report/                             # PDF/PNG/CSV: bytes/min versus SNR
```

## Python example

```python
import numpy as np
from ionos.control.models import ChannelConfig
from ionos.dsp.compat import CompatEngine

fs = 44100
x = 0.3 * np.sin(2 * np.pi * 1500 * np.arange(10 * fs) / fs)
eng = CompatEngine(ChannelConfig(channel="MPM", paths=2, snr_db=10, seed=42))
y = eng.process(x)          # (n, 2): CH1 OUT, CH2 OUT, float +-1
print(eng.status())

# Scientific profile with calibrated SNR and user-defined paths
from ionos.dsp.channel import create_engine
sci = create_engine(ChannelConfig(profile="scientific", channel="CUSTOM", snr_db=6.5,
                                  signal_rms_dbfs=-13.5,
                                  custom_paths=({"delay_ms": 0, "power_db": 0, "spread_hz": 1.0},
                                                {"delay_ms": 2.5, "power_db": -3, "spread_hz": 1.0})))
y2 = sci.process(x)
```

Channels: WGN, MPG, MPM, MPP, MPD; 2/4 paths; 3000/6000 Hz; SNR −40…+40 dB; flat fade; offset and FM
(WGN only).

## Layout

* `ionos/dsp/teensy.py`: Teensy audio building blocks (FIR Q15, mixer, multiply, sine/FM, NoiseWhite, delay,
  random())
* `ionos/dsp/compat.py`: firmware signal graph and control logic (Doppler, S:N, fade)
* `ionos/dsp/scientific.py`: Scientific Watterson core; `ionos/dsp/channel.py`: engine factory
* `ionos/dsp/constants.json`: coefficients from firmware and library (`tools/extract_constants.py`)
* `ionos/dsp/resample.py`: stateful band-limited resampler
* `ionos/offline/`: WAV I/O and the render/sweep runner; `ionos/cli.py`: command line
* `ionos/api/`: FastAPI app, live session, web GUI (`static/`); `ionos/control/flow.py`: signal-flow description
* `ionos/audio/`: live audio (ring buffers, DSP worker, PortAudio backend, simulated backend, session)
* `ionos/control/models.py`: validated configuration
* `docs/adr/0001-…`: architecture decisions; `docs/compat-deviations.md`: sources, measurements, known
  deviations

Status: **software-validated, hardware equivalence not demonstrated.**

## Licenses

MIT. Coefficients taken from the IONOS firmware (MIT, Amateur Radio Safety Foundation, Inc.) and the sine table
from the Teensy Audio Library (MIT, Paul Stoffregen/PJRC), see `LICENSES/`. The random() algorithm
(avr-libc 1.6.4 / Park-Miller) was re-implemented independently; no code from the LGPL-licensed Teensy core
was copied.
