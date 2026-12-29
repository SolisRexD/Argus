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


def read_exr_float32(path, channel=None, *, require_float=False):
    """Read a plane or a tuple of planes in channel order, decompressing once."""
    data, attrs, pos = _header(path)
    compression = attrs.get("compression", (None, b"\0"))[1][0]
    if compression not in (0, 2, 3):
        raise ValueError(f"EXR compression {compression} unsupported; use NONE/ZIPS/ZIP scanline")
    x0, y0, x1, y1 = struct.unpack("<4i", attrs["dataWindow"][1])
    width, height = x1 - x0 + 1, y1 - y0 + 1
    channels = _channels(attrs["channels"][1])
    channel = channel or ("Y" if any(c[0] == "Y" for c in channels) else "R")
    multi = isinstance(channel, tuple)
    requested = channel if multi else (channel,)
    planes = {name: i for i, name in enumerate(requested)}
    for name in planes:
        if name not in dict(channels):
            raise ValueError(f"EXR has no {name!r} channel")
        if require_float and dict(channels)[name] != 2:
            raise ValueError(f"EXR channel {name!r} is not float32")
    lines_per = 16 if compression == 3 else 1
    chunks = (height + lines_per - 1) // lines_per
    offsets = struct.unpack_from(f"<{chunks}Q", data, pos)
    result = np.full((height, width, len(requested)), np.nan, np.float32)
    for off in offsets:
        y, size = struct.unpack_from("<iI", data, off)
        payload = data[off + 8:off + 8 + size]
        nlines = min(lines_per, y1 - y + 1)
        row_bytes = sum(width * (2 if p == 1 else 4) for _, p in channels)
        # OpenEXR stores a raw chunk if lossless compression would expand it.
        if compression in (2, 3) and size < row_bytes * nlines:
            raw = np.frombuffer(zlib.decompress(payload), dtype=np.uint8).copy()
            raw[1:] -= np.uint8(128)
            pred = np.cumsum(raw, dtype=np.uint8)
            half = (len(pred) + 1) // 2
            decoded = np.empty(len(pred), dtype=np.uint8)
            decoded[0::2] = pred[:half]
            decoded[1::2] = pred[half:]
            payload = decoded.tobytes()
        if len(payload) != row_bytes * nlines:
            raise ValueError("EXR chunk size mismatch")
        p = 0
        for line in range(nlines):
            yy = y - y0 + line
            for name, pixel in channels:
                dt = {0: "<u4", 1: "<f2", 2: "<f4"}[pixel]
                nbytes = width * (2 if pixel == 1 else 4)
                if name in planes:
                    result[yy, :, planes[name]] = np.frombuffer(payload, dtype=dt, count=width, offset=p)
                p += nbytes
    return result if multi else result[..., 0]


def write_exr_float32(path, image):
    """Write spec-compliant uncompressed float R or RGB scanlines."""
    a = np.asarray(image, dtype="<f4")
    if a.ndim == 2:
        a = a[..., None]
        names = "R"
    elif a.ndim == 3 and a.shape[2] == 3:
        names = "BGR"  # OpenEXR packs scanline channels in alphabetical order.
        a = a[..., ::-1]
    else:
        raise ValueError("EXR expects HxW or HxWx3")
    h, w, channels = a.shape

    def attr(name, typ, data):
        return name.encode() + b"\0" + typ.encode() + b"\0" + struct.pack("<I", len(data)) + data

    window = struct.pack("<4i", 0, 0, w - 1, h - 1)
    ch = b"".join(name.encode()+b"\0"+struct.pack("<iB3xii", 2, 0, 1, 1) for name in names)
    header = (struct.pack("<II", 20000630, 2) + attr("channels", "chlist", ch + b"\0")
              + attr("compression", "compression", b"\0") + attr("lineOrder", "lineOrder", b"\0")
              + attr("dataWindow", "box2i", window) + attr("displayWindow", "box2i", window)
              + attr("pixelAspectRatio", "float", struct.pack("<f", 1.))
              + attr("screenWindowCenter", "v2f", struct.pack("<2f", 0., 0.))
              + attr("screenWindowWidth", "float", struct.pack("<f", 1.)) + b"\0")
    size = w * channels * 4
    offsets = len(header) + 8 * h + (8 + size) * np.arange(h, dtype="<u8")
    with Path(path).open("wb") as out:
        out.write(header)
        out.write(offsets.tobytes())
        for y, row in enumerate(a):
            out.write(struct.pack("<iI", y, size))
            out.write(row.T.tobytes())
