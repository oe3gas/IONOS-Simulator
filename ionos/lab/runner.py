"""Runs a modem test plan: per run set both channels, transfer a payload in ARQ mode, record the result.

Each run: both channels get the run's channel, SNR and seed (B->A with seed +
reverse_seed_offset) and restart from the seed; both TNCs are reset; station A
calls B (ARQCALL); after CONNECTED, A sends the payload; the run ends when B
has received all of it or the run time limit is reached; then A disconnects.
The session time runs from ARQCALL to DISCONNECTED. Runs that fail to connect,
lose the link or time out are recorded with their time, so they count against
the modem in the report. Results go to results.jsonl, one line per run; a
second start with the same output directory skips runs already recorded.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..control.standards import snr_ref_3khz
from .ardop import ArdopClient, ModemError
from .vara import VaraClient
from .control import DIRECTIONS, GLITCH_COUNTERS, ChannelControl, FakeControl, make_control
from .plan import ModemSpec, TestPlan

COUNTERS = ("clipped",) + GLITCH_COUNTERS

RESULTS = "results.jsonl"
CALIBRATION = "calibration.json"
HOT_PEAK_DBFS = -6.0          # calibration warns above this modem peak level (no headroom for noise)
PEAK_FROM_PREF_DB = 3.0103   # signal_peak_dbfs = p_ref_dbfs + 3.01 (p_ref = A_peak^2 / 2)


def payload(n: int, seed: int) -> bytes:
    """Deterministic, incompressible test data."""
    out, block, i = bytearray(), hashlib.sha256(f"ionos-{seed}".encode()).digest(), 0
    while len(out) < n:
        out += hashlib.sha256(block + i.to_bytes(4, "big")).digest()
        i += 1
    return bytes(out[:n])


def _db(v) -> str:
    return "  --- " if v is None else f"{v:6.1f}"


def status_text(info: dict, levels: Dict[str, dict], width: int = 20) -> str:
    """One status line for a running transfer: phase, progress bar, transmissions, levels."""
    if info["phase"] == "transfer" and info["bytes_total"]:
        frac = min(1.0, info["bytes_rx"] / info["bytes_total"])
        what = f"{info['bytes_rx']}/{info['bytes_total']} B {100 * frac:3.0f}%"
    else:
        frac = min(1.0, info["elapsed_s"] / info["limit_s"]) if info["limit_s"] else 0.0
        what = f"{info['elapsed_s']:.0f}/{info['limit_s']:.0f} s"
    n = int(round(frac * width))
    bar = "[" + "#" * n + "-" * (width - n) + "]"
    ptt = info.get("ptt") or {}
    def one(d, label):
        lv_d = levels.get(d) or {}
        clip = (info.get("clipped") or {}).get(d)
        drop = (info.get("glitches") or {}).get(d)
        return (f"{label} in {_db(lv_d.get('in_dbfs'))} out {_db(lv_d.get('out_dbfs'))} dBFS"
                + (f" CLIP {clip}" if clip else "") + (f" DROP {drop}" if drop else ""))
    lv = " | ".join(one(d, label) for d, label in (("a_to_b", "A->B"), ("b_to_a", "B->A")))
    return (f"{info['phase']:<10} {bar} {what} {info['elapsed_s']:.0f} s | "
            f"tx A {ptt.get('a', 0)}x B {ptt.get('b', 0)}x | {lv}")


def run_key(r: dict) -> tuple:
    return (r["modem"], r["channel"], int(r["paths"]), float(r["snr_db"]), int(r["seed"]))


class ModemPair:
    """Two modems (ARDOP or VARA host interface), A calls and sends, B listens and receives."""

    def __init__(self, spec: ModemSpec, a: Optional[ArdopClient] = None, b: Optional[ArdopClient] = None):
        self.spec = spec
        vara = spec.type == "vara" or (spec.type == "fake" and spec.fake_protocol == "vara")
        cls = VaraClient if vara else ArdopClient
        self.a = a or cls(spec.a.host, spec.a.port, spec.a.data_port, name=f"{spec.name} A")
        self.b = b or cls(spec.b.host, spec.b.port, spec.b.data_port, name=f"{spec.name} B")
        self.bandwidth = spec.vara_bw if vara else spec.arqbw
        self.version: Optional[str] = None
        self.scale = spec.time_scale

    def open(self) -> "ArdopPair":
        self.a.open()
        self.b.open()
        s = self.spec
        self.version = self.a.setup(s.call_a, self.bandwidth, s.arq_timeout_s, listen=False)
        self.b.setup(s.call_b, self.bandwidth, s.arq_timeout_s, listen=True)
        return self

    def close(self) -> None:
        for c in (self.a, self.b):
            try:
                c.send("ABORT")
            except ModemError:
                pass
            c.close()

    @property
    def registration(self) -> Optional[str]:
        return getattr(self.a, "registration", None)

    def transmissions(self, since: float) -> Dict[str, int]:
        """How often each TNC keyed its transmitter (PTT on) since `since` (time.monotonic())."""
        def count(c) -> int:
            n = 0
            for t, line in list(c.events.log):
                u = line.upper()
                if t >= since and u.startswith("PTT") and ("TRUE" in u or u.endswith(" ON")):
                    n += 1
            return n
        return {"a": count(self.a), "b": count(self.b)}

    def run_transfer(self, data: bytes, connect_timeout_s: float, run_timeout_s: float,
                     progress: Optional[Callable[[dict], None]] = None, interval_s: float = 1.0) -> dict:
        """One ARQ transfer A -> B. Times in the result are modem (real-time) seconds.

        `progress` (optional) is called about every `interval_s` with the phase
        (connecting / transfer), the elapsed time and limit, the bytes received
        by B, the TNC states and how often each TNC has transmitted so far.
        """
        a, b, sc = self.a, self.b, self.scale
        a.reset_link()
        b.reset_link()
        b.listen(True)
        t0 = time.monotonic()
        res = {"outcome": "ok", "connect_s": None, "transfer_s": None, "bytes_sent": len(data),
               "bytes_delivered": 0, "complete": False, "bandwidth_hz": None, "message": ""}
        last = [0.0]

        def report(phase: str, limit_s: float, force: bool = False) -> None:
            now = time.monotonic()
            if progress is None or (not force and now - last[0] < interval_s / sc):
                return
            last[0] = now
            progress({"phase": phase, "elapsed_s": (now - t0) * sc, "limit_s": limit_s,
                      "bytes_rx": b.rx_len(), "bytes_total": len(data),
                      "state_a": getattr(a, "state", "?"), "state_b": getattr(b, "state", "?"),
                      "ptt": self.transmissions(t0)})

        a.call(self.spec.call_a, self.spec.call_b, self.spec.call_repeats)
        keys = ("CONNECTED", "DISCONNECTED", "REJECTED", "STATUS CONNECT TO")
        connect_end = t0 + connect_timeout_s / sc
        line = None
        report("connecting", connect_timeout_s, force=True)
        while line is None and time.monotonic() < connect_end:
            line = a.wait_for(keys, min(interval_s / sc, max(0.0, connect_end - time.monotonic())))
            report("connecting", connect_timeout_s)
        res["ptt"] = self.transmissions(t0)
        if not line or not line.upper().startswith("CONNECTED"):
            a.send("ABORT")
            ptt = res["ptt"]
            hint = (f"A transmitted {ptt['a']}x, B transmitted {ptt['b']}x"
                    + ("; B never answered, so B probably does not hear A (check A->B audio and levels)"
                       if ptt["a"] and not ptt["b"] else "")
                    + ("; A never transmitted (check the TNC A set-up)" if not ptt["a"] else ""))
            res.update(outcome="connect_failed",
                       message=(line or "no answer within the connect time limit") + f" ({hint})",
                       session_s=(time.monotonic() - t0) * sc)
            return res
        t_conn = time.monotonic()
        res["connect_s"] = (t_conn - t0) * sc
        res["bandwidth_hz"] = a.bandwidth
        a.send_data(data)
        deadline = t0 + run_timeout_s / sc
        while True:
            report("transfer", run_timeout_s)
            if b.rx_len() >= len(data):
                break
            if a.connected_to is None:
                res["outcome"], res["message"] = "link_lost", "disconnected during the transfer"
                break
            if time.monotonic() >= deadline:
                res["outcome"], res["message"] = "timeout", "run time limit reached"
                break
            time.sleep(0.02)
        t_data = time.monotonic()
        res["transfer_s"] = (t_data - t_conn) * sc
        if res["outcome"] == "ok":
            a.send("DISCONNECT")
            if not (a.connected_to is None or a.wait_for("DISCONNECTED", 30.0 / sc)):
                a.send("ABORT")
        else:
            a.send("ABORT")
        res["session_s"] = (time.monotonic() - t0) * sc
        res["ptt"] = self.transmissions(t0)
        rx = b.take_rx()
        good = 0
        for x, y in zip(rx, data):
            if x != y:
                break
            good += 1
        res["bytes_delivered"] = good
        res["complete"] = good == len(data) and res["outcome"] == "ok"
        if res["outcome"] == "ok" and not res["complete"]:
            res["outcome"], res["message"] = "corrupted", f"received data differs after {good} bytes"
        return res


ArdopPair = ModemPair   # name of the first version


class Runner:
    def __init__(self, plan: TestPlan, outdir, control: Optional[ChannelControl] = None,
                 log: Callable[[str], None] = print, pair_factory=None,
                 live: Optional[Callable[[str], None]] = None):
        self.plan = plan
        self.out = Path(outdir)
        self.control = control
        self.log = log
        self.pair_factory = pair_factory
        self.peak: Optional[Dict[str, float]] = dict(plan.signal_peak_dbfs) if plan.signal_peak_dbfs else None
        self._fakes: List[object] = []
        self.stop_requested = False     # set from another thread; checked between runs
        self.live = live                # status line writer (CLI); the GUI reads progress["status"]
        self._clip_start: Optional[Dict[str, Optional[int]]] = None
        self.progress = {"done": 0, "total": 0, "recorded": 0, "current": None, "status": None}

    # ------------------------------------------------------------ results
    def done_keys(self) -> set:
        f = self.out / RESULTS
        if not f.exists():
            return set()
        keys = set()
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    keys.add(run_key(json.loads(line)))
                except (ValueError, KeyError):
                    pass
        return keys

    def check_existing(self) -> None:
        """Refuses to continue in a directory whose results come from another modem type or bandwidth.

        Resuming skips runs already in results.jsonl; results of, say, the fake
        TNC must not count as ARDOP runs just because the run keys match.
        """
        f = self.out / RESULTS
        if not f.exists():
            return
        want = {s.name: (s.type, str(s.vara_bw if s.type == "vara" else s.arqbw)) for s in self.plan.modems}
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("modem") not in want:
                continue
            typ, bw = want[r["modem"]]
            if r.get("modem_type") not in (None, typ) or r.get("modem_bandwidth") not in (None, bw):
                raise ModemError(
                    f"{f} line {n}: results of modem {r['modem']!r} with type {r.get('modem_type')!r}, "
                    f"bandwidth {r.get('modem_bandwidth')!r}, but the plan has type {typ!r}, bandwidth {bw!r}. "
                    "Use a new output directory (or delete the old results).")

    def _counters(self) -> Dict[str, Dict[str, Optional[int]]]:
        """Clipped samples and dropout counters per direction (None = not known)."""
        try:
            lv = {d: self.control.levels(d) for d in DIRECTIONS}
        except Exception:   # a status read must never stop a run
            lv = {}
        return {d: {k: (lv.get(d) or {}).get(k) for k in COUNTERS} for d in DIRECTIONS}

    @staticmethod
    def _delta(start: Optional[dict], now: dict) -> Dict[str, Dict[str, Optional[int]]]:
        out = {}
        for d in DIRECTIONS:
            s0 = (start or {}).get(d) or {}
            out[d] = {k: (now[d][k] - s0[k]) if now[d].get(k) is not None and s0.get(k) is not None else None
                      for k in COUNTERS}
        return out

    def _since(self, start) -> Dict[str, Dict[str, Optional[int]]]:
        return self._delta(start, self._counters())

    def _status(self, info: dict) -> None:
        try:
            levels = {d: self.control.levels(d) for d in DIRECTIONS}
        except Exception:   # a status read must never stop a run
            levels = {}
        if self._clip_start is not None:
            now = {d: {k: (levels.get(d) or {}).get(k) for k in COUNTERS} for d in DIRECTIONS}
            delta = self._delta(self._clip_start, now)
            info = {**info, "clipped": {d: delta[d]["clipped"] for d in DIRECTIONS},
                    "glitches": {d: _glitch_sum(delta[d]) for d in DIRECTIONS}}
        text = status_text(info, levels)
        self.progress["status"] = {**info, "levels": levels, "text": text}
        if self.live:
            self.live(text)

    def _end_status(self) -> None:
        self.progress["status"] = None
        if self.live:
            self.live(None)

    def _append(self, row: dict) -> None:
        with open(self.out / RESULTS, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")

    # ------------------------------------------------------------ setup
    def _make_pair(self, spec: ModemSpec) -> ModemPair:
        if self.pair_factory:
            return self.pair_factory(spec, self.control)
        if spec.type == "fake":
            from .fake import FakeArdopPair
            ctl = self.control

            def quality(direction):
                cfg = ctl.configs.get(direction) if isinstance(ctl, FakeControl) else None
                return (cfg.channel, snr_ref_3khz(cfg.snr_db, cfg.bandwidth_hz)) if cfg else None
            fake = FakeArdopPair(quality, time_scale=spec.time_scale, protocol=spec.fake_protocol)
            self._fakes.append(fake)
            spec = ModemSpec(**{**vars(spec), "a": fake.a.endpoint, "b": fake.b.endpoint})
        return ModemPair(spec)

    def _configure(self, channel: str, snr: float, seed: int) -> None:
        p = self.plan
        for d in DIRECTIONS:
            s = seed if d == "a_to_b" else seed + p.reverse_seed_offset
            self.control.configure(d, p.channel_config(channel, snr, s, (self.peak or {}).get(d)))

    def _calibrate(self, pair: ModemPair) -> None:
        """Measures the modems' peak level once (auto calibration on a short transfer at high SNR)."""
        f = self.out / CALIBRATION
        if f.exists():
            self.peak = json.loads(f.read_text(encoding="utf-8"))["signal_peak_dbfs"]
            self.log(f"peak levels from {CALIBRATION}: {self.peak}")
            return
        p = self.plan
        self.log("calibrating the peak level of both modems (short transfer at the highest SNR) ...")
        self._configure(p.channels[0], max(p.snr_db), p.seeds[0])
        self._clip_start = self._counters()
        res = pair.run_transfer(payload(1024, 0), p.connect_timeout_s, p.run_timeout(1024), progress=self._status)
        delta = self._since(self._clip_start)
        clipped = {d: delta[d]["clipped"] for d in DIRECTIONS}
        glitches = {d: _glitch_sum(delta[d]) for d in DIRECTIONS}
        self._end_status()
        peak = {}
        for d in DIRECTIONS:
            st = self.control.status(d)
            if not st.get("calibrated") or st.get("p_ref_dbfs") is None:
                raise ModemError(f"calibration failed: no signal seen on {d} ({res['outcome']}: {res['message']}). "
                                 "Check the audio routing between modems and simulator.")
            peak[d] = round(st["p_ref_dbfs"] + PEAK_FROM_PREF_DB, 2)
        if res["outcome"] != "ok" or not res.get("complete"):
            # The peak levels may be fine, but a failed transfer at the best SNR means the setup is broken
            # (dropouts, routing, TNC). Every run after it would fail too, so stop here.
            raise ModemError(f"calibration failed: the transfer at {max(p.snr_db):+g} dB did not complete "
                             f"({res['outcome']}: {res.get('message')}; measured peaks {peak} dBFS"
                             + (f"; audio dropouts {glitches}" if any(glitches.values()) else "")
                             + "). Nothing was saved; fix the setup and start again.")
        if any(glitches.values()):
            self.log(f"WARNING: audio dropouts during calibration {glitches} (xruns, overflow, underflow, "
                     "drift corrections). Use a larger block size / latency 'high', or fewer processes.")
        hot = {d: v for d, v in peak.items() if v > HOT_PEAK_DBFS}
        if hot or any(clipped.values()):
            # Not fatal: the levels are what the modems send. But the simulator adds noise and fading on
            # top, so a modem near full scale clips at the simulator output and the far modem fails.
            self.log(f"WARNING: modem drive level too high (peak {hot or peak} dBFS"
                     + (f", clipped samples {clipped}" if any(clipped.values()) else "")
                     + f"). Lower the modem TX level to a peak of about -12 dBFS (at most {HOT_PEAK_DBFS:g} dBFS), "
                     "then start again with a new output directory.")
        self.peak = peak
        f.write_text(json.dumps({"signal_peak_dbfs": peak, "measured_at": _now(), "transfer": res,
                                 "clipped_samples": clipped, "audio_glitches": delta}, indent=2), encoding="utf-8")
        self.log(f"peak levels: {peak} (saved to {CALIBRATION})")

    # ------------------------------------------------------------ main loop
    def run(self, limit: Optional[int] = None) -> int:
        p = self.plan
        self.out.mkdir(parents=True, exist_ok=True)
        self.check_existing()
        (self.out / "plan.json").write_text(json.dumps(p.to_dict(), indent=2), encoding="utf-8")
        if self.control is None:
            self.control = make_control(p.control)
        self.control.open()
        done = self.done_keys()
        todo = [r for r in p.runs() if run_key(r) not in done]
        self.log(f"{len(done)} runs already recorded, {len(todo)} to go")
        self.progress.update(done=0, total=len(todo), recorded=len(done), current=None)
        count = 0
        try:
            for spec in p.modems:
                runs = [r for r in todo if r["modem"] == spec.name]
                if not runs or self.stop_requested:
                    continue
                pair = self._make_pair(spec).open()
                self.log(f"{spec.name}: TNC version {pair.version or 'unknown'}")
                try:
                    if p.snr_reference == "peak" and p.profile == "scientific" and self.peak is None:
                        self._calibrate(pair)
                    for r in runs:
                        if (limit is not None and count >= limit) or self.stop_requested:
                            return count
                        self.progress["current"] = r
                        self._one(pair, spec, r, count, len(todo))
                        count += 1
                        self.progress.update(done=count, current=None)
                        time.sleep(p.settle_s / spec.time_scale)
                finally:
                    pair.close()
        finally:
            self.control.close()
            for f in self._fakes:
                f.close()
        return count

    def _one(self, pair: ModemPair, spec: ModemSpec, r: dict, i: int, total: int) -> None:
        p = self.plan
        self._configure(r["channel"], r["snr_db"], r["seed"])
        started = _now()
        self._clip_start = self._counters()
        res = pair.run_transfer(payload(r["payload_bytes"], r["seed"]), p.connect_timeout_s,
                                p.run_timeout(r["payload_bytes"]), progress=self._status)
        delta = self._since(self._clip_start)
        clipped = {d: delta[d]["clipped"] for d in DIRECTIONS}
        glitches = {d: _glitch_sum(delta[d]) for d in DIRECTIONS}
        self._end_status()
        st = {d: self.control.status(d) for d in DIRECTIONS}
        row = {**r, **res, "started_at": started, "modem_type": spec.type, "modem_version": pair.version,
               "modem_bandwidth": str(pair.bandwidth), "modem_registration": pair.registration,
               "snr_reference": p.snr_reference, "bandwidth_hz_sim": p.bandwidth_hz, "profile": p.profile,
               "snr_db_3k": snr_ref_3khz(r["snr_db"], p.bandwidth_hz),
               "seed_b_to_a": r["seed"] + p.reverse_seed_offset,
               "signal_peak_dbfs": self.peak,
               "snr_measured_db": {d: st[d].get("snr_measured_db") for d in DIRECTIONS},
               "clipped_samples": clipped,
               "audio_glitches": {d: {k: delta[d][k] for k in GLITCH_COUNTERS} for d in DIRECTIONS},
               "bytes_per_min": round(res["bytes_delivered"] * 60 / res["session_s"], 1)
               if res["complete"] and res["session_s"] else 0.0}
        self._append(row)
        self.log(f"[{i + 1:>4}/{total}] {r['modem']} {r['channel']} {r['snr_db']:+g} dB seed {r['seed']}: "
                 f"{res['outcome']}, {res['bytes_delivered']}/{r['payload_bytes']} B in {res['session_s']:.1f} s"
                 + (f" = {row['bytes_per_min']:.0f} B/min" if res["complete"] else "")
                 + (f" (simulator output clipped: {clipped})" if any(clipped.values()) else "")
                 + (f" WARNING: audio dropouts {glitches}, run is suspect" if any(glitches.values()) else ""))


def _glitch_sum(d: dict) -> Optional[int]:
    vals = [d.get(k) for k in GLITCH_COUNTERS if d.get(k) is not None]
    return sum(vals) if vals else None


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
