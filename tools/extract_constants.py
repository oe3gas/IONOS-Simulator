"""Erzeugt ionos/dsp/constants.json aus der Spezifikation (Anhang A) und der
Teensy-Audio-Bibliothek im Referenzarchiv.

Aufruf (Pfade als Argumente, Referenzarchiv nur lesen):
    python3 -I tools/extract_constants.py SPEC.md HFSimulator-master/ ionos/dsp/constants.json

Prüft zusätzlich, dass jedes Array der Spezifikation exakt mit der Firmware
übereinstimmt.
"""
import hashlib
import json
import re
import sys
from pathlib import Path


def numbers(body: str):
    body = re.sub(r"//[^\n]*", "", body)
    return [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", body)]


def main(spec_path, ref_root, out_path):
    spec = Path(spec_path).read_text(encoding="utf-8")
    ref = Path(ref_root)
    fw_path = ref / "src/HFSim_BFD_2_06/HFSim_BFD_2_06.ino"
    fw = fw_path.read_text(encoding="utf-8", errors="replace")
    data = json.loads(re.search(r"```\s*json\n(.*?)```", spec, re.S).group(1))

    for name, values in data["arrays"].items():
        m = re.search(r"\b" + re.escape(name) + r"\s*\[[^\]]*\]\s*=?\s*\{(.*?)\}", fw, re.S)
        if not m:
            raise SystemExit(f"{name}: nicht in der Firmware gefunden")
        fw_vals = numbers(m.group(1))
        if fw_vals != values:
            raise SystemExit(f"{name}: Spezifikation weicht von der Firmware ab")

    waves = (ref / "src/libraries/Audio/data_waveforms.c").read_text(encoding="utf-8")
    m = re.search(r"AudioWaveformSine\[257\]\s*=\s*\{(.*?)\}", waves, re.S)
    sine = [int(v) for v in numbers(m.group(1))]
    assert len(sine) == 257

    out = {
        "schema_version": 1,
        "provenance": {
            "firmware": "src/HFSim_BFD_2_06/HFSim_BFD_2_06.ino (REV 2.06)",
            "firmware_sha256": hashlib.sha256(fw_path.read_bytes()).hexdigest(),
            "teensy_audio_library": "src/libraries/Audio (library.properties version=1.3)",
            "sine_table_source": "src/libraries/Audio/data_waveforms.c AudioWaveformSine[257]",
            "licenses": "Firmware: MIT, Amateur Radio Safety Foundation, Inc.; "
                        "Teensy Audio Library: MIT, Paul Stoffregen / PJRC. Siehe LICENSES/.",
        },
        "arrays": data["arrays"],
        "teensy_sine_table": sine,
        "I_delay_ms": data["I_delay_ms"],
        "snr_calibration_db": data["snr_calibration_db"],
        "noise_amplitude": data["noise_amplitude"],
        "lo_hz": data["lo_hz"],
        "update_us": data["update_us"],
        "hilbert_scale": 33702,
        "wgn_i0_gain": 0.8498,
        "direct_path_gain": 0.5,
        "downmix_path_gain": 2.0819,
        "fm_amplitude_per_level": 0.0129870129870,
        "gain_levels": [0.0, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0],
        "doppler_sigma": {"2": 4.0, "4": 4.0 / 1.41421},
    }
    Path(out_path).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print("OK:", out_path)


if __name__ == "__main__":
    main(*sys.argv[1:4])
