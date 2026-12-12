"""Single-producer/single-consumer ring buffer for audio frames.

One thread writes (e.g. the audio callback), another reads (the DSP worker).
Each side only moves its own index, so no lock is needed: under CPython the
index updates are atomic and the data is written before the index moves.
Writes beyond the free space are dropped and counted (overflow); reads from an
empty buffer return silence and are counted (underflow). Nothing is buffered
without limit.
"""
from __future__ import annotations

import numpy as np


class RingBuffer:
    def __init__(self, capacity: int, channels: int = 1, dtype=np.float32):
        if capacity < 2:
            raise ValueError("capacity must be at least 2 frames")
        self.capacity = int(capacity)
        self.channels = int(channels)
        self._buf = np.zeros((self.capacity, self.channels), dtype=dtype)
        self._w = 0          # total frames written (only the writer changes it)
        self._r = 0          # total frames read (only the reader changes it)
        self.overflow_frames = 0
        self.underflow_frames = 0

    @property
    def available(self) -> int:
        return self._w - self._r

    @property
    def free(self) -> int:
        return self.capacity - self.available

    def write(self, frames: np.ndarray) -> int:
        """Writes up to `free` frames; the rest is dropped and counted. Returns frames written."""
        if len(frames) == 0:
            return 0
        frames = np.asarray(frames).reshape(len(frames), -1)
        n = min(len(frames), self.free)
        if n < len(frames):
            self.overflow_frames += len(frames) - n
        if n:
            start = self._w % self.capacity
            first = min(n, self.capacity - start)
            self._buf[start:start + first] = frames[:first]
            if n > first:
                self._buf[:n - first] = frames[first:n]
            self._w += n
        return n

    def read(self, n: int, fill_silence: bool = True) -> np.ndarray:
        """Reads n frames. Missing frames become silence (counted) if fill_silence,
        otherwise only the available frames are returned."""
        avail = self.available
        take = min(n, avail)
        out = np.zeros((n if fill_silence else take, self.channels), dtype=self._buf.dtype)
        if take:
            start = self._r % self.capacity
            first = min(take, self.capacity - start)
            out[:first] = self._buf[start:start + first]
            if take > first:
                out[first:take] = self._buf[:take - first]
            self._r += take
        if fill_silence and take < n:
            self.underflow_frames += n - take
        return out

    def discard(self, n: int) -> int:
        """Drops up to n of the oldest frames (used by the buffer-level control)."""
        n = min(n, self.available)
        self._r += n
        return n
