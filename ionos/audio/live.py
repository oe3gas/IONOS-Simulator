"""Running a live session: route parsing, the control loop and status output.

Kept apart from the CLI so that it can be tested with the fake backend.
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from pathlib import Path
from typing import IO, Callable, List, Optional, Sequence

from ..control.models import ChannelConfig, ConfigError
from .pipeline import LivePipeline, Route, Telemetry


def parse_route(spec: str, base: ChannelConfig, index: int) -> Route:
    """'L:0', 'R:1', 'LR:0,1', optionally '@config.json' at the end.

    Routes without their own configuration use the base configuration with
    seed + index, so two duplex directions never share the same fading."""
    cfg_path = None
    if "@" in spec:
        spec, cfg_path = spec.split("@", 1)
    if ":" not in spec:
        raise ConfigError(f"route {spec!r}: expected INPUTS:OUTPUTS, e.g. L:0 or LR:0,1")
    ins, outs = spec.split(":", 1)
    try:
        outputs = tuple(int(o) for o in outs.split(",") if o.strip() != "")
    except ValueError:
        raise ConfigError(f"route {spec!r}: outputs must be channel numbers") from None
    if not outputs or min(outputs) < 0:
        raise ConfigError(f"route {spec!r}: give at least one output channel (0, 1, ...)")
    if cfg_path:
        data = {**base.to_dict(), **json.loads(Path(cfg_path).read_text(encoding="utf-8"))}
        if isinstance(data.get("custom_paths"), list):
            data["custom_paths"] = tuple(data["custom_paths"])
        cfg = ChannelConfig.from_dict(data)
    else:
        cfg = base.with_changes(seed=base.seed + index) if base.seed is not None else base
    return Route(inputs=ins.strip().upper(), outputs=outputs, config=cfg)


def format_status(t: Telemetry) -> str:
    def db(v):
        return "  -inf" if v is None else f"{v:6.1f}"
    parts = [f"{'MUTED' if t.muted else 'LIVE '}",
             "in " + "/".join(db(v) for v in t.input_rms_dbfs) + " dBFS",
             "out " + "/".join(db(v) for v in t.output_rms_dbfs) + " dBFS",
             (f"{t.device_rate}<->{t.engine_rate} Hz RESAMPLED" if t.resampling
              else f"{t.device_rate} Hz native"),
             f"lat {t.latency_ms:5.1f} ms", f"load {100 * t.dsp_load:3.0f}%"]
    for i, r in enumerate(t.routes):
        snr = r["snr_measured_db"]
        parts.append(f"R{i} {r['channel']} SNR {r['snr_target_db']}/"
                     f"{'n/a' if snr is None else format(snr, '.1f')} dB")
    problems = []
    if t.clipped_samples:
        problems.append(f"clip {t.clipped_samples}")
    if t.input_overflow_frames or t.output_underflow_frames:
        problems.append(f"ovr {t.input_overflow_frames} und {t.output_underflow_frames}")
    if t.drift_dropped_frames or t.drift_inserted_frames:
        problems.append(f"drift -{t.drift_dropped_frames}/+{t.drift_inserted_frames}")
    if t.callback_xruns:
        problems.append(f"xrun {t.callback_xruns}")
    return " | ".join(parts + problems)


HELP = ("commands: mute | unmute | tone <Hz> | tone off | set KEY=VALUE [route N] | "
        "status | help | quit")


def handle_command(line: str, pipe: LivePipeline, out: IO[str]) -> bool:
    """Executes one control command. Returns False on 'quit'."""
    words = line.strip().split()
    if not words:
        return True
    cmd = words[0].lower()
    try:
        if cmd in ("quit", "exit", "q"):
            return False
        if cmd == "mute":
            pipe.muted = True
        elif cmd == "unmute":
            pipe.muted = False
        elif cmd == "tone":
            pipe.test_tone_hz = None if len(words) < 2 or words[1] == "off" else float(words[1])
        elif cmd == "set" and len(words) >= 2 and "=" in words[1]:
            key, val = words[1].split("=", 1)
            route = int(words[3]) if len(words) >= 4 and words[2] == "route" else None
            try:
                val = json.loads(val)
            except json.JSONDecodeError:
                pass
            targets = range(len(pipe.routes)) if route is None else [route]
            for i in targets:
                cfg = pipe.routes[i].config.with_changes(**{key.strip(): val})
                gen = pipe.apply_config(i, cfg)
                print(f"route {i}: {key}={val} (generation {gen})", file=out)
        elif cmd == "status":
            print(format_status(pipe.telemetry()), file=out)
        else:
            print(HELP, file=out)
    except (ConfigError, ValueError, TypeError, IndexError) as e:
        print(f"error: {e}", file=out)
    return True


def run_session(pipe: LivePipeline, backend, duration_s: Optional[float] = None,
                status_interval_s: float = 1.0, status_json: Optional[str] = None,
                commands: Optional[IO[str]] = None, out: IO[str] = sys.stdout,
                should_stop: Callable[[], bool] = lambda: False) -> Telemetry:
    """Starts the worker and the backend, prints status, reads commands, stops cleanly."""
    lines: "queue.Queue[str]" = queue.Queue()
    if commands is not None:
        def reader():
            for line in commands:
                lines.put(line)
            if duration_s is None:   # end of input (Ctrl-D) ends an open-ended session
                lines.put("quit")
        threading.Thread(target=reader, daemon=True).start()
    jf = open(status_json, "a", encoding="utf-8") if status_json else None
    pipe.start()
    backend.start(pipe.callback)
    t0 = time.monotonic()
    t_status = t0 + status_interval_s
    try:
        while not should_stop():
            now = time.monotonic()
            if duration_s is not None and now - t0 >= duration_s:
                break
            try:
                if not handle_command(lines.get(timeout=0.05), pipe, out):
                    break
            except queue.Empty:
                pass
            if status_interval_s > 0 and now >= t_status:
                t_status += status_interval_s
                tel = pipe.telemetry()
                print(format_status(tel), file=out, flush=True)
                if jf:
                    jf.write(json.dumps({"t": round(now - t0, 3), **tel.to_dict()}) + "\n")
                    jf.flush()
    except KeyboardInterrupt:
        pass
    finally:
        backend.stop()
        pipe.stop()
        if jf:
            jf.close()
    return pipe.telemetry()


def needed_channels(routes: Sequence[Route]) -> tuple:
    cin = 2 if any(r.inputs in ("R", "LR") for r in routes) else 1
    cout = max(max(r.outputs) for r in routes) + 1
    return cin, cout
