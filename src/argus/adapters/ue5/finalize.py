"""Finalize raw UE5 RenderTarget exports into a canonical Argus FlowEpisode.

Decodes UE5 raw PNG/EXR exports (from capture_ue_episode.py) into:
  - rgb/frame_XXXX.png      (RGB uint8 sRGB)
  - semantic/frame_XXXX.png (single-channel uint8 stencil IDs)
  - instance/frame_XXXX.png (single-channel uint16 instance IDs decoded from RGB24 EXR)
  - depth/frame_XXXX.exr    (scanline float32 R32F z_buffer_meters, sky/far = NaN)
  - frames.jsonl + atomic meta.json
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import zlib
from pathlib import Path

import numpy as np
from PIL import Image

from ...datasets.exr import read_exr_float32
from ...utils import atomic_write


def _write_png_gray(path: Path, arr: np.ndarray) -> None:
    h, w = arr.shape
    bit_depth = 16 if arr.dtype == np.uint16 else 8
    raw = b"".join(b"\x00" + arr[y].astype(">u2" if bit_depth == 16 else "u1").tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, bit_depth, 0, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def write_exr_r32(path: Path, depth_m: np.ndarray) -> None:
    """Write canonical uncompressed scanline R32F EXR (readable by argus.datasets.exr)."""
    h, w = depth_m.shape

    def attr(name: str, typ: str, data: bytes) -> bytes:
        return name.encode() + b"\0" + typ.encode() + b"\0" + struct.pack("<I", len(data)) + data

    header = struct.pack("<II", 20000630, 2)
    channel = b"R\0" + struct.pack("<iB3xii", 2, 0, 1, 1) + b"\0"
    header += attr("channels", "chlist", channel)
    header += attr("compression", "compression", b"\0")
    header += attr("dataWindow", "box2i", struct.pack("<4i", 0, 0, w - 1, h - 1))
    header += attr("lineOrder", "lineOrder", b"\0") + b"\0"
    table_pos = len(header) + h * 8
    offsets, chunks, pos = [], [], table_pos
    for y in range(h):
        payload = depth_m[y].astype("<f4").tobytes()
        offsets.append(pos)
        chunks.append(struct.pack("<iI", y, len(payload)) + payload)
        pos += 8 + len(payload)
    path.write_bytes(header + struct.pack(f"<{h}Q", *offsets) + b"".join(chunks))


def _preview_tile(arr: np.ndarray, *, palette=False, palette_map=None, depth=False, size=(256, 192)) -> Image.Image:
    """Make a dependency-light review tile without changing canonical outputs."""
    if depth:
        a = np.asarray(arr, dtype=np.float32)
        finite = np.isfinite(a)
        if finite.any():
            lo, hi = np.percentile(a[finite], [2, 98])
            v = np.clip((a - lo) / max(float(hi - lo), 1e-6), 0, 1)
            rgb = np.stack([v, 1.0 - np.abs(v - 0.5) * 2.0, 1.0 - v], axis=-1)
            rgb[~finite] = 0.0
            im = Image.fromarray(np.uint8(np.clip(rgb, 0, 1) * 255), "RGB")
        else:
            im = Image.new("RGB", (a.shape[1], a.shape[0]), (0, 0, 0))
    elif arr.ndim == 2:
        a = np.asarray(arr, dtype=np.uint32)
        if palette:
            if palette_map:
                rgb = np.zeros((*a.shape, 3), dtype=np.uint8)
                for key, color in palette_map.items():
                    rgb[a == int(key)] = np.asarray(color, dtype=np.uint8)
            else:
                r = (a * 97 + 37) & 255
                g = (a * 57 + 83) & 255
                b = (a * 17 + 151) & 255
                rgb = np.stack([r, g, b], axis=-1).astype(np.uint8)
            rgb[a == 0] = 0
            im = Image.fromarray(rgb, "RGB")
        else:
            im = Image.fromarray(np.uint8(np.clip(a, 0, 255)), "L").convert("RGB")
    else:
        im = Image.fromarray(np.asarray(arr, dtype=np.uint8)[..., :3], "RGB")
    return im.resize(size, Image.Resampling.BILINEAR)


def write_inspection_collage(episode_dir, frames, out_path=None) -> Path:
    """Write a 2x4 frame review, each panel containing RGB/semantic/instance/depth."""
    ep = Path(episode_dir)
    out = Path(out_path) if out_path else ep / "inspection_collage.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    palette_map = {}
    world_spec = ep.parent / "world_spec.json"
    if world_spec.is_file():
        try:
            onto = json.loads(world_spec.read_text("utf-8")).get("ontology", {}).get("classes", [])
            palette_map = {int(c["stencil"]): c["color"] for c in onto}
        except (OSError, ValueError, KeyError, TypeError):
            palette_map = {}
    tiles = []
    for fr in frames[:8]:
        rgb = np.array(Image.open(ep / fr["files"]["rgb"]))
        sem = np.array(Image.open(ep / fr["files"]["semantic"]))
        inst = np.array(Image.open(ep / fr["files"]["instance"]))
        depth = read_exr_float32(ep / fr["files"]["depth"], "R")
        panel = Image.new("RGB", (512, 384), (24, 24, 24))
        panel.paste(_preview_tile(rgb, size=(256, 192)), (0, 0))
        panel.paste(_preview_tile(sem, palette=True, palette_map=palette_map, size=(256, 192)), (256, 0))
        panel.paste(_preview_tile(inst, palette=True, size=(256, 192)), (0, 192))
        panel.paste(_preview_tile(depth, depth=True, size=(256, 192)), (256, 192))
        tiles.append(panel)
    while len(tiles) < 8:
        tiles.append(Image.new("RGB", (512, 384), (0, 0, 0)))
    collage = Image.new("RGB", (512 * 4, 384 * 2), (0, 0, 0))
    for i, tile in enumerate(tiles):
        collage.paste(tile, ((i % 4) * 512, (i // 4) * 384))
    collage.save(out)
    return out


def finalize_ue5_episode(raw_episode_dir, out_episode_dir=None, depth_unit_scale: float = 0.01,
                         sky_depth_m: float = 1999.0, collage_path=None) -> Path:
    """Convert UE5 raw_frames.json + raw/* into a validated Argus FlowEpisode."""
    src = Path(raw_episode_dir)
    dst = Path(out_episode_dir) if out_episode_dir else src
    doc = json.loads((src / "raw_frames.json").read_text("utf-8"))
    for sub in ("rgb", "semantic", "instance", "depth"):
        (dst / sub).mkdir(parents=True, exist_ok=True)

    frames = []
    for fr in doc["frames"]:
        i = fr["frame_idx"]
        rf = fr["raw_files"]
        rgb_out = dst / "rgb" / f"frame_{i:04d}.png"
        sem_out = dst / "semantic" / f"frame_{i:04d}.png"
        inst_out = dst / "instance" / f"frame_{i:04d}.png"
        depth_out = dst / "depth" / f"frame_{i:04d}.exr"

        # 1. RGB (strip alpha -> clean RGB uint8 PNG)
        rgb_arr = np.array(Image.open(src / rf["rgb"]))
        if rgb_arr.ndim == 3 and rgb_arr.shape[2] == 4:
            rgb_arr = rgb_arr[..., :3]
        Image.fromarray(rgb_arr.astype(np.uint8)).save(rgb_out)

        # 2. Semantic (linear EXR float or RGBA8 PNG -> single-channel uint8 stencil IDs)
        sem_p = src / rf["semantic"]
        if sem_p.suffix.lower() == ".exr":
            sem_u8 = np.rint(np.clip(read_exr_float32(sem_p, "R"), 0.0, 1.0) * 255.0).astype(np.uint8)
        else:
            sem_raw = np.array(Image.open(sem_p))
            sem_u8 = (sem_raw[..., 0] if sem_raw.ndim == 3 else sem_raw).astype(np.uint8)
        _write_png_gray(sem_out, sem_u8)

        # 3. Instance (EXR RGB24 linear floats -> single-channel uint16 IDs)
        inst_p = src / rf["instance"]
        if inst_p.suffix.lower() == ".exr":
            r = np.rint(np.clip(read_exr_float32(inst_p, "R"), 0.0, 1.0) * 255.0).astype(np.uint32)
            g = np.rint(np.clip(read_exr_float32(inst_p, "G"), 0.0, 1.0) * 255.0).astype(np.uint32)
            b = np.rint(np.clip(read_exr_float32(inst_p, "B"), 0.0, 1.0) * 255.0).astype(np.uint32)
            ids = r + (g << 8) + (b << 16)
        else:
            ia = np.array(Image.open(inst_p))
            ids = ia[..., 0].astype(np.uint32) + (ia[..., 1].astype(np.uint32) << 8) + (ia[..., 2].astype(np.uint32) << 16)
        # UE edge pixels can contain interpolated 24-bit colors that are not
        # authored instance IDs.  Keep exact IDs and clear only values that
        # cannot exist in the IR world, avoiding a misleading uint16 clamp to
        # 65535 while preserving valid IDs losslessly.
        known_ids = None
        for candidate in (dst / "world_spec.json", src.parent / "world_spec.json"):
            if candidate is None or not candidate.is_file():
                continue
            try:
                spec = json.loads(candidate.read_text("utf-8"))
                known_ids = {int(n["semantic"]["instance_id"]) for n in spec.get("nodes", [])
                             if n.get("semantic") and n["semantic"].get("instance_id") is not None}
                if known_ids:
                    break
            except (OSError, ValueError, TypeError, KeyError):
                pass
        if known_ids:
            ids[~np.isin(ids, np.fromiter(known_ids, dtype=np.uint32))] = 0
        _write_png_gray(inst_out, np.clip(ids, 0, 65535).astype(np.uint16))

        # 4. Depth (UE SCS_SCENE_DEPTH in cm -> z_buffer_meters, sky/far -> NaN)
        d_raw = read_exr_float32(src / rf["depth"], "R")
        d_m = (d_raw * depth_unit_scale).astype(np.float32)
        d_m[(d_m <= 0.05) | (d_m >= sky_depth_m) | (~np.isfinite(d_m))] = np.nan
        write_exr_r32(depth_out, d_m)

        frames.append({
            "frame_idx": i,
            "t": fr["t"],
            "r_quat": fr["r_quat"],
            "sensor_id": fr["sensor_id"],
            "meta": fr.get("meta", {}),
            "files": {
                "rgb": f"rgb/frame_{i:04d}.png",
                "semantic": f"semantic/frame_{i:04d}.png",
                "instance": f"instance/frame_{i:04d}.png",
                "depth": f"depth/frame_{i:04d}.exr",
            },
        })

    atomic_write(dst / "frames.jsonl",
                 "\n".join(json.dumps(fr, ensure_ascii=False, allow_nan=False) for fr in frames) + "\n")
    meta = dict(doc["episode_meta"])
    meta["frame_count"] = len(frames)
    collage = write_inspection_collage(dst, frames, collage_path)
    meta["inspection_collage"] = str(collage)
    atomic_write(dst / "meta.json", json.dumps(meta, indent=2, ensure_ascii=False, allow_nan=False))
    return dst
