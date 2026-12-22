"""Argus multi-frame capture kit (M2 loop A): renders an ObserverSampler plan in
Blender and publishes a FlowEpisode-style episode (meta.json atomic on success).

Outputs per frame: rgb PNG, semantic PNG (stencil ids), instance PNG (instance ids),
depth NPY float32 metres (z_buffer_meters; sky/invalid = NaN), plus frames.jsonl
poses (IR ENU) and camera intrinsics in meta.json.
Run: blender --background --python capture.py
"""
import json
import os
import struct
import zlib
from pathlib import Path

import bpy
import mathutils
import numpy as np

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_blender as bb

def write_png_gray(path, arr, bits):
    """Lossless single-channel PNG (8 or 16 bit), top-left origin, no color management."""
    a = np.asarray(arr)
    h, w = a.shape
    if bits == 16:
        a = a.astype(np.uint16).astype(">u2")
    else:
        a = a.astype(np.uint8)
    raw = b"".join(b"\x00" + a[y].tobytes() for y in range(h))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))

    ihdr = struct.pack(">IIBBBBB", w, h, bits, 0, 0, 0, 0)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))

ROOT = Path(__file__).resolve().parent
PLAN = json.loads((ROOT / "plan.json").read_text("utf-8"))
INTR = PLAN["intrinsics"]
W, H = INTR["width"], INTR["height"]

bb.clear_scene()
nodes_by_id = bb.build_scene()
scene = bpy.context.scene
cam = scene.camera
scene.render.resolution_x = W
scene.render.resolution_y = H
scene.render.resolution_percentage = 100
scene.render.engine = "CYCLES"
scene.cycles.samples = PLAN.get("samples", 16)
scene.cycles.device = "CPU"
scene.view_layers[0].use_pass_object_index = True
scene.view_layers[0].use_pass_z = True
scene.use_nodes = True
bpy.context.view_layer.update()
tree = scene.node_tree
rl = tree.nodes.new("CompositorNodeRLayers")
fo = tree.nodes.new("CompositorNodeOutputFile")
fo.format.file_format = "OPEN_EXR"
fo.format.color_depth = "32"
fo.base_path = str(ROOT / "exr")
fo.file_slots[0].path = "depth_"
fo.file_slots.new("index_")
tree.links.new(rl.outputs["Depth"], fo.inputs[0])
tree.links.new(rl.outputs["IndexOB"], fo.inputs[1])

onto = {c["id"]: c for c in bb.SPEC["ontology"]["classes"]}
inst2sem = {}
for n in bb.SPEC["nodes"]:
    if n.get("semantic"):
        inst2sem[n["semantic"]["instance_id"]] = onto[n["semantic"]["class"]]["stencil"]

for sub in ("rgb", "depth", "semantic", "instance", "exr"):
    (ROOT / sub).mkdir(exist_ok=True)

fix = mathutils.Euler((3.141592653589793 / 2, 0, -3.141592653589793 / 2)).to_quaternion()
frames = []
for i, pose in enumerate(PLAN["poses"]):
    cam.location = pose["t"]
    q = mathutils.Quaternion((pose["r_quat"][0], pose["r_quat"][1], pose["r_quat"][2], pose["r_quat"][3]))
    cam.rotation_euler = (q @ fix).to_euler()
    scene.frame_set(i + 1)
    scene.render.filepath = str(ROOT / "rgb" / f"frame_{i:04d}.png")
    bpy.ops.render.render(write_still=True)
    fno = scene.frame_current
    dimg = bpy.data.images.load(str(ROOT / "exr" / f"depth_{fno:04d}.exr"))
    # Blender image.pixels origin is bottom-left; flip to top-left to match RGB PNG
    depth = np.array(dimg.pixels[:], dtype=np.float32).reshape(H, W, 4)[::-1, :, 0].copy()
    depth[(depth <= 0) | (depth > 1e6)] = np.nan
    np.save(ROOT / "depth" / f"frame_{i:04d}.npy", depth)
    iimg = bpy.data.images.load(str(ROOT / "exr" / f"index_{fno:04d}.exr"))
    inst = np.rint(np.array(iimg.pixels[:], dtype=np.float32).reshape(H, W, 4)[::-1, :, 0]).astype(np.int32)
    sem = np.zeros((H, W), np.uint8)
    for iid, st in inst2sem.items():
        sem[inst == iid] = st
    write_png_gray(ROOT / "instance" / f"frame_{i:04d}.png", inst, 16)
    write_png_gray(ROOT / "semantic" / f"frame_{i:04d}.png", sem, 8)
    bpy.data.images.remove(dimg)
    bpy.data.images.remove(iimg)
    frames.append({"frame_idx": i, "t": pose["t"], "r_quat": pose["r_quat"],
                   "sensor_id": pose["sensor_id"], "meta": pose.get("meta", {}),
                   "files": {"rgb": f"rgb/frame_{i:04d}.png", "depth": f"depth/frame_{i:04d}.npy",
                             "semantic": f"semantic/frame_{i:04d}.png", "instance": f"instance/frame_{i:04d}.png"}})
    print(f"[argus] frame {i} done")

with (ROOT / "frames.jsonl").open("w", encoding="utf-8") as f:
    for fr in frames:
        f.write(json.dumps(fr, ensure_ascii=False, allow_nan=False) + "\n")
meta = dict(PLAN["episode_meta"])
meta["frame_count"] = len(frames)
tmp = ROOT / "meta.json.tmp"
tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False, allow_nan=False), "utf-8")
os.replace(tmp, ROOT / "meta.json")
print(f"[argus] episode published: {len(frames)} frames")
