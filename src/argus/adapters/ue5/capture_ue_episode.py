"""Argus UE5 synchronized RGB/semantic/instance/depth capture (M4b runtime).

Uses verified UE5 Python APIs: dual sRGB/linear RenderTargets, double capture_scene()
per pose, unreal.RenderingLibrary.export_render_target(), RGB24->uint16 instance
conversion, sky/sentinel->NaN EXR float32 depth normalization, and atomic meta.json
publication compatible with `argus qa --episode`.
"""
import json
import math
import os
import struct
import zlib
from pathlib import Path
import numpy as np
import unreal

ROOT = Path(__file__).resolve().parent
M = json.loads((ROOT / "ue_manifest.json").read_text("utf-8"))
P = json.loads((ROOT / "capture_plan.json").read_text("utf-8"))
EAL = unreal.EditorAssetLibrary
EAA = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def _fov_deg(intr: dict) -> float:
    return math.degrees(2.0 * math.atan(float(intr["width"]) / (2.0 * float(intr["fx"]))))


def make_rt(name, fmt, srgb):
    path = f"/Game/Argus/RenderTargets/{name}"
    if EAL.does_asset_exist(path):
        rt = EAL.load_asset(path)
    else:
        rt = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, "/Game/Argus/RenderTargets", unreal.TextureRenderTarget2D, unreal.TextureRenderTargetFactoryNew()
        )
    rt.set_editor_property("render_target_format", fmt)
    rt.set_editor_property("target_gamma", 2.2 if srgb else 1.0)
    rt.set_editor_property("size_x", int(P["intrinsics"]["width"]))
    rt.set_editor_property("size_y", int(P["intrinsics"]["height"]))
    rt.set_editor_property("clear_color", unreal.LinearColor(0.0, 0.0, 0.0, 1.0))
    return rt


def capture_stream(name, rt, pp=None, hdr=False):
    actor = EAA.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(), unreal.Rotator())
    actor.set_actor_label(f"ArgusCapture_{name}")
    comp = actor.capture_component2d
    comp.set_editor_property("texture_target", rt)
    src_enum = unreal.SceneCaptureSource.SCS_FINAL_COLOR_HDR if hdr else unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR
    comp.set_editor_property("capture_source", src_enum)
    for prop in ("capture_every_frame", "capture_on_movement", "always_persist_rendering_state"):
        try:
            comp.set_editor_property(prop, False)
        except Exception:
            pass
    if pp is not None:
        comp.add_or_update_blendable(pp, 1.0)
    return actor


def _capture_twice(comp):
    comp.capture_scene()
    comp.capture_scene()


def _export_rt(rt, abs_path: Path):
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    unreal.RenderingLibrary.export_render_target(None, rt, str(abs_path.parent), abs_path.name)


