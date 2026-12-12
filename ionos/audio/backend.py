"""Audio device access through PortAudio (python-sounddevice), plus a fake backend.

`sounddevice` is imported only when a real device is used, so the rest of the
package (offline tool, tests) works without PortAudio. Install it with
`pip install "ionos-sim[audio]"` (or `pip install sounddevice`); on Linux the
PortAudio library comes from the distribution (e.g. `apt install libportaudio2`).

Two stream layouts:

* one device for input and output -> one duplex stream (common clock, no drift)
* different input and output devices -> separate input and output streams; the
  pipeline's buffer-level control absorbs the clock drift between them.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Union

import numpy as np


class AudioBackendError(RuntimeError):
    pass


def _sd():
    try:
        import sounddevice as sd  # noqa: WPS433 (lazy import on purpose)
    except ImportError as e:
        raise AudioBackendError(
            "live audio needs the 'sounddevice' package: pip install sounddevice") from e
    except OSError as e:  # sounddevice is installed but PortAudio is missing
        raise AudioBackendError(
            f"PortAudio library not found ({e}). Linux: install libportaudio2; "
            "Windows/macOS: reinstall sounddevice (its wheel bundles PortAudio)") from e
    return sd


@dataclass
class DeviceInfo:
    index: int
    name: str
    hostapi: str
    max_input_channels: int
    max_output_channels: int
    default_samplerate: float
    default_input: bool = False
    default_output: bool = False


def list_devices() -> List[DeviceInfo]:
    sd = _sd()
    apis = sd.query_hostapis()
    try:
        d_in, d_out = sd.default.device
    except Exception:  # pragma: no cover - backend specific
        d_in, d_out = -1, -1
    out = []
    for i, d in enumerate(sd.query_devices()):
        out.append(DeviceInfo(i, d["name"], apis[d["hostapi"]]["name"], int(d["max_input_channels"]),
                              int(d["max_output_channels"]), float(d["default_samplerate"]),
                              i == d_in, i == d_out))
    return out


def resolve_device(spec: Union[int, str, None], kind: str) -> Optional[int]:
    """Device by index, or by a case-insensitive part of its name. None = system default."""
    if spec is None or spec == "":
        return None
    if isinstance(spec, int) or str(spec).lstrip("-").isdigit():
        return int(spec)
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    matches = [d for d in list_devices()
               if str(spec).lower() in d.name.lower() and getattr(d, key) > 0]
    if not matches:
        raise AudioBackendError(f"no {kind} device matches {spec!r} (see 'ionos devices')")
    if len(matches) > 1:
        names = ", ".join(f"{d.index}: {d.name} [{d.hostapi}]" for d in matches)
        raise AudioBackendError(f"{kind} device {spec!r} is ambiguous: {names}. Use the index.")
    return matches[0].index


Callback = Callable[[Optional[np.ndarray], Optional[np.ndarray], int, bool], None]


class SoundDeviceBackend:
    """Opens PortAudio streams that call `callback(indata, outdata, frames, xrun)`."""

    def __init__(self, input_device: Optional[int], output_device: Optional[int], samplerate: int,
                 in_channels: int, out_channels: int, block_size: int, latency: str = "low"):
        self.args = (input_device, output_device, samplerate, in_channels, out_channels, block_size)
        self.latency = latency
        self._streams = []

    def start(self, callback: Callback) -> None:
        sd = _sd()
        dev_in, dev_out, rate, cin, cout, bs = self.args
        common = dict(samplerate=rate, blocksize=bs, dtype="float32", latency=self.latency)
        try:
            same = dev_in == dev_out or (dev_in is None and dev_out is None)
            if same:
                def cb(indata, outdata, frames, _time, status):
                    callback(indata, outdata, frames, bool(status))
                self._streams = [sd.Stream(device=(dev_in, dev_out), channels=(cin, cout),
                                           callback=cb, **common)]
            else:
                def cb_in(indata, frames, _time, status):
                    callback(indata, None, frames, bool(status))

                def cb_out(outdata, frames, _time, status):
                    callback(None, outdata, frames, bool(status))
                self._streams = [sd.InputStream(device=dev_in, channels=cin, callback=cb_in, **common),
                                 sd.OutputStream(device=dev_out, channels=cout, callback=cb_out, **common)]
            for s in self._streams:
                s.start()
        except AudioBackendError:
            raise
        except Exception as e:  # PortAudioError, ValueError for bad settings
            self.stop()
            raise AudioBackendError(f"could not open the audio device(s): {e}") from e

    def stop(self) -> None:
        for s in self._streams:
            try:
                s.stop()
                s.close()
            except Exception:  # pragma: no cover
                pass
        self._streams = []


class FakeBackend:
    """Drives the callback from a thread or step by step, for tests and demos without hardware.

    `source(n)` returns the next n input frames; output frames are collected in
    `captured`. `out_rate_ppm` lets the output clock run faster or slower than
    the input clock to exercise the drift control (separate devices).
    """

    def __init__(self, samplerate: int, in_channels: int, out_channels: int, block_size: int,
                 source: Optional[Callable[[int], np.ndarray]] = None, duplex: bool = True,
                 out_rate_ppm: float = 0.0):
        self.samplerate, self.cin, self.cout, self.block = samplerate, in_channels, out_channels, block_size
        self.source = source or (lambda n: np.zeros((n, in_channels), np.float32))
        self.duplex = duplex
        self.out_rate_ppm = out_rate_ppm
        self.captured: List[np.ndarray] = []
        self._callback: Optional[Callback] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._out_acc = 0.0

    def start(self, callback: Callback, realtime: bool = False) -> None:
        self._callback = callback
        if realtime:
            self._running = True
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def tick(self) -> None:
        """One device period: one input block, and one output block (or a drifted count)."""
        assert self._callback is not None, "start() first"
        indata = np.asarray(self.source(self.block), np.float32).reshape(self.block, self.cin)
        if self.duplex:
            outdata = np.zeros((self.block, self.cout), np.float32)
            self._callback(indata, outdata, self.block, False)
            self.captured.append(outdata.copy())
            return
        self._callback(indata, None, self.block, False)
        self._out_acc += self.block * (1 + self.out_rate_ppm * 1e-6)
        n = int(self._out_acc)
        self._out_acc -= n
        outdata = np.zeros((n, self.cout), np.float32)
        self._callback(None, outdata, n, False)
        self.captured.append(outdata.copy())

    def _loop(self) -> None:
        period = self.block / self.samplerate
        t_next = time.perf_counter()
        while self._running:
            self.tick()
            t_next += period
            time.sleep(max(0.0, t_next - time.perf_counter()))

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    def output(self) -> np.ndarray:
        return np.concatenate(self.captured) if self.captured else np.zeros((0, self.cout), np.float32)
