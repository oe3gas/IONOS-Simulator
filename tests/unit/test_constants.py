"""Constants against firmware and Teensy library (the firmware comparison needs the
unpacked reference archive: environment variable IONOS_REF=path/to/HFSimulator-master)."""
import os
import re
from pathlib import Path

import numpy as np
import pytest

from ionos.dsp.compat import CONSTANTS, GAUS_FIR, hilbert_q15

REF = os.environ.get("IONOS_REF")


def test_array_lengths():
    a = CONSTANTS["arrays"]
    assert len(a["gaus_fir_coeffs"]) == 128
    for k in ("sht7500HzHPCoef", "sht3KHzLPFIRCoeffRev2", "sht6KHzLPFIRCoeffRev2",
              "dblHilbertFIR_IowaHills_119TapsCoeff"):
        assert len(a[k]) == 120
    assert a["dblHilbertFIR_IowaHills_119TapsCoeff"][119] == 0.0
    assert len(CONSTANTS["teensy_sine_table"]) == 257


def test_doppler_fir_sums_to_one():
    assert abs(float(GAUS_FIR.astype(float).sum()) - 1.0) < 1e-6


def test_hilbert_is_antisymmetric_and_reversed():
    dbl = np.array(CONSTANTS["arrays"]["dblHilbertFIR_IowaHills_119TapsCoeff"][:119])
    assert np.max(np.abs(dbl + dbl[::-1])) < 1e-12
    q = hilbert_q15()
    assert q[119] == int(dbl[0] * 33702) and q[0] == 0


@pytest.mark.skipif(not REF, reason="reference archive not given (IONOS_REF)")
def test_arrays_match_firmware():
    fw = (Path(REF) / "src/HFSim_BFD_2_06/HFSim_BFD_2_06.ino").read_text(errors="replace")
    for name, values in CONSTANTS["arrays"].items():
        body = re.search(r"\b" + name + r"\s*\[[^\]]*\]\s*=?\s*\{(.*?)\}", fw, re.S).group(1)
        body = re.sub(r"//[^\n]*", "", body)
        nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", body)]
        assert nums == values, name
