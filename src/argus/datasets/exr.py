"""Minimal scanline EXR float reader (NONE/ZIPS/ZIP), stdlib + NumPy only.

M4 UE depth kits request uncompressed scanline EXR. ZIP support keeps the reader
useful for common DCC outputs without adding an OpenEXR native dependency.
"""
from __future__ import annotations
import struct
import zlib
from pathlib import Path
import numpy as np


def _cstring(buf, pos):
    end = buf.index(0, pos)
    return buf[pos:end].decode("ascii"), end + 1


def _header(path):
    data = Path(path).read_bytes()
    if len(data) < 8 or struct.unpack_from("<I", data)[0] != 20000630:
        raise ValueError("not an OpenEXR file")
    pos = 8; attrs = {}
    while data[pos]:
        name, pos = _cstring(data, pos); typ, pos = _cstring(data, pos)
        size = struct.unpack_from("<I", data, pos)[0]; pos += 4
        attrs[name] = (typ, data[pos:pos + size]); pos += size
    pos += 1
    return data, attrs, pos


def _channels(raw):
    out = []; pos = 0
    while raw[pos]:
        name, pos = _cstring(raw, pos)
        pixel = struct.unpack_from("<i", raw, pos)[0]; pos += 16  # type+linear/reserved+sampling
        out.append((name, pixel))
    return out


def read_exr_float32(path, channel=None):
    data, attrs, pos = _header(path)
    compression = attrs.get("compression", (None, b"\0"))[1][0]
    if compression not in (0, 2, 3):
        raise ValueError(f"EXR compression {compression} unsupported; use NONE/ZIPS/ZIP scanline")
    x0, y0, x1, y1 = struct.unpack("<4i", attrs["dataWindow"][1])
    width, height = x1 - x0 + 1, y1 - y0 + 1
    channels = _channels(attrs["channels"][1])
    channel = channel or ("Y" if any(c[0] == "Y" for c in channels) else "R")
    if channel not in [c[0] for c in channels]:
        raise ValueError(f"EXR has no {channel!r} channel")
    lines_per = 16 if compression == 3 else 1
    chunks = (height + lines_per - 1) // lines_per
    offsets = struct.unpack_from(f"<{chunks}Q", data, pos)
    result = np.full((height, width), np.nan, np.float32)
    for off in offsets:
        y, size = struct.unpack_from("<iI", data, off)
        payload = data[off + 8:off + 8 + size]
        nlines = min(lines_per, y1 - y + 1)
        row_bytes = sum(width * (2 if p == 1 else 4) for _, p in channels)
        if compression in (2, 3):
            raw = bytearray(zlib.decompress(payload))
            for i in range(1, len(raw)):
                raw[i] = (int(raw[i]) + int(raw[i - 1]) - 128) & 255
            tmp = bytes(raw); half = (len(tmp) + 1) // 2
            decoded = bytearray(len(tmp)); j = 0
            for i in range(half):
                decoded[j] = tmp[i]; j += 1
                if i + half < len(tmp):
                    decoded[j] = tmp[i + half]; j += 1
            payload = bytes(decoded)
        if len(payload) != row_bytes * nlines:
            raise ValueError("EXR chunk size mismatch")
        p = 0
        for line in range(nlines):
            yy = y - y0 + line
            for name, pixel in channels:
                dt = {0: "<u4", 1: "<f2", 2: "<f4"}[pixel]
                nbytes = width * (2 if pixel == 1 else 4)
                if name == channel:
                    result[yy] = np.frombuffer(payload[p:p + nbytes], dtype=dt).astype(np.float32)
                p += nbytes
    return result
