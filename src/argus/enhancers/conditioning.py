"""Lossless RGB and geometry controls for the isolated transfer worker."""
from __future__ import annotations

import io
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterable

import numpy as np
from PIL import Image

from ..datasets.exr import read_exr_float32
from ..utils import atomic_write, canonical_json, sha256_file
from .backends import EnhanceFrame


# These are source-retention weights in 8-bit units, independent of model
# branch gains. The edge mask takes precedence over every semantic class.
LOCK_POLICY = {
    "default": 96, "edge": 255,
    "regions": {
        "vehicles_and_markings": {"stencils": [6, 24, 25], "value": 255},
        "road": {"stencils": [2, 12], "value": 160},
        "sky": {"stencils": [0, 7], "value": 64},
        "vegetation": {"stencils": [15, 16, 17, 18, 19], "value": 32},
        "sidewalk": {"stencils": [3, 4], "value": 32},
    },
}

# Odd multipliers give distinct, temporally stable colours for all uint8 IDs.
_ID = np.arange(256, dtype=np.uint16)[:, None]
_PALETTE = ((_ID * [97, 57, 17] + [37, 83, 151]) % 256).astype(np.uint8)
_PALETTE[0] = 0


def _labels(frame, name):
    if name not in frame.controls:
        raise ValueError(f"frame {frame.index}: missing {name}")
    with Image.open(io.BytesIO(frame.controls[name])) as image:
        if image.format != "PNG" or image.mode not in ("L", "P") or image.size != frame.rgb.size:
            raise ValueError(f"frame {frame.index}: expected aligned uint8 {name} PNG")
        return np.asarray(image)


def _lock(semantic, edge):
    if np.any((edge != 0) & (edge != 255)):
        raise ValueError("published geometric edge must contain only 0 and 255")
    levels = np.full(256, LOCK_POLICY["default"], np.uint8)
    for region in LOCK_POLICY["regions"].values():
        levels[region["stencils"]] = region["value"]
    mask = levels[semantic]
    mask[edge != 0] = LOCK_POLICY["edge"]
    return Image.fromarray(mask)


def native_lock(frame: EnhanceFrame) -> Image.Image:
    """Return source retention at native resolution, without a resampling round trip."""
    return _lock(_labels(frame, "semantic"), _labels(frame, "edge"))


def _preserve_thin(image, size):
    """Max-pool pixels by target footprint so one-pixel contours survive shrinking."""
    a = np.asarray(image)
    for axis, count in enumerate(reversed(size)):
        length = a.shape[axis]
        if length > count:
            starts = (np.arange(count) * length + (count - 1) // 2) // count
            a = np.maximum.reduceat(a, starts, axis=axis)
    return Image.fromarray(a).resize(size, Image.Resampling.NEAREST)


def restore_rgb(image: Image.Image, source_size) -> Image.Image:
    """Restore a complete RGB frame to the original pinhole raster."""
    return image.convert("RGB").resize(tuple(source_size), Image.Resampling.LANCZOS)


def pack_conditions(frames: Iterable[EnhanceFrame], directory, *, width=1280, height=720) -> dict:
    """Consume a one-shot episode iterator, publishing the manifest after all PNGs.

    Spool only the resized float disparity planes. The mapping to 8-bit codes
    depends on every native depth plane and must be deferred until the end.
    """
    size = width, height
    if any(type(n) is not int or n <= 0 for n in size):
        raise ValueError("control dimensions must be positive integers")
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("conditioning directory must be empty")
    for name in ("visual", "depth", "seg", "edge", "lock"):
        (root / name).mkdir()
    hashes = {}

    def save(stream, index, image):
        rel = f"{stream}/frame_{index:04d}.png"
        image.save(root / rel, compress_level=2)
        hashes[rel] = sha256_file(root / rel)

    count, low, high = 0, math.inf, -math.inf
    with TemporaryDirectory() as scratch:
        tmp = Path(scratch)
        for frame in frames:
            if count == 0:
                source_size = frame.rgb.size
                video = frame.meta.get("video")
                fps = video.get("fps") if video is not None else 12
                if type(fps) not in (int, float) or not math.isfinite(fps) or fps <= 0:
                    raise ValueError("video needs a positive fps")
            if frame.index != count or frame.rgb.size != source_size or frame.meta.get("video") != video:
                raise ValueError(f"frame {count}: inconsistent order, dimensions or video metadata")
            if "depth" not in frame.controls or frame.meta.get("depth", {}).get("semantics") != "z_buffer_meters":
                raise ValueError(f"frame {count}: missing metric Z depth")
            (tmp / "z.exr").write_bytes(frame.controls["depth"])
            z = read_exr_float32(tmp / "z.exr", require_float=True)
            if z.shape != source_size[::-1] or np.isinf(z).any() or (z <= 0).any():
                raise ValueError(f"frame {count}: invalid depth grid")
            inv = np.reciprocal(z)
            if not np.isnan(inv).all():
                low = min(low, float(np.nanmin(inv)))
                high = max(high, float(np.nanmax(inv)))
            plane = Image.fromarray(inv).resize(size, Image.Resampling.NEAREST)
            np.save(tmp / f"{count}.npy", np.asarray(plane), allow_pickle=False)

            semantic = _labels(frame, "semantic")
            edge = _labels(frame, "edge")
            lock = _lock(semantic, edge)
            labels = Image.fromarray(semantic).resize(size, Image.Resampling.NEAREST)
            save("visual", count, frame.rgb.convert("RGB").resize(size, Image.Resampling.LANCZOS))
            save("seg", count, Image.fromarray(_PALETTE[np.asarray(labels)]))
            save("edge", count, _preserve_thin(Image.fromarray(edge), size))
            save("lock", count, _preserve_thin(lock, size))
            count += 1

        if not count or not math.isfinite(low) or not math.isfinite(high):
            raise ValueError("no valid depth samples in sequence")
        if video is not None and video.get("frame_count", count) != count:
            raise ValueError("incomplete video")
        for index in range(count):
            inv = np.load(tmp / f"{index}.npy", allow_pickle=False)
            # Reserve 0 for NaN sky. A single flat plane maps to neutral grey.
            codes = 1 + np.rint(254 * ((inv - low) / (high - low))) if high > low else 128
            values = np.where(np.isnan(inv), 0, codes).astype(np.uint8)
            save("depth", index, Image.fromarray(values))

    manifest = dict(
        schema="argus_conditions/1", frame_count=count, fps=fps, temporal=video is not None,
        source_size=list(source_size), size=list(size), depth_range=[low, high],
        depth_encoding="inverse_meters_sequence_1_to_255_sky_0_flat_128",
        lock_policy=LOCK_POLICY,
        resampling=dict(visual="lanczos", depth="nearest", seg="nearest",
                        edge="max_pool_nearest", lock="max_pool_nearest", restore="lanczos"),
        sha256=hashes,
    )
    atomic_write(root / "conditioning.json", canonical_json(manifest))
    return manifest
