"""Offline rendering of WAV files through a channel engine, plus parameter sweeps.

Uses exactly the same DSP engines as live operation. Every render writes a
report with configuration, seed, software version, input hash, latency,
clipping and the measured SNR, so results can be reproduced and compared.
"""
from __future__ import annotations

import csv
import hashlib
import itertools
import json
import math
import platform
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable, Optional

import numpy as np

from .. import __version__
from ..control.models import ChannelConfig
from ..dsp.channel import create_engine
from ..control.standards import REFERENCE_BW_HZ, f1487_match, snr_ref_3khz
from ..dsp.resample import Resampler, rate_summary, resampling_step
from .wav import read_wav, write_wav

ENGINE_RATE = 44100
INPUT_MAPS = ("stereo", "left", "right")


class RenderError(ValueError):
    pass


def _sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _map_input(x: np.ndarray, input_map: Optional[str]) -> np.ndarray:
    """Returns (frames, 2) for the simulator inputs CH1 (L) and CH2 (R)."""
    frames, channels = x.shape
    out = np.zeros((frames, 2))
    if channels == 1:
        if input_map not in (None, "left"):
            raise RenderError("a mono file always feeds CH1; use no --input-map or 'left'")
        out[:, 0] = x[:, 0]
        return out
    if input_map is None:
        raise RenderError("the input file has several channels: choose --input-map "
                          "stereo (L->CH1, R->CH2, mixed like the original), left or right")
    if input_map not in INPUT_MAPS:
        raise RenderError(f"--input-map must be one of {INPUT_MAPS}")
    if input_map == "stereo":
        out[:, :] = x[:, :2]
    elif input_map == "left":
        out[:, 0] = x[:, 0]
    else:
        out[:, 0] = x[:, 1]
    return out


def _resample_columns(x: np.ndarray, fs_in: int, fs_out: int) -> np.ndarray:
    if fs_in == fs_out:
        return x
    cols = []
    for c in range(x.shape[1]):
        r = Resampler(fs_in, fs_out)
        y = np.concatenate([r.process(x[:, c]), r.flush()])
        n_out = int(round(len(x) * fs_out / fs_in))
        cols.append(np.pad(y, (0, max(0, n_out - len(y))))[:n_out])
    return np.stack(cols, axis=1)