def _write_png_gray(path: Path, arr: np.ndarray):
    """Minimal lossless 8-bit or 16-bit single-channel PNG writer (no PIL required)."""
    h, w = arr.shape
    bit_depth = 16 if arr.dtype == np.uint16 else 8
    raw = b"".join(b"\x00" + arr[y].astype(">u2" if bit_depth == 16 else "u1").tobytes() for y in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, bit_depth, 0, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _write_exr_r32(path: Path, depth_m: np.ndarray):
    """Uncompressed scanline R32F EXR writer matching argus.datasets.exr.read_exr_float32."""
    h, w = depth_m.shape

    def attr(name, typ, data):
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


def _swap_instance_materials(inst_mat):
    """Temporarily replace actor materials with M_ArgusInstance; returns restore list."""
    saved = []
    for actor in EAA.get_all_level_actors():
        if not any(str(t).startswith("argus_instance_id:") for t in actor.tags):
            continue
        for comp in actor.get_components_by_class(unreal.StaticMeshComponent):
            mats = [comp.get_material(i) for i in range(comp.get_num_materials())]
            saved.append((comp, mats))
            for i in range(max(1, len(mats))):
                comp.set_material(i, inst_mat)
    return saved


def _restore_materials(saved):
    for comp, mats in saved:
        for i, m in enumerate(mats):
            comp.set_material(i, m)


def _normalize_depth_exr(raw_exr: Path, dst_exr: Path):
    """Replace negative/sky sentinels with NaN and write canonical scanline R32F EXR."""
    from argus.datasets.exr import read_exr_float32
    d = read_exr_float32(raw_exr)
    d = d.copy()
    d[(d <= 0.0) | (d >= 2000.0) | (~np.isfinite(d))] = np.nan
    _write_exr_r32(dst_exr, d)


def _decode_rgb_png_to_ids(raw_png: Path, dst_png: Path, mode: str):
    """Convert exported linear RGBA8 PNG to canonical uint8 semantic or uint16 instance PNG."""
    from PIL import Image
    arr = np.array(Image.open(raw_png))
    if mode == "semantic":
        out = arr[..., 0].astype(np.uint8) if arr.ndim == 3 else arr.astype(np.uint8)
    else:
        r = arr[..., 0].astype(np.uint32)
        g = arr[..., 1].astype(np.uint32)
        b = arr[..., 2].astype(np.uint32)
        ids = r + (g << 8) + (b << 16)
        out = np.clip(ids, 0, 65535).astype(np.uint16)
    _write_png_gray(dst_png, out)


def main():
    ep = ROOT / "episode"
    for sub in ("rgb", "semantic", "instance", "depth", "raw"):
        (ep / sub).mkdir(parents=True, exist_ok=True)
    targets = {
        "rgb": make_rt("RT_ArgusRGB", unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB, True),
        "semantic": make_rt("RT_ArgusSemantic", unreal.TextureRenderTargetFormat.RTF_RGBA8, False),
        "instance": make_rt("RT_ArgusInstance", unreal.TextureRenderTargetFormat.RTF_RGBA8, False),
        "depth": make_rt("RT_ArgusDepth", unreal.TextureRenderTargetFormat.RTF_RGBA32F, False),
    }
    sem_pp = EAL.load_asset("/Game/Argus/Materials/M_ArgusSemantic")
    depth_pp = EAL.load_asset("/Game/Argus/Materials/M_ArgusDepth")
    inst_mat = EAL.load_asset("/Game/Argus/Materials/M_ArgusInstance")
    streams = {
        "rgb": capture_stream("rgb", targets["rgb"], pp=None, hdr=False),
        "semantic": capture_stream("semantic", targets["semantic"], pp=sem_pp, hdr=False),
        "instance": capture_stream("instance", targets["instance"], pp=None, hdr=False),
        "depth": capture_stream("depth", targets["depth"], pp=depth_pp, hdr=True),
    }
    fov = _fov_deg(P["intrinsics"])
    frames = []
    for i, pose in enumerate(P["poses"]):
        t = pose["t"]
        q = pose["r_quat"]
        location = unreal.Vector(float(t[0]), float(t[1]), float(t[2]))
        rotation = unreal.Quat(x=float(q[1]), y=float(q[2]), z=float(q[3]), w=float(q[0])).rotator()
        for actor in streams.values():
            actor.set_actor_location(location, False, False)
            actor.set_actor_rotation(rotation, False)
            actor.capture_component2d.fov_angle = fov

        # 1. RGB, Semantic, Depth with normal scene materials
        rgb_path = ep / "rgb" / f"frame_{i:04d}.png"
        sem_raw = ep / "raw" / f"sem_{i:04d}.png"
        depth_raw = ep / "raw" / f"depth_{i:04d}.exr"
        _capture_twice(streams["rgb"].capture_component2d)
        _export_rt(targets["rgb"], rgb_path)
        _capture_twice(streams["semantic"].capture_component2d)
        _export_rt(targets["semantic"], sem_raw)
        _capture_twice(streams["depth"].capture_component2d)
        _export_rt(targets["depth"], depth_raw)

        # 2. Instance pass via CustomPrimitiveData unlit material swap
        inst_raw = ep / "raw" / f"inst_{i:04d}.png"
        saved = _swap_instance_materials(inst_mat) if inst_mat else []
        try:
            _capture_twice(streams["instance"].capture_component2d)
            _export_rt(targets["instance"], inst_raw)
        finally:
            _restore_materials(saved)

        sem_out = ep / "semantic" / f"frame_{i:04d}.png"
        inst_out = ep / "instance" / f"frame_{i:04d}.png"
        depth_out = ep / "depth" / f"frame_{i:04d}.exr"
        _decode_rgb_png_to_ids(sem_raw, sem_out, "semantic")
        _decode_rgb_png_to_ids(inst_raw, inst_out, "instance")
        _normalize_depth_exr(depth_raw, depth_out)

        frames.append({
            "frame_idx": i,
            "t": pose["t_ir"],
            "r_quat": pose["r_quat_ir"],
            "sensor_id": pose["sensor_id"],
            "meta": pose.get("meta", {}),
            "files": {
                "rgb": f"rgb/frame_{i:04d}.png",
                "semantic": f"semantic/frame_{i:04d}.png",
                "instance": f"instance/frame_{i:04d}.png",
                "depth": f"depth/frame_{i:04d}.exr",
            },
        })
        unreal.log(f"Argus: captured frame {i}/{len(P['poses'])}")

    with (ep / "frames.jsonl").open("w", encoding="utf-8") as f:
        for fr in frames:
            f.write(json.dumps(fr, ensure_ascii=False, allow_nan=False) + "\n")
    meta = dict(P["episode_meta"])
    meta["frame_count"] = len(frames)
    tmp = ep / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False, allow_nan=False), "utf-8")
    os.replace(tmp, ep / "meta.json")
    unreal.log(f"Argus: UE5 episode published ({len(frames)} frames) -> {ep}")


if __name__ == "__main__":
    main()
