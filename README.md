# IONOS-Sim

Software-Nachbau des IONOS HF-Kanalsimulators (Firmware 2.06) für Modemtests.
Stand: Schritt 1 + 2 des Umsetzungsplans, also der Offline-DSP-Kern im Profil
**IONOS Compatibility**. Noch ohne Audio-Geräte, CLI, API und GUI.

## Installation (Entwicklung)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python -m pytest -q
# optional mit Abgleich gegen die Firmware:
IONOS_REF=/pfad/zu/HFSimulator-master python -m pytest -q
```

## Beispiel

```python
import numpy as np
from ionos.control.models import ChannelConfig
from ionos.dsp.compat import CompatEngine

fs = 44100
x = 0.3 * np.sin(2 * np.pi * 1500 * np.arange(10 * fs) / fs)
eng = CompatEngine(ChannelConfig(channel="MPM", paths=2, snr_db=10, seed=42))
y = eng.process(x)          # (n, 2): CH1 OUT, CH2 OUT, float +-1
print(eng.status())
```

Kanäle: WGN, MPG, MPM, MPP, MPD; 2/4 Pfade; 3000/6000 Hz; SNR −40…+40 dB;
Flat Fade; Offset und FM (nur WGN).

## Aufbau

* `ionos/dsp/teensy.py`: Teensy-Audio-Bausteine (FIR Q15, Mixer, Multiply, Sinus/FM,
  NoiseWhite, Delay, random())
* `ionos/dsp/compat.py`: Signalgraph der Firmware und Steuerlogik (Doppler, S:N, Fade)
* `ionos/dsp/constants.json`: Koeffizienten aus Firmware und Bibliothek (`tools/extract_constants.py`)
* `ionos/control/models.py`: validierte Konfiguration
* `docs/adr/0001-…`: Architekturentscheidungen; `docs/compat-abweichungen.md`: Quellen,
  Messwerte, bekannte Abweichungen

Status: **Software-validiert, Hardwaregleichheit nicht nachgewiesen.**

## Lizenzen

MIT. Übernommene Koeffizienten stammen aus der IONOS-Firmware (MIT, Amateur Radio Safety
Foundation, Inc.), die Sinustabelle aus der Teensy Audio Library (MIT, Paul Stoffregen/PJRC),
siehe `LICENSES/`. Der random()-Algorithmus (avr-libc 1.6.4 / Park-Miller) ist eigenständig
nachimplementiert, es wurde kein Code aus dem LGPL-lizenzierten Teensy-Core übernommen.
