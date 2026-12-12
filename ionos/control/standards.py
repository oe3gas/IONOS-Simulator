"""Relation of the channel presets to ITU-R F.1487 and SNR reference bandwidths.

ITU-R F.1487 (HF modem testing with Watterson channel simulators) defines the
mid-latitude conditions used by the IONOS presets MPG, MPM and MPP (2 paths,
equal power, Gaussian Doppler spectrum, spread = 2 sigma). MPD and the
4-path variants are IONOS-specific and not part of F.1487. F.1487 itself does
not fix an SNR reference bandwidth; 3 kHz is the common reference, so every
SNR is also given referred to 3 kHz.
"""
from __future__ import annotations

from math import log10
from typing import Optional

F1487 = {
    "MPG": "mid-latitude quiet (0.5 ms, 0.1 Hz)",
    "MPM": "mid-latitude moderate (1 ms, 0.5 Hz)",
    "MPP": "mid-latitude disturbed (2 ms, 1 Hz)",
}
REFERENCE_BW_HZ = 3000


def f1487_match(channel: str, paths: int, profile: str = "compatibility") -> dict:
    """Says whether a configuration corresponds to an ITU-R F.1487 condition."""
    if channel == "WGN":
        return {"itu_r_f1487": None, "note": "noise only, no multipath channel"}
    if channel == "CUSTOM":
        return {"itu_r_f1487": None, "note": "user-defined paths"}
    if channel in F1487 and paths == 2:
        return {"itu_r_f1487": F1487[channel], "note": "matches ITU-R F.1487"}
    if channel in F1487:
        return {"itu_r_f1487": None,
                "note": f"IONOS-specific 4-path variant of F.1487 {F1487[channel].split(' (')[0]}"}
    return {"itu_r_f1487": None, "note": "IONOS-specific (not an ITU-R F.1487 condition)"}


def snr_ref_3khz(snr_db: Optional[float], bandwidth_hz: float) -> Optional[float]:
    """SNR in a 3 kHz noise bandwidth, for a signal inside the channel band:
    SNR_3k = SNR_B + 10 log10(B / 3000)."""
    if snr_db is None:
        return None
    return float(snr_db) + 10 * log10(bandwidth_hz / REFERENCE_BW_HZ)
