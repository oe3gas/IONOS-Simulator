"""Client for the ARDOP TNC host interface over TCP (ardopc, ardopcf, ARDOP_Win).

Command port (default 8515): ASCII commands terminated by CR, replies and
asynchronous messages the same way (CONNECTED, DISCONNECTED, BUFFER, NEWSTATE,
PTT, ...). Data port (command port + 1): host -> TNC frames are a 2-byte
big-endian length followed by the data; TNC -> host frames are a 2-byte
big-endian length, a 3-character type (ARQ, FEC, IDF, ERR) and the data, the
length counting type and data. Reference: "ARDOP TNC Host Mode Interface
Specification" (Winlink) and the wl2k-go implementation.
"""
from __future__ import annotations

import queue
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


class ModemError(RuntimeError):
    pass


@dataclass
class ModemEvents:
    lines: "queue.Queue[Tuple[float, str]]" = field(default_factory=queue.Queue)
    log: List[Tuple[float, str]] = field(default_factory=list)


class ArdopClient:
    """One ARDOP TNC. Thread-safe for one controlling thread; two reader threads."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8515, data_port: Optional[int] = None,
                 name: str = "ardop", timeout: float = 5.0):
        self.host, self.port = host, port
        self.data_port = data_port or port + 1
        self.name = name
        self.timeout = timeout
        self.events = ModemEvents()
        self.rx = bytearray()           # ARQ data received from the remote station
        self.buffer = 0                 # outbound bytes not yet acknowledged
        self.state = "?"
        self.connected_to: Optional[str] = None
        self.bandwidth: Optional[int] = None
        self._cmd = self._data = None
        self._lock = threading.Lock()
        self._closed = False

    # ------------------------------------------------------------ connection
    def open(self) -> "ArdopClient":
        try:
            self._cmd = socket.create_connection((self.host, self.port), timeout=self.timeout)
            self._data = socket.create_connection((self.host, self.data_port), timeout=self.timeout)
        except OSError as e:
            raise ModemError(f"{self.name}: cannot connect to the TNC at {self.host}:{self.port}/"
                             f"{self.data_port} ({e}). Is the modem running with its host interface?") from e
        for s in (self._cmd, self._data):
            s.settimeout(None)
        threading.Thread(target=self._read_cmd, daemon=True, name=f"{self.name}-cmd").start()
        threading.Thread(target=self._read_data, daemon=True, name=f"{self.name}-data").start()
        return self

    def close(self) -> None:
        self._closed = True
        for s in (self._cmd, self._data):
            try:
                if s:
                    s.close()
            except OSError:
                pass

    def _read_cmd(self) -> None:
        buf = b""
        try:
            while not self._closed:
                chunk = self._cmd.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\r" in buf:
                    line, buf = buf.split(b"\r", 1)
                    self._on_line(line.decode("ascii", "replace").strip())
        except OSError:
            pass
        self._on_line("__CLOSED__")

    def _read_exact(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            chunk = self._data.recv(n - len(out))
            if not chunk:
                raise OSError("closed")
            out += chunk
        return out

    def _read_data(self) -> None:
        try:
            while not self._closed:
                (length,) = struct.unpack(">H", self._read_exact(2))
                frame = self._read_exact(length)
                kind, payload = frame[:3].decode("ascii", "replace"), frame[3:]
                if kind == "ARQ":
                    with self._lock:
                        self.rx += payload
                else:
                    self._log(f"<data {kind} {len(payload)} bytes>")
        except OSError:
            pass

    def _log(self, line: str) -> None:
        self.events.log.append((time.monotonic(), line))

    def _on_line(self, line: str) -> None:
        if not line:
            return
        t = time.monotonic()
        self._log(line)
        words = line.split()
        key = words[0].upper()
        if key == "BUFFER" and len(words) > 1 and words[1].isdigit():
            self.buffer = int(words[1])
        elif key == "NEWSTATE" and len(words) > 1:
            self.state = words[1].upper()
        elif key == "CONNECTED":
            self.connected_to = words[1] if len(words) > 1 else "?"
            self.bandwidth = int(words[2]) if len(words) > 2 and words[2].isdigit() else None
        elif key == "DISCONNECTED":
            self.connected_to = None
        self.events.lines.put((t, line))

    # ------------------------------------------------------------ commands
    def send(self, command: str) -> None:
        if self._cmd is None:
            raise ModemError(f"{self.name}: not open")
        self._log("> " + command)
        try:
            self._cmd.sendall(command.encode("ascii") + b"\r")
        except OSError as e:
            raise ModemError(f"{self.name}: TNC connection lost ({e})") from e

    # ardopcf reads host data frames into an 8192-byte buffer and drops the data connection on a larger
    # frame (TCPHostInterface.c); the TNC stays unusable until it is restarted. 4 KiB is safe for all.
    DATA_FRAME_MAX = 4096

    def send_data(self, data: bytes) -> None:
        step = self.DATA_FRAME_MAX
        try:
            for i in range(0, len(data), step):
                part = data[i:i + step]
                self._data.sendall(struct.pack(">H", len(part)) + part)
        except OSError as e:
            raise ModemError(f"{self.name}: data connection lost ({e}); restart the TNC") from e

    def wait_for(self, keys, timeout: float) -> Optional[str]:
        """Waits for an asynchronous line starting with one of `keys`; returns it or None."""
        keys = tuple(k.upper() for k in ([keys] if isinstance(keys, str) else keys))
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None
            try:
                _, line = self.events.lines.get(timeout=left)
            except queue.Empty:
                return None
            if line == "__CLOSED__":
                raise ModemError(f"{self.name}: TNC closed the connection")
            if line.upper().startswith(keys):
                return line

    def drain(self) -> None:
        while True:
            try:
                self.events.lines.get_nowait()
            except queue.Empty:
                return

    def take_rx(self) -> bytes:
        with self._lock:
            data, self.rx = bytes(self.rx), bytearray()
        return data

    def rx_len(self) -> int:
        with self._lock:
            return len(self.rx)

    # ------------------------------------------------------------ high level
    def setup(self, mycall: str, arqbw: str, arq_timeout_s: int, listen: bool) -> Optional[str]:
        """Initialises the TNC for ARQ tests. Returns the version string, if the TNC reports one."""
        self.send("INITIALIZE")
        self.send(f"MYCALL {mycall}")
        self.send("PROTOCOLMODE ARQ")
        self.send(f"ARQBW {arqbw}")
        self.send(f"ARQTIMEOUT {arq_timeout_s}")
        self.send("LISTEN TRUE" if listen else "LISTEN FALSE")
        self.send("VERSION")
        line = self.wait_for("VERSION", 2.0)
        return line.split(None, 1)[1] if line and " " in line else None

    def listen(self, on: bool) -> None:
        self.send("LISTEN TRUE" if on else "LISTEN FALSE")

    def call(self, mycall: str, target: str, repeats: int) -> None:
        self.send(f"ARQCALL {target} {repeats}")

    def reset_link(self) -> None:
        """Ends any connection and clears buffers before a run."""
        self.send("ABORT")
        self.send("PURGEBUFFER")
        time.sleep(0.2)
        self.drain()
        self.take_rx()
        self.buffer = 0
        self.connected_to = None
