"""Command line interface: `ionos render|sweep|devices|live|version`."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from . import __version__
from .control.models import ChannelConfig, ConfigError
from .offline.runner import INPUT_MAPS, RenderError, parse_range, render, sweep
from .offline.wav import FORMATS, WavError


def _value(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def load_config(args, single: bool = True) -> ChannelConfig:
    data = {}
    if args.config:
        data = json.loads(Path(args.config).read_text(encoding="utf-8"))
    for item in args.set or []:
        if "=" not in item:
            raise ConfigError(f"--set expects key=value, got {item!r}")
        key, val = item.split("=", 1)
        data[key.strip()] = _value(val)
    flags = [("profile", "profile"), ("snr_reference", "snr_reference")]
    if single:
        flags += [("channel", "channel"), ("snr", "snr_db"), ("paths", "paths"),
                  ("bandwidth", "bandwidth_hz"), ("seed", "seed")]
    for flag, key in flags:
        v = getattr(args, flag, None)
        if v is not None:
            data[key] = v
    if isinstance(data.get("custom_paths"), list):
        data["custom_paths"] = tuple(data["custom_paths"])
    if isinstance(data.get("snr_db"), float) and data["snr_db"].is_integer() \
            and data.get("profile", "compatibility") == "compatibility":
        data["snr_db"] = int(data["snr_db"])
    return ChannelConfig.from_dict(data)


def _config_flags(p: argparse.ArgumentParser, single: bool = True):
    p.add_argument("--config", help="JSON file with channel configuration fields")
    p.add_argument("--set", action="append", metavar="KEY=VALUE",
                   help="override one configuration field (repeatable), e.g. --set fade_depth_db=10")
    p.add_argument("--profile", choices=("compatibility", "scientific"))
    if single:
        p.add_argument("--channel", choices=("WGN", "MPG", "MPM", "MPP", "MPD", "CUSTOM"))
        p.add_argument("--snr", type=_value, help="target SNR in dB")
        p.add_argument("--paths", type=int, choices=(2, 4))
        p.add_argument("--bandwidth", type=int, choices=(3000, 6000))
        p.add_argument("--seed", type=int)
    p.add_argument("--snr-reference", choices=("rms", "peak"),
                   help="scientific profile: SNR relative to the average (rms) or to the peak power "
                        "(peak = equal peak power, A_peak^2/2)")


def _common(p: argparse.ArgumentParser, single: bool = True):
    _config_flags(p, single)
    p.add_argument("--input", required=True, help="input WAV file")
    p.add_argument("--input-map", choices=INPUT_MAPS,
                   help="required for multi-channel files: stereo (L->CH1, R->CH2), left or right")
    p.add_argument("--out-channels", type=int, choices=(1, 2), default=1,
                   help="1: CH1 OUT only (default), 2: CH1 and CH2 OUT")
    p.add_argument("--format", choices=FORMATS, default="float32", help="output format (default float32)")
    p.add_argument("--output-rate", type=int, help="output sample rate (default: input rate)")
    p.add_argument("--tail", type=float, default=0.05, help="seconds of silence appended to flush the channel")
    p.add_argument("--compensate-latency", action="store_true",
                   help="remove the simulator latency so input and output line up")
    p.add_argument("--allow-resample", action="store_true",
                   help="allow sample-rate conversion if the input or output rate is not 44100 Hz "
                        "(otherwise such a file is rejected)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ionos", description="IONOS HF channel simulator (software)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render", help="process one WAV file")
    _common(r)
    r.add_argument("--output", required=True, help="output WAV file")
    r.add_argument("--report", help="JSON report (default: output name with .json)")
    s = sub.add_parser("sweep", help="process one WAV file for a grid of parameters")
    _common(s, single=False)
    s.add_argument("--outdir", required=True)
    s.add_argument("--snr", default="-10:30:2", help="list '0,5,10' or range 'start:stop:step'")
    s.add_argument("--channels", default="WGN,MPG,MPM,MPP,MPD")
    s.add_argument("--paths", default="2", help="e.g. 2,4")
    s.add_argument("--bandwidths", default="3000")
    s.add_argument("--seeds", default="1,2,3")
    s.add_argument("--no-audio", action="store_true", help="keep only the reports, delete the WAVs")
    s.add_argument("--max-runtime", type=float, help="stop the sweep after this many seconds")
    d = sub.add_parser("devices", help="list audio devices (needs sounddevice/PortAudio)")
    d.add_argument("--json", action="store_true")
    lv = sub.add_parser("live", help="run the channel on live audio (sound card or virtual cable)")
    _config_flags(lv)
    lv.add_argument("--device", help="input and output device (index or part of the name)")
    lv.add_argument("--input-device", help="input device, if different")
    lv.add_argument("--output-device", help="output device, if different")
    lv.add_argument("--rate", type=int, default=44100,
                    help="device sample rate (default 44100 = engine rate, no resampling)")
    lv.add_argument("--block", type=int, default=256, help="frames per block (default 256)")
    lv.add_argument("--latency", choices=("low", "high"), default="low", help="PortAudio latency hint")
    lv.add_argument("--allow-resample", action="store_true",
                    help="allow a device rate other than 44100 Hz (resampled in and out)")
    lv.add_argument("--route", action="append", metavar="IN:OUT[@cfg.json]",
                    help="L:0 (default), R:1, LR:0,1 (original half-duplex mix); repeat for duplex")
    lv.add_argument("--duplex", action="store_true",
                    help="shorthand for --route L:0 --route R:1 (two engines, independent seeds)")
    lv.add_argument("--unmute", action="store_true", help="start with audio output enabled")
    lv.add_argument("--test-tone", type=float, metavar="HZ", help="replace the input by a test tone")
    lv.add_argument("--duration", type=float, help="stop after this many seconds")
    lv.add_argument("--status-interval", type=float, default=1.0, help="seconds between status lines")
    lv.add_argument("--status-json", help="append status as JSON lines to this file")
    lv.add_argument("--no-commands", action="store_true", help="do not read commands from stdin")
    lv.add_argument("--simulate", action="store_true",
                    help="no audio hardware: drive the pipeline with a simulated device (silence/tone)")
    sv = sub.add_parser("serve", help="start the local web GUI and API (needs the 'gui' extra)")
    sv.add_argument("--host", default="127.0.0.1", help="loopback address to bind (default 127.0.0.1)")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--no-browser", action="store_true", help="do not open the browser")
    sv.add_argument("--lab-dir", help="directory for test lab results (default ~/ionos-lab)")
    mt = sub.add_parser("modemtest", help="run a modem comparison test plan (ARDOP over its TCP host interface)")
    mt.add_argument("plan", nargs="?", help="test plan (JSON); see docs/modem-test.md")
    mt.add_argument("--out", default="modemtest-results", help="output directory (results.jsonl; resumes)")
    mt.add_argument("--init", metavar="FILE", help="write an example plan to FILE and exit")
    mt.add_argument("--dry-run", action="store_true", help="list the runs and the estimated duration, run nothing")
    mt.add_argument("--limit", type=int, help="stop after N runs (the next start resumes)")
    rp = sub.add_parser("report", help="modem comparison report (PDF, PNG, CSV) from modemtest results")
    rp.add_argument("results", nargs="+", help="result directories of ionos modemtest (or results.jsonl files)")
    rp.add_argument("--out", default="modemtest-report", help="output directory")
    rp.add_argument("--title", default="", help="subtitle on every page")
    rp.add_argument("--note", default="", help="text added to the footnote (e.g. modem settings)")
    rp.add_argument("--label", action="append", default=[], metavar="NAME=TEXT",
                    help="display name for a modem, e.g. ARDOP='ARDOP Burst 2400' (repeatable)")
    sub.add_parser("version", help="print the software version")
    return ap


def _report(args) -> int:
    from .lab.report import render_report
    labels = {}
    for item in args.label:
        if "=" not in item:
            raise ConfigError(f"--label {item!r}: use NAME=TEXT")
        k, v = item.split("=", 1)
        labels[k] = v
    files = render_report(args.results, args.out, title=args.title, notes=args.note, labels=labels)
    print(f"report: {files['pdf']}, summary: {files['csv']}, {len(files['png'])} PNG")
    return 0


def _modemtest(args) -> int:
    from .lab.plan import TestPlan
    if args.init:
        out = Path(args.init)
        if out.exists():
            raise ConfigError(f"{out} exists; not overwriting")
        out.write_text(json.dumps(TestPlan().validate().to_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"example plan written to {out}")
        return 0
    if not args.plan:
        raise ConfigError("give a plan file (or --init FILE to write an example)")
    plan = TestPlan.load(args.plan)
    runs = plan.runs()
    if args.dry_run:
        for r in runs:
            print(f"{r['modem']:>8} {r['channel']} {r['paths']}p {r['snr_db']:+g} dB seed {r['seed']} "
                  f"{r['payload_bytes']} B (limit {plan.run_timeout(r['payload_bytes']):.0f} s)")
        print(f"{len(runs)} runs, roughly {plan.estimated_duration_s() / 3600:.1f} h in real time")
        return 0
    from .lab.runner import Runner
    n = Runner(plan, args.out, live=_live_writer()).run(limit=args.limit)
    print(f"{n} runs done; results in {Path(args.out) / 'results.jsonl'}")
    return 0


def _live_writer(every_s: float = 15.0):
    """Status line for `ionos modemtest`: redrawn in place on a terminal, else one line every `every_s`."""
    import shutil
    import sys
    import time as _time
    tty = sys.stdout.isatty()
    state = {"last": 0.0, "shown": False}

    def write(text):
        if text is None:                       # transfer finished: end the status line
            if tty and state["shown"]:
                sys.stdout.write("\r\033[K")
                sys.stdout.flush()
            state["shown"] = False
            return
        if tty:
            cols = shutil.get_terminal_size((120, 20)).columns
            sys.stdout.write("\r\033[K" + text[:max(20, cols - 1)])
            sys.stdout.flush()
            state["shown"] = True
        elif _time.monotonic() - state["last"] >= every_s:
            state["last"] = _time.monotonic()
            print(text, flush=True)
    return write


def _serve(args) -> int:
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("the GUI/API listens on the loopback interface only (127.0.0.1, localhost, ::1); "
                          "LAN access needs authentication and TLS, which are not implemented")
    try:
        import uvicorn
        from .api.app import create_app
    except ImportError as e:
        raise ConfigError(f"the GUI needs FastAPI and Uvicorn: pip install \"ionos-sim[gui]\" ({e})") from e
    url = f"http://{'[::1]' if args.host == '::1' else args.host}:{args.port}/"
    print(f"IONOS-Sim GUI on {url} (Ctrl-C to stop)")
    if not args.no_browser:
        import threading
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    from .api.lab import LabManager
    lab = LabManager(Path(args.lab_dir).expanduser() if args.lab_dir else None)
    print(f"test lab results under {lab.root} (page {url}lab)")
    uvicorn.run(create_app(lab=lab), host=args.host, port=args.port, log_level="warning")
    return 0


def _devices(args) -> int:
    from .audio.backend import list_devices
    devs = list_devices()
    if args.json:
        from dataclasses import asdict
        print(json.dumps([asdict(d) for d in devs], indent=2))
        return 0
    for d in devs:
        mark = ("<" if d.default_input else " ") + (">" if d.default_output else " ")
        print(f"{mark}{d.index:3d}  {d.name}  [{d.hostapi}]  in {d.max_input_channels} / "
              f"out {d.max_output_channels}  {d.default_samplerate:.0f} Hz")
    print("(< default input, > default output)")
    return 0


def _live(args) -> int:
    from .audio.backend import FakeBackend, SoundDeviceBackend, resolve_device
    from .audio.live import HELP, needed_channels, parse_route, run_session
    from .audio.pipeline import LivePipeline
    from .dsp.resample import rate_summary
    base = load_config(args)
    specs = args.route or (["L:0", "R:1"] if args.duplex else ["L:0"])
    routes = [parse_route(sp, base, i) for i, sp in enumerate(specs)]
    cin, cout = needed_channels(routes)
    pipe = LivePipeline(routes, args.rate, cin, cout, block_size=args.block,
                        allow_resample=args.allow_resample)
    pipe.muted = not args.unmute
    pipe.test_tone_hz = args.test_tone
    if args.simulate:
        backend = FakeBackend(args.rate, cin, cout, args.block)
        start = backend.start
        backend.start = lambda cb: start(cb, realtime=True)
    else:
        dev_in = resolve_device(args.input_device or args.device, "input")
        dev_out = resolve_device(args.output_device or args.device, "output")
        backend = SoundDeviceBackend(dev_in, dev_out, args.rate, cin, cout, args.block, args.latency)
    for i, r in enumerate(routes):
        print(f"route {i}: in {r.inputs} -> out {','.join(map(str, r.outputs))}: {r.config.profile} "
              f"{r.config.channel}, SNR {r.config.snr_db} dB, seed {r.config.seed}")
    print(rate_summary(args.rate, 44100, args.rate))
    print(("output MUTED, type 'unmute' to enable. " if pipe.muted else "") + HELP)
    commands = None if args.no_commands or not sys.stdin or sys.stdin.closed else sys.stdin
    tel = run_session(pipe, backend, duration_s=args.duration, status_interval_s=args.status_interval,
                      status_json=args.status_json, commands=commands)
    print(f"stopped after {tel.blocks_processed} blocks; overflow {tel.input_overflow_frames}, "
          f"underflow {tel.output_underflow_frames}, drift -{tel.drift_dropped_frames}/"
          f"+{tel.drift_inserted_frames}, xruns {tel.callback_xruns}, clipped {tel.clipped_samples}")
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "version":
        print(f"ionos-sim {__version__}")
        return 0
    if args.cmd == "serve":
        try:
            return _serve(args)
        except ConfigError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    if args.cmd == "report":
        from .lab.report import ReportError
        try:
            return _report(args)
        except (ConfigError, ReportError, json.JSONDecodeError, KeyError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    if args.cmd == "modemtest":
        from .lab.ardop import ModemError
        from .lab.control import ControlError
        try:
            return _modemtest(args)
        except (ConfigError, ModemError, ControlError, FileNotFoundError, json.JSONDecodeError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print("stopped; start again with the same --out to resume", file=sys.stderr)
            return 130
    if args.cmd in ("devices", "live"):
        from .audio.backend import AudioBackendError
        try:
            return _devices(args) if args.cmd == "devices" else _live(args)
        except (AudioBackendError, ConfigError, ValueError, FileNotFoundError, json.JSONDecodeError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    try:
        kw = dict(input_map=args.input_map, out_channels=args.out_channels, fmt=args.format,
                  tail_s=args.tail, compensate_latency=args.compensate_latency,
                  output_rate=args.output_rate, allow_resample=args.allow_resample)
        if args.cmd == "render":
            cfg = load_config(args)
            report = args.report or str(Path(args.output).with_suffix(".json"))
            rep = render(cfg, args.input, args.output, report_path=report, **kw)
            print(rep["resampling"]["summary"])
            snr = rep["snr"]["measured_db"]
            print(f"{args.output}: {cfg.profile} {cfg.channel}, target SNR {cfg.snr_db} dB, measured "
                  f"{'n/a' if snr is None else format(snr, '.2f')} dB, latency "
                  f"{rep['engine']['latency_ms']:.1f} ms, clipped {rep['output']['clipped_samples']}, "
                  f"report {report}")
            return 0
        base = load_config(args, single=False)
        rows = sweep(base, args.input, args.outdir,
                     snrs=parse_range(args.snr),
                     channels=[c.strip() for c in args.channels.split(",")],
                     paths=[int(v) for v in args.paths.split(",")],
                     bandwidths=[int(v) for v in args.bandwidths.split(",")],
                     seeds=[int(v) for v in args.seeds.split(",")],
                     keep_audio=not args.no_audio, max_runtime_s=args.max_runtime, **kw)
        print(f"{len(rows)} runs, summary in {Path(args.outdir) / 'summary.csv'}")
        return 0
    except (ConfigError, RenderError, WavError, FileNotFoundError, json.JSONDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
