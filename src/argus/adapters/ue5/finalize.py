"""Finalize raw UE5 RenderTarget exports into a canonical Argus FlowEpisode.

Decodes UE5 raw PNG/EXR exports (from capture_ue_episode.py) into:
  - rgb/frame_XXXX.png      (RGB uint8 sRGB)
  - semantic/frame_XXXX.png (single-channel uint8 stencil IDs)
  - instance/frame_XXXX.png (single-channel uint16 instance IDs decoded from RGB24 EXR)
  - depth/frame_XXXX.exr    (scanline float32 R32F z_buffer_meters, sky/far = NaN)
  - normal/frame_XXXX.exr   (M12-A, float32 RGB unit vectors in IR world axes)
  - edge/frame_XXXX.png     (M12-A, geometric discontinuities)
  - frames.jsonl + atomic meta.json
"""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import numpy as np
from PIL import Image

from ...datasets.controls import EDGE_CONTRACT, NORMAL_CONTRACT, geometric_edges
from ...datasets.exr import read_exr_float32, write_exr_float32
from ...ir.transforms import linear
from ...utils import atomic_write, sha256_file


def write_exr_r32(path: Path, depth_m: np.ndarray) -> None:
    write_exr_float32(path, depth_m)


def _read_normal(path, contract):
    """Decode the raw GBuffer without consulting depth or semantic labels."""
    if contract.get("raw_encoding") != "ue_world_signed":
        raise ValueError("expected signed UE world normals")
    raw = read_exr_float32(path, ("R", "G", "B"), require_float=True)
    sentinel = np.asarray(contract["raw_sky_sentinel"], dtype=np.float32)
    sky = np.all(np.abs(raw - sentinel) <= 1e-7, axis=2)
    length = np.linalg.norm(raw, axis=2)
    if not np.isfinite(length).all() or np.any(~sky & ((length < .95) | (length > 1.05))):
        raise ValueError(f"invalid foreground normal length in {path}")
    length[sky] = 1.
    raw[sky] = 0.
    raw /= length[..., None]
    # The inverse of the orthogonal part is its transpose. Normals here
    # are row vectors. Remove the centimetre scale before changing axes.
    return raw @ (linear("ue5") / 100.).astype(np.float32)


def _known_ids(src, dst):
    for candidate in (dst / "world_spec.json", src.parent / "world_spec.json"):
        if candidate.is_file():
            spec = json.loads(candidate.read_text("utf-8"))
            known = [int(n["semantic"]["instance_id"]) for n in spec.get("nodes", [])
                     if n.get("semantic") and n["semantic"].get("instance_id") is not None]
            if known:
                return np.asarray(known, dtype=np.uint32)


def _write_png_gray(path: Path, arr: np.ndarray) -> None:
    h, w = arr.shape
    bit_depth = 16 if arr.dtype == np.uint16 else 8
    raw = b"".join(b"\x00" + arr[y].astype(">u2" if bit_depth == 16 else "u1").tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, bit_depth, 0, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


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
    meta = dict(doc["episode_meta"])
    multimodal = ("normal" in meta or "video" in meta or "normal" in meta.get("streams", [])
                  or any("normal" in f["raw_files"] for f in doc["frames"]))
    streams = ["rgb", "semantic", "instance", "depth"]
    if multimodal:
        if "normal" not in meta or not doc["frames"] or any(
                "normal" not in f["raw_files"] for f in doc["frames"]):
            raise ValueError("incomplete normal stream")
        streams.extend(["normal", "edge"])
        meta.update(schema_version="argus_episode/1.1", streams=streams,
                    normal={**meta["normal"], **NORMAL_CONTRACT}, edge=EDGE_CONTRACT)
    for sub in streams:
        (dst / sub).mkdir(parents=True, exist_ok=True)

    known_ids = _known_ids(src, dst)
    frames = []
    for fr in doc["frames"]:
        i = fr["frame_idx"]
        if i != len(frames):
            raise ValueError(f"nonsequential frame index {i}")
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
            ia = read_exr_float32(inst_p, ("R", "G", "B"))
            np.clip(ia, 0., 1., out=ia)
            np.rint(ia * 255., out=ia)
            ids = ia.astype(np.uint32) @ np.array([1, 256, 65536], dtype=np.uint32)
        else:
            ia = np.array(Image.open(inst_p))
            ids = ia[..., 0].astype(np.uint32) + (ia[..., 1].astype(np.uint32) << 8) + (ia[..., 2].astype(np.uint32) << 16)
        # UE edge pixels can contain interpolated 24-bit colors that are not
        # authored instance IDs.  Keep exact IDs and clear only values that
        # cannot exist in the IR world, avoiding a misleading uint16 clamp to
        # 65535 while preserving valid IDs losslessly.
        if known_ids is not None:
            ids[~np.isin(ids, known_ids)] = 0
        if multimodal and ids.max() > 65535:
            raise ValueError(f"frame {i}: visible ID exceeds uint16")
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
        if multimodal:
            normal = _read_normal(src / rf["normal"], meta["normal"])
            if rgb_arr.shape[:2] != d_m.shape or sem_u8.shape != d_m.shape:
                raise ValueError(f"frame {i}: raster dimensions disagree")
            edge = geometric_edges(d_m, normal, ids)
            extra = {"normal": f"normal/frame_{i:04d}.exr", "edge": f"edge/frame_{i:04d}.png"}
            write_exr_float32(dst / extra["normal"], normal)
            _write_png_gray(dst / extra["edge"], edge)
            frames[-1]["files"].update(extra)
            if "timestamp_s" in frames[-1]["meta"]:
                frames[-1]["timestamp_s"] = frames[-1]["meta"]["timestamp_s"]
            if "video" in meta:
                frames[-1]["sha256"] = {k: sha256_file(dst / rel)
                                        for k, rel in frames[-1]["files"].items()}

    atomic_write(dst / "frames.jsonl",
                 "\n".join(json.dumps(fr, ensure_ascii=False, allow_nan=False) for fr in frames) + "\n")
    meta["frame_count"] = len(frames)
    collage = write_inspection_collage(dst, frames, collage_path)
    meta["inspection_collage"] = str(collage)
    published = json.dumps(meta, indent=2, ensure_ascii=False, allow_nan=False)
    if multimodal:
        atomic_write(dst / "episode_meta.json", published)
    atomic_write(dst / "meta.json", published)
    return dst
