"""Client for the VARA HF TCP host interface (command port 8300, data port 8301 by default).

Command port: ASCII commands ending in CR (MYCALL, LISTEN ON/OFF, CONNECT <src>
<dst>, DISCONNECT, ABORT, BW500/BW2300/BW2750, COMPRESSION, VERSION) and
asynchronous messages ending in CR (CONNECTED <src> <dst> [<bw>], DISCONNECTED,
BUFFER <n>, PTT ON/OFF, BUSY ON/OFF, PENDING, REGISTERED, IAMALIVE, OK, WRONG).
Data port: a plain byte stream in both directions, no framing.

Note: unregistered VARA HF versions limit the speed; the version and
registration lines the modem reports are kept in the results.
"""
from __future__ import annotations

import time
from typing import Optional

from .ardop import ArdopClient, ModemError

VARA_BANDWIDTHS = (500, 2300, 2750)


class VaraClient(ArdopClient):
    def __init__(self, host: str = "127.0.0.1", port: int = 8300, data_port: Optional[int] = None,
                 name: str = "vara", timeout: float = 5.0):
        super().__init__(host, port, data_port, name, timeout)
        self.registration: Optional[str] = None

    def _read_data(self) -> None:
        try:
            while not self._closed:
                chunk = self._data.recv(65536)
                if not chunk:
                    break
                with self._lock:
                    self.rx += chunk
        except OSError:
            pass

    def send_data(self, data: bytes) -> None:
        try:
            self._data.sendall(data)
        except OSError as e:
            raise ModemError(f"{self.name}: data connection lost ({e})") from e

    def _on_line(self, line: str) -> None:
        words = line.split()
        if words and words[0].upper() == "CONNECTED" and line != "__CLOSED__":
            # CONNECTED <src> <dst> [<bw>]: remember the other station and the bandwidth
            self._log(line)
            self.connected_to = words[2] if len(words) > 2 else (words[1] if len(words) > 1 else "?")
            self.bandwidth = int(words[3]) if len(words) > 3 and words[3].isdigit() else None
            self.events.lines.put((time.monotonic(), line))
            return
        if words and "REGISTERED" in line.upper():
            self.registration = line
        super()._on_line(line)

    def setup(self, mycall: str, bandwidth, arq_timeout_s: int, listen: bool) -> Optional[str]:
        bw = int(str(bandwidth).upper().replace("BW", "").replace("MAX", "") or 2300)
        if bw not in VARA_BANDWIDTHS:
            raise ModemError(f"{self.name}: VARA HF bandwidth must be one of {VARA_BANDWIDTHS}, not {bw}")
        self.send("VERSION")
        line = self.wait_for("VERSION", 2.0)
        self.send(f"MYCALL {mycall}")
        self.send(f"BW{bw}")
        self.send("COMPRESSION OFF")      # test data are incompressible anyway; keeps runs comparable
        self.listen(listen)
        return line.split(None, 1)[1] if line and " " in line else None

    def listen(self, on: bool) -> None:
        self.send("LISTEN ON" if on else "LISTEN OFF")

    def call(self, mycall: str, target: str, repeats: int) -> None:
        # VARA has no repeat count in the command; the number of attempts is set in VARA itself
        self.send(f"CONNECT {mycall} {target}")

    def reset_link(self) -> None:
        self.send("ABORT")
        time.sleep(0.2)
        self.drain()
        self.take_rx()
        self.buffer = 0
        self.connected_to = None
