"""Minimal WAV reader/writer without third-party dependencies.

Reads PCM 8/16/24/32-bit and IEEE float 32/64-bit, including
WAVE_FORMAT_EXTENSIBLE. Writes float32 (reference format), PCM16 or PCM24.
PCM output is rounded to the nearest step and clipped to full scale; no
dither is added (documented quantization).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

PCM, IEEE_FLOAT, EXTENSIBLE = 1, 3, 0xFFFE
FORMATS = ("float32", "pcm16", "pcm24")


class WavError(ValueError):
    pass


@dataclass
class WavInfo:
    sample_rate: int
    channels: int
    bits: int
    encoding: str      # "pcm" or "float"
    frames: int


def read_wav(path) -> tuple[np.ndarray, WavInfo]:
    """Returns (samples as float64 in [-1, 1), shape (frames, channels), info)."""
    data = Path(path).read_bytes()
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise WavError("not a RIFF/WAVE file")
    pos, fmt, payload = 12, None, None
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = data[pos + 8:pos + 8 + size]
        if cid == b"fmt ":
            fmt = body
        elif cid == b"data":
            payload = body
        pos += 8 + size + (size & 1)
    if fmt is None or payload is None:
        raise WavError("missing fmt or data chunk")
    tag, channels, rate, _, align, bits = struct.unpack("<HHIIHH", fmt[:16])
    if tag == EXTENSIBLE:
        if len(fmt) < 40:
            raise WavError("truncated WAVE_FORMAT_EXTENSIBLE header")
        tag = struct.unpack("<H", fmt[24:26])[0]
    if channels < 1 or align != channels * ((bits + 7) // 8):
        raise WavError("inconsistent fmt chunk")
    width = (bits + 7) // 8
    frames = len(payload) // align
    raw = payload[:frames * align]
    if tag == IEEE_FLOAT and bits in (32, 64):
        x = np.frombuffer(raw, dtype="<f4" if bits == 32 else "<f8").astype(np.float64)
        enc = "float"
    elif tag == PCM and width == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
        enc = "pcm"
    elif tag == PCM and width in (2, 4):
        x = np.frombuffer(raw, dtype="<i2" if width == 2 else "<i4").astype(np.float64)
        x /= 2.0 ** (8 * width - 1)
        enc = "pcm"
    elif tag == PCM and width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v >= 1 << 23, v - (1 << 24), v)
        x = v.astype(np.float64) / 2.0 ** 23
        enc = "pcm"
    else:
        raise WavError(f"unsupported WAV encoding (format tag {tag}, {bits} bit)")
    return x.reshape(frames, channels), WavInfo(rate, channels, bits, enc, frames)


def write_wav(path, x: np.ndarray, sample_rate: int, fmt: str = "float32") -> int:
    """Writes x (frames,) or (frames, channels). Returns the number of clipped samples
    (PCM formats only; float32 keeps values beyond full scale)."""
    if fmt not in FORMATS:
        raise WavError(f"format must be one of {FORMATS}")
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    frames, channels = x.shape
    clipped = 0
    if fmt == "float32":
        payload = x.astype("<f4").tobytes()
        tag, bits = IEEE_FLOAT, 32
    else:
        bits = 16 if fmt == "pcm16" else 24
        full = 2 ** (bits - 1)
        q = np.round(x * full)
        clipped = int(np.count_nonzero((q > full - 1) | (q < -full)))
        q = np.clip(q, -full, full - 1).astype(np.int32)
        if bits == 16:
            payload = q.astype("<i2").tobytes()
        else:
            u = (q & 0xFFFFFF).astype(np.uint32)
            b = np.stack([u & 0xFF, (u >> 8) & 0xFF, (u >> 16) & 0xFF], axis=-1).astype(np.uint8)
            payload = b.tobytes()
        tag = PCM
    align = channels * bits // 8
    fmt_chunk = struct.pack("<HHIIHH", tag, channels, sample_rate, sample_rate * align, align, bits)
    chunks = b"fmt " + struct.pack("<I", len(fmt_chunk)) + fmt_chunk
    if tag == IEEE_FLOAT:  # non-PCM formats should carry a fact chunk
        chunks += b"fact" + struct.pack("<II", 4, frames)
    chunks += b"data" + struct.pack("<I", len(payload)) + payload
    if len(payload) & 1:
        chunks += b"\x00"
    Path(path).write_bytes(b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks)
    return clipped