def render(config: ChannelConfig, input_path, output_path, *, input_map: Optional[str] = None,
           out_channels: int = 1, fmt: str = "float32", tail_s: float = 0.05,
           compensate_latency: bool = False, output_rate: Optional[int] = None,
           report_path=None, progress: Optional[Callable[[float], None]] = None,
           chunk: int = 44100, allow_resample: bool = False) -> dict:
    """Renders input_path through the channel and writes output_path (+ JSON report).

    The engine runs at 44.1 kHz. Other input or output rates are converted and
    a conversion happens only with allow_resample=True, and every conversion
    is listed in the report (`resampling`). Without it such a file is rejected."""
    config = config.validate()
    if out_channels not in (1, 2):
        raise RenderError("out_channels must be 1 or 2")
    if not (0 <= tail_s <= 10):
        raise RenderError("tail_s must be 0..10 s")
    t0 = time.perf_counter()
    x, info = read_wav(input_path)
    if info.frames == 0:
        raise RenderError("the input file contains no samples")
    rate_out = int(output_rate or info.sample_rate)
    steps = [st for st in (resampling_step("input", info.sample_rate, ENGINE_RATE),
                           resampling_step("output", ENGINE_RATE, rate_out)) if st]
    if steps and not allow_resample:
        raise RenderError(f"resampling needed but not allowed: {rate_summary(info.sample_rate, ENGINE_RATE, rate_out)}."
                          f" Use a {ENGINE_RATE} Hz input (and output rate) or allow it explicitly"
                          " (--allow-resample).")
    mapped = _map_input(x, input_map)
    in_peak = float(np.max(np.abs(mapped))) if len(mapped) else 0.0
    sig = _resample_columns(mapped, info.sample_rate, ENGINE_RATE)
    sig = np.concatenate([sig, np.zeros((int(round(tail_s * ENGINE_RATE)), 2))])

    engine = create_engine(config)
    outs = []
    for i in range(0, len(sig), chunk):
        outs.append(engine.process(sig[i:i + chunk]))
        if progress:
            progress(min(1.0, (i + chunk) / len(sig)))
    y = np.concatenate(outs)
    latency = float(engine.latency_samples)
    if compensate_latency:
        k = int(round(latency))
        y = np.concatenate([y[k:], np.zeros((k, 2))])
    y = y[:, :out_channels]
    y = _resample_columns(y, ENGINE_RATE, rate_out)
    out_clipped = int(np.count_nonzero(np.abs(y) > 1.0))
    write_wav(output_path, y, rate_out, fmt)

    status = engine.status()
    report = {
        "software": {"name": "ionos-sim", "version": __version__,
                     "python": platform.python_version(), "numpy": np.__version__},
        "config": config.to_dict(),
        "input": {"file": Path(input_path).name, "sha256": _sha256(input_path),
                  "sample_rate": info.sample_rate, "channels": info.channels, "bits": info.bits,
                  "encoding": info.encoding, "frames": info.frames,
                  "duration_s": info.frames / info.sample_rate, "input_map": input_map or "mono",
                  "peak": in_peak, "clipped_samples": int(np.count_nonzero(np.abs(mapped) > 1.0))},
        "output": {"file": Path(output_path).name, "sample_rate": rate_out, "channels": out_channels,
                   "format": fmt, "frames": len(y), "tail_s": tail_s,
                   "clipped_samples": out_clipped},
        "engine": {"profile": config.profile, "sample_rate": ENGINE_RATE,
                   "latency_samples": latency, "latency_ms": latency / ENGINE_RATE * 1000,
                   "latency_compensated": compensate_latency,
                   "internal_clip_count": status.clip_count,
                   "resampled": bool(steps)},
        "resampling": {"applied": bool(steps), "steps": steps,
                       "summary": rate_summary(info.sample_rate, ENGINE_RATE, rate_out)},
        "standard": f1487_match(config.channel, config.paths, config.profile),
        "snr": {"target_db": config.snr_db, "measured_db": engine.measured_snr_db(),
                "reference": config.snr_reference,
                "reference_bandwidth_hz": REFERENCE_BW_HZ,
                "target_db_3khz": snr_ref_3khz(config.snr_db, config.bandwidth_hz),
                "measured_db_3khz": snr_ref_3khz(engine.measured_snr_db(), config.bandwidth_hz),
                "band": f"LP {config.bandwidth_hz} Hz (simulator filter)",
                "note": ("compatibility: ratio of the signal and noise components at the output mixer; "
                         "depends on the input level like the original"
                         if config.profile == "compatibility" else
                         "scientific: long-term signal power after flat fade over noise power")},
        "runtime_s": time.perf_counter() - t0,
    }
    if config.profile == "scientific":
        report["snr"]["reference_dbfs"] = status.p_ref_dbfs
        report["snr"]["measured_db_rms"] = engine.measured_snr_db("rms")
        report["snr"]["measured_db_peak"] = engine.measured_snr_db("peak")
        report["snr"]["calibrated"] = status.calibrated
        report["software"]["rng"] = status.rng
    else:
        report["software"]["rng"] = "Teensy random() (avr-libc) + Park-Miller NoiseWhite"
    if report_path:
        Path(report_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


# ---------------------------------------------------------------------------- sweep
def parse_range(text: str) -> list:
    """'-10:30:2' -> [-10, -8, ..., 30]; '0,5,10' -> [0, 5, 10]."""
    text = text.strip()
    if ":" in text:
        parts = [float(v) for v in text.split(":")]
        if len(parts) != 3 or parts[2] <= 0:
            raise RenderError("range syntax is start:stop:step with step > 0")
        start, stop, step = parts
        n = int(math.floor((stop - start) / step + 1e-9)) + 1
        vals = [start + i * step for i in range(max(n, 0))]
    else:
        vals = [float(v) for v in text.split(",") if v.strip()]
    return [int(v) if float(v).is_integer() else v for v in vals]


def sweep(base: ChannelConfig, input_path, outdir, *, snrs: Iterable, channels: Iterable[str],
          paths: Iterable[int], bandwidths: Iterable[int], seeds: Iterable[int],
          keep_audio: bool = True, max_runtime_s: Optional[float] = None,
          log: Callable[[str], None] = print, **render_kw) -> list:
    """Runs every combination and writes summary.csv and summary.json into outdir."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    snrs, channels, paths, bandwidths, seeds = map(list, (snrs, channels, paths, bandwidths, seeds))
    combos = []
    for ch, p, bw, snr, seed in itertools.product(channels, paths, bandwidths, snrs, seeds):
        if ch == "WGN" and p != paths[0]:
            continue  # WGN has one path: do not repeat it per path count
        combos.append(replace(base, channel=ch, paths=p, bandwidth_hz=bw, snr_db=snr, seed=seed).validate())
    rows, t_start = [], time.perf_counter()
    for k, cfg in enumerate(combos, 1):
        if max_runtime_s and time.perf_counter() - t_start > max_runtime_s:
            log(f"stopped after {k - 1} of {len(combos)} runs: max runtime reached")
            break
        name = (f"{cfg.channel}_p{cfg.paths}_bw{cfg.bandwidth_hz}_snr{cfg.snr_db:+g}_seed{cfg.seed}"
                .replace("+", "p").replace("-", "m"))
        wav = outdir / f"{name}.wav"
        rep = render(cfg, input_path, wav, report_path=outdir / f"{name}.json", **render_kw)
        if not keep_audio:
            wav.unlink()
        row = {"name": name, "profile": cfg.profile, "channel": cfg.channel, "paths": cfg.paths,
               "bandwidth_hz": cfg.bandwidth_hz, "snr_target_db": cfg.snr_db,
               "snr_reference": cfg.snr_reference, "seed": cfg.seed,
               "snr_measured_db": rep["snr"]["measured_db"],
               "snr_measured_db_3khz": rep["snr"]["measured_db_3khz"],
               "itu_r_f1487": rep["standard"]["itu_r_f1487"] or "",
               "output_clipped": rep["output"]["clipped_samples"],
               "runtime_s": round(rep["runtime_s"], 3)}
        row["resampled"] = rep["resampling"]["applied"]
        rows.append(row)
        if k == 1:
            log(rep["resampling"]["summary"])
        log(f"[{k}/{len(combos)}] {name}: measured SNR "
            f"{'n/a' if row['snr_measured_db'] is None else format(row['snr_measured_db'], '.2f')} dB")
    if rows:
        with open(outdir / "summary.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    (outdir / "summary.json").write_text(json.dumps({"software_version": __version__,
                                                     "base_config": base.to_dict(),
                                                     "runs": rows}, indent=2), encoding="utf-8")
    return rows
