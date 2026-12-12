"""Signal-flow description for the GUI: the stages a configuration actually uses, with their values.

Everything here is derived from the validated configuration and the same
constants the engines use, so the diagram shows what the DSP does, not
illustrative numbers. The stage order follows the processing order.
"""
from __future__ import annotations

from typing import List, Optional

from ..dsp.compat import CONSTANTS, CompatEngine
from ..dsp.resample import resampling_step
from ..dsp.scientific import HILBERT_TAPS, path_specs
from .models import GAIN_LEVELS, ChannelConfig
from .standards import f1487_match, snr_ref_3khz

ENGINE_RATE = 44100


def _fmt(v: float) -> str:
    return f"{v:g}"


def signal_flow(cfg: ChannelConfig, device_rate: Optional[int] = None, inputs: str = "LR") -> dict:
    """Returns {"blocks": [...], "noise": {...}, "standard": {...}, "note": str}.

    Each block: name, values (list of short strings), active (bool), state, tip."""
    cfg = cfg.validate()
    compat = cfg.profile == "compatibility"
    wgn = cfg.channel == "WGN"
    bw = cfg.bandwidth_hz
    blocks: List[dict] = []

    def add(name, values, active=True, state=None, tip=""):
        blocks.append({"name": name, "values": values, "active": active,
                       "state": state or ("active" if active else "bypassed"), "tip": tip})

    src = {"L": "left input -> CH1", "R": "right input -> CH1", "LR": "L -> CH1, R -> CH2, mixed"}[inputs]
    rs_in = resampling_step("input", device_rate, ENGINE_RATE) if device_rate else None
    add("Input", [src, f"{device_rate or ENGINE_RATE} Hz"],
        tip="Audio from the input device. CH1 and CH2 are mixed like the hardware (half-duplex).")
    if rs_in:
        add("Resampler in", [f"{rs_in['from_hz']} -> {rs_in['to_hz']} Hz", f"{rs_in['taps']} taps"],
            tip="Approved sample-rate conversion to the 44.1 kHz core (Kaiser-windowed sinc, error below -90 dB).")

    g1, g2 = 100 * GAIN_LEVELS[cfg.ch1_in_level], 100 * GAIN_LEVELS[cfg.ch2_in_level]
    add("Input gain", [f"CH1 x{_fmt(g1)}, CH2 x{_fmt(g2)}", "int16, saturating" if compat else "float64"],
        tip="Input mixer gain (100 x level, as in the firmware). Set it so the input reaches the target level.")
    add("Low-pass FIR", [f"{bw // 1000} kHz", "120 taps, Q15" if compat else "120 taps, float64",
                         "SNR measurement band"],
        tip="Original 120-tap low-pass (3 or 6 kHz). Its pass band is also the band in which SNR is defined.")

    offset_active = (wgn if compat else True) and (cfg.offset_hz != 0 or cfg.fm_deviation_hz != 0)
    off_values = [f"offset {_fmt(cfg.offset_hz)} Hz",
                  f"FM {_fmt(cfg.fm_deviation_hz)} Hz @ {_fmt(cfg.fm_rate_hz)} Hz"]
    if compat:
        add("Offset / FM", [f"mix {CONSTANTS['lo_hz']} Hz, HP 7500 Hz"] + off_values, active=offset_active,
            state="active" if offset_active else ("off" if wgn else "bypassed (WGN only)"),
            tip="Up-mix to 7700 Hz, high-pass, down-mix with 7700 Hz minus the offset. "
                "On the hardware this path exists only in WGN.")
    else:
        add("Offset / FM", ["e^(j phi(t)) after the path sum"] + off_values, active=offset_active,
            state="active" if offset_active else "off",
            tip="Analytic signal multiplied by e^(j phi(t)) after the path sum; works in every channel.")

    if compat:
        hil = ["I: delay 59 samples", "Q: Hilbert 120 taps"]
    else:
        hil = [f"I: delay {(HILBERT_TAPS - 1) // 2} samples", f"Q: Hilbert {HILBERT_TAPS} taps"]
    add("Hilbert I/Q", hil, active=not wgn, state="bypassed (WGN)" if wgn else "active",
        tip="Splits the real signal into I and Q (Q shifted by 90 degrees) so that each path can be "
            "multiplied by a complex fading coefficient.")

    if wgn:
        add("Direct path", ["1 path, no fading", f"I gain {CONSTANTS['wgn_i0_gain']}" if compat else "gain 1"],
            tip="WGN: one direct path, no fading and no delay spread.")
    else:
        specs = path_specs(cfg)
        delays = " / ".join(_fmt(p.delay_ms) for p in specs)
        spreads = sorted({p.spread_hz for p in specs})
        vals = [f"{len(specs)} x Rayleigh", f"delay {delays} ms",
                "Doppler " + "/".join(_fmt(s) for s in spreads) + " Hz (2 sigma)"]
        if compat:
            vals.append(f"coef. update {CONSTANTS['update_us'][cfg.channel] / 1000:g} ms")
        else:
            vals.append("Lagrange fractional delay")
        add("Fading paths", vals,
            tip="Each path: delayed copy of I/Q times a slowly varying complex Gaussian coefficient "
                "(Rayleigh fading). Delays and Doppler spread come from the channel preset.")

    if compat:
        gs, gn = CompatEngine.sn_gains(int(cfg.snr_db), bw)
        sn_vals = [f"SNR {cfg.snr_db} dB", f"Gs {float(gs):.3f}", f"Gn {float(gn):.3f}"]
        sn_tip = ("Output = Gs x signal + Gn x noise with the original gain formula. "
                  "The real SNR depends on the input level (nominal at -12.7 dBFS RMS for 3 kHz).")
    else:
        if cfg.snr_reference == "peak":
            ref = (f"peak {cfg.signal_peak_dbfs:g} dBFS" if cfg.signal_peak_dbfs is not None
                   else f"peak auto ({cfg.calibration_s:g} s, then frozen)")
            sn_vals = [f"SNR {cfg.snr_db:g} dB (equal peak power)", "P_ref = A_peak^2 / 2", ref]
            sn_tip = ("Equal peak power: the noise is set from the power of a sine with the signal's peak "
                      "amplitude, so modems with a high crest factor get no advantage.")
        else:
            ref = (f"P_ref {cfg.signal_rms_dbfs:g} dBFS" if cfg.signal_rms_dbfs is not None
                   else f"P_ref auto ({cfg.calibration_s:g} s, then frozen)")
            sn_vals = [f"SNR {cfg.snr_db:g} dB", "P_n = P_ref 10^(-SNR/10)", ref]
            sn_tip = "Noise power is set from the calibrated long-term signal power P_ref, so the SNR is absolute."
    sn_vals.append(f"= {snr_ref_3khz(cfg.snr_db, bw):.1f} dB in 3 kHz")
    add("Sum + SNR", sn_vals, tip=sn_tip)

    fade = cfg.fade_depth_db > 0 and cfg.fade_rate_hz > 0
    add("Flat fade", [f"depth {_fmt(cfg.fade_depth_db)} dB", f"rate {_fmt(cfg.fade_rate_hz)} Hz"],
        active=fade, state="active" if fade else "off",
        tip="Slow periodic fade of the whole signal (QSB), 0-40 dB deep.")
    o1 = GAIN_LEVELS[cfg.ch1_out_level]
    add("Output gain", [f"CH1 OUT x{_fmt(o1)}", "to the routed outputs"],
        tip="Output gain and routing to the output device.")
    rs_out = resampling_step("output", ENGINE_RATE, device_rate) if device_rate else None
    if rs_out:
        add("Resampler out", [f"{rs_out['from_hz']} -> {rs_out['to_hz']} Hz", f"{rs_out['taps']} taps"],
            tip="Approved sample-rate conversion from the 44.1 kHz core to the device rate.")

    if compat:
        noise_vals = [f"white, amplitude {CONSTANTS['noise_amplitude']}", f"LP {bw // 1000} kHz",
                      "Park-Miller RNG"]
    else:
        noise_vals = ["Gaussian N(0,1)", f"LP {bw // 1000} kHz", f"PCG64, seed {cfg.seed}"]
    noise = {"values": noise_vals, "active": cfg.noise_enabled,
             "tip": "Noise generator, low-pass filtered to the channel bandwidth and added in the sum."}
    note = ("WGN: the signal goes directly to the sum; only noise is added." if wgn else
            "Values follow the IONOS 2.06 firmware." if compat else
            "Scientific: float64 core, normalised path powers (sum p = 1).")
    return {"blocks": blocks, "noise": noise, "standard": f1487_match(cfg.channel, cfg.paths, cfg.profile),
            "note": note}
