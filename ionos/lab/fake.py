"""A fake pair of TNCs speaking the ARDOP or VARA TCP host protocol, for tests and dry runs.

The two TNCs share an imaginary radio link whose throughput follows the SNR and
channel the channel control has set for each direction, so a whole test plan
can run without sound cards or modem software. `time_scale` makes the fake link
faster than real time; the runner converts measured times back.
The numbers are illustrative only and say nothing about real ARDOP performance.
"""
from __future__ import annotations

import math
import random
import socket
import struct
import threading
import time
from typing import Callable, Optional

from .plan import Endpoint

# SNR (in 3 kHz) penalty per channel and the throughput curve of the fake modem
CHANNEL_PENALTY_DB = {"WGN": 0.0, "MPG": 3.0, "MPM": 6.0, "MPP": 9.0, "MPD": 12.0}
MAX_RATE_BPS = 180.0
MID_SNR_DB = 2.0
SLOPE_DB = 3.5
CONNECT_MIN_SNR_DB = -12.0
LINK_LOSS_SNR_DB = -14.0


def fake_rate_bps(channel: str, snr_db_3k: float) -> float:
    eff = snr_db_3k - CHANNEL_PENALTY_DB.get(channel, 6.0)
    return MAX_RATE_BPS / (1 + math.exp(-(eff - MID_SNR_DB) / SLOPE_DB))


class _FakeTnc:
    def __init__(self, pair: "FakeArdopPair", name: str):
        self.pair, self.name = pair, name
        self.mycall = name
        self.listen = True
        self.cmd_srv = socket.create_server(("127.0.0.1", 0))
        self.data_srv = socket.create_server(("127.0.0.1", 0))
        self.cmd: Optional[socket.socket] = None
        self.data: Optional[socket.socket] = None
        self.outbox = bytearray()       # host data waiting to be sent over the air
        self.lock = threading.Lock()

    @property
    def endpoint(self) -> Endpoint:
        return Endpoint("127.0.0.1", self.cmd_srv.getsockname()[1], self.data_srv.getsockname()[1])

    def serve(self) -> None:
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        try:
            self.cmd, _ = self.cmd_srv.accept()
            self.data, _ = self.data_srv.accept()
        except OSError:
            return
        threading.Thread(target=self._cmd_loop, daemon=True).start()
        threading.Thread(target=self._data_loop, daemon=True).start()

    def say(self, line: str) -> None:
        try:
            if self.cmd:
                self.cmd.sendall(line.encode() + b"\r")
        except OSError:
            pass

    def deliver(self, data: bytes) -> None:
        try:
            if self.data:
                self.data.sendall(data if self.pair.vara else struct.pack(">H", len(data) + 3) + b"ARQ" + data)
        except OSError:
            pass

    def _cmd_loop(self) -> None:
        buf = b""
        try:
            while True:
                chunk = self.cmd.recv(1024)
                if not chunk:
                    return
                buf += chunk
                while b"\r" in buf:
                    line, buf = buf.split(b"\r", 1)
                    self.pair.command(self, line.decode("ascii", "replace").strip())
        except OSError:
            return

    def _data_loop(self) -> None:
        try:
            while True:
                if self.pair.vara:
                    payload = self.data.recv(65536)
                    if not payload:
                        return
                else:
                    (n,) = struct.unpack(">H", self._recv_exact(2))
                    payload = self._recv_exact(n)
                with self.lock:
                    self.outbox += payload
                self.say(f"BUFFER {len(self.outbox)}")
        except OSError:
            return

    def _recv_exact(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            c = self.data.recv(n - len(out))
            if not c:
                raise OSError("closed")
            out += c
        return out

    def close(self) -> None:
        for s in (self.cmd, self.data, self.cmd_srv, self.data_srv):
            try:
                if s:
                    s.close()
            except OSError:
                pass


class FakeArdopPair:
    """Two fake TNCs. `channel(direction)` returns (channel name, SNR in 3 kHz) or None."""

    def __init__(self, channel: Callable[[str], Optional[tuple]], time_scale: float = 50.0, seed: int = 0,
                 protocol: str = "ardop"):
        self.channel = channel
        self.vara = protocol == "vara"
        self.time_scale = float(time_scale)
        self.rng = random.Random(seed)
        self.a, self.b = _FakeTnc(self, "A"), _FakeTnc(self, "B")
        self.connected = False
        self._link_id = 0
        self._lock = threading.Lock()
        self.a.serve()
        self.b.serve()

    def other(self, t: _FakeTnc) -> _FakeTnc:
        return self.b if t is self.a else self.a

    def _sleep(self, real_s: float) -> None:
        time.sleep(real_s / self.time_scale)

    # ------------------------------------------------------------ host commands
    def command(self, t: _FakeTnc, line: str) -> None:
        words = line.split()
        if not words:
            return
        key = words[0].upper()
        if key == "MYCALL" and len(words) > 1:
            t.mycall = words[1].upper()
        elif key == "LISTEN" and len(words) > 1:
            t.listen = words[1].upper() in ("TRUE", "ON")
        elif key == "VERSION":
            t.say(f"VERSION {'VARA' if self.vara else 'ARDOP'}-FAKE 1.0 (ionos test double)")
        elif key == "CONNECT" and self.vara and len(words) > 2:
            threading.Thread(target=self._call, args=(t, words[2].upper(), 3), daemon=True).start()
        elif key == "ARQCALL" and len(words) > 1:
            threading.Thread(target=self._call, args=(t, words[1].upper(), int(words[2]) if len(words) > 2 else 5),
                             daemon=True).start()
        elif key == "DISCONNECT":
            threading.Thread(target=self._disconnect, args=(2.0,), daemon=True).start()
        elif key == "ABORT":
            self._disconnect(0.0)
        elif key == "PURGEBUFFER":
            with t.lock:
                t.outbox.clear()
            t.say("BUFFER 0")
        if self.vara and key != "VERSION":
            t.say("OK")
        elif key != "VERSION":
            t.say(f"{key} now {' '.join(words[1:])}" if len(words) > 1 else key)

    def _ptt(self, t: _FakeTnc) -> None:
        """A short transmission, reported like the real TNCs do (ARDOP: PTT TRUE/FALSE, VARA: PTT ON/OFF)."""
        t.say("PTT ON" if self.vara else "PTT TRUE")
        t.say("PTT OFF" if self.vara else "PTT FALSE")

    def _direction(self, sender: _FakeTnc) -> str:
        return "a_to_b" if sender is self.a else "b_to_a"

    def _quality(self, sender: _FakeTnc) -> tuple:
        ch = self.channel(self._direction(sender))
        return ch if ch else ("WGN", 30.0)

    def _call(self, caller: _FakeTnc, target: str, repeats: int) -> None:
        callee = self.other(caller)
        if not self.vara:
            caller.say("NEWSTATE ISS")
        for _ in range(max(1, repeats)):
            self._ptt(caller)
            self._sleep(3.0)
            ch, snr = self._quality(caller)
            ch_back, snr_back = self._quality(callee)
            ok = (callee.listen and callee.mycall == target and min(snr - CHANNEL_PENALTY_DB.get(ch, 6) / 2,
                  snr_back - CHANNEL_PENALTY_DB.get(ch_back, 6) / 2) >= CONNECT_MIN_SNR_DB + self.rng.gauss(0, 1))
            if ok:
                self._ptt(callee)
                with self._lock:
                    self.connected = True
                    self._link_id += 1
                    link = self._link_id
                if self.vara:
                    caller.say(f"CONNECTED {caller.mycall} {callee.mycall} 2300")
                    callee.say(f"CONNECTED {caller.mycall} {callee.mycall} 2300")
                else:
                    caller.say(f"CONNECTED {callee.mycall} 2000")
                    callee.say(f"CONNECTED {caller.mycall} 2000")
                threading.Thread(target=self._link, args=(link,), daemon=True).start()
                return
        if not self.vara:
            caller.say(f"STATUS CONNECT TO {target} FAILED!")
            caller.say("NEWSTATE DISC")
        caller.say("DISCONNECTED")

    def _link(self, link: int) -> None:
        """Moves data in both directions while the link stands, at the SNR-dependent rate."""
        tick = 0.5
        while True:
            with self._lock:
                if not self.connected or self._link_id != link:
                    return
            for sender in (self.a, self.b):
                ch, snr = self._quality(sender)
                if snr - CHANNEL_PENALTY_DB.get(ch, 6) / 2 < LINK_LOSS_SNR_DB:
                    self._disconnect(0.0)
                    return
                n = int(fake_rate_bps(ch, snr) * tick * self.rng.uniform(0.7, 1.3))
                with sender.lock:
                    data, sender.outbox[:] = bytes(sender.outbox[:n]), sender.outbox[n:]
                    left = len(sender.outbox)
                if data:
                    self.other(sender).deliver(data)
                    sender.say(f"BUFFER {left}")
            self._sleep(tick)

    def _disconnect(self, delay_s: float) -> None:
        if delay_s:
            self._sleep(delay_s)
        with self._lock:
            was, self.connected = self.connected, False
        if was:
            for t in (self.a, self.b):
                if not self.vara:
                    t.say("NEWSTATE DISC")
                t.say("DISCONNECTED")

    def close(self) -> None:
        with self._lock:
            self.connected = False
        self.a.close()
        self.b.close()
