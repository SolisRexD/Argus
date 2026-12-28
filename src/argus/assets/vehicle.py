"""Bake the reachable Wave 4.1 GLB hierarchy into one parked-car mesh."""
import os
import json
import struct
from pathlib import Path

import numpy as np

from ..utils import quat_to_matrix


def bake_vehicle(source: Path, low_detail=False):
    """Retain only scene roots and their children, excluding MSFT_lod siblings.

    Interchange asset import drops node-local wheel and hinge poses. Bake those
    into positions and normals before import. glTF -Z forward becomes +X, Y up
    is unchanged, and Interchange converts XYZ to UE XZY.
    """
    data = source.read_bytes()
    magic, version, size, length, kind = struct.unpack_from("<4sIII4s", data)
    if (magic, version, size, kind) != (b"glTF", 2, len(data), b"JSON"):
        raise ValueError(f"Invalid vehicle GLB {source}")
    doc = json.loads(data[20:20 + length])
    buf = bytearray(data[28 + length:])
    primitives = []
    written = set()

    def visit(index, parent):
        node = doc["nodes"][index]
        local = np.eye(4)
        if "matrix" in node:
            local = np.reshape(node["matrix"], (4, 4), order="F")
        else:
            x, y, z, w = node.get("rotation", (0, 0, 0, 1))
            local[:3, :3] = quat_to_matrix([w, x, y, z]) * node.get("scale", [1]*3)
            local[:3, 3] = node.get("translation", [0]*3)
        pose = parent @ local
        for child in node.get("children", []):
            visit(child, pose)
        if "mesh" not in node:
            return
        lods = node.get("extensions", {}).get("MSFT_lod", {}).get("ids", [])
        mesh = doc["nodes"][lods[-1]]["mesh"] if low_detail and lods else node["mesh"]
        for part in doc["meshes"][mesh]["primitives"]:
            for field, accessor in part["attributes"].items():
                if field not in ("POSITION", "NORMAL", "TANGENT"):
                    continue
                if accessor in written:
                    raise ValueError("Wave 4.1 vehicle requires distinct vertex accessors")
                written.add(accessor)
                acc = doc["accessors"][accessor]
                view = doc["bufferViews"][acc["bufferView"]]
                cols = 4 if field == "TANGENT" else 3
                if acc["componentType"] != 5126 or "sparse" in acc:
                    raise ValueError("Unsupported vehicle accessor")
                arr = np.ndarray((acc["count"], cols), "<f4", buffer=buf,
                                 offset=view.get("byteOffset", 0) + acc.get("byteOffset", 0),
                                 strides=(view.get("byteStride", 4 * cols), 4))
                if field == "POSITION":
                    arr[:] = arr @ pose[:3, :3].T + pose[:3, 3]
                    acc.update(min=arr.min(0).tolist(), max=arr.max(0).tolist())
                else:
                    basis = np.linalg.inv(pose[:3, :3]) if field == "NORMAL" else pose[:3, :3].T
                    v = arr[:, :3] @ basis
                    arr[:, :3] = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
            primitives.append(part)

    forward = np.array([[0, 0, -1, 0], [0, 1, 0, 0], [1, 0, 0, 0], [0, 0, 0, 1]])
    for root in doc["scenes"][doc.get("scene", 0)]["nodes"]:
        visit(root, forward)
    doc.update(scene=0, scenes=[{"nodes": [0]}], nodes=[{"mesh": 0, "name": source.stem}],
               meshes=[{"name": source.stem, "primitives": primitives}])
    # Transmission without volume is a Thin Wall shader in Blender. A tinted
    # reflective window also writes depth and stencil in UE's opaque pass.
    for mat in doc["materials"]:
        if "glass" in mat["name"] or "KHR_materials_transmission" in mat.get("extensions", {}):
            mat.pop("extensions", None)
            mat.update(alphaMode="OPAQUE", doubleSided=True)
            mat["pbrMetallicRoughness"].update(baseColorFactor=[.025, .068, .102, 1],
                                               roughnessFactor=.09, metallicFactor=.32)
    doc["extensionsUsed"] = [e for e in doc.get("extensionsUsed", [])
                             if e not in ("MSFT_lod", "OMI_seat", "KHR_materials_transmission")]
    return doc, buf


def vehicle_visuals(world):
    """Use authored far LODs in offline viewers, retaining box collision proxies."""
    refs = {a.asset_id: a for a in world.assets if a.pcg.get("role") == "vehicle"}
    catalog = Path("catalog/catalog.json")
    if not refs:
        return {}
    roots = json.loads(catalog.read_text("utf8"))["roots"] if catalog.exists() else {}
    visuals = {}
    for aid, ref in refs.items():
        root = os.environ.get(ref.root_var or "") or roots.get(ref.root_var)
        if not root or not ref.mesh_rel_path or not (Path(root)/ref.mesh_rel_path).is_file():
            continue
        doc, buf = bake_vehicle(Path(root) / ref.mesh_rel_path, low_detail=True)

        def read(index):
            a = doc["accessors"][index]
            view = doc["bufferViews"][a["bufferView"]]
            dtype = {5126: "<f4", 5125: "<u4", 5123: "<u2", 5121: "u1"}[a["componentType"]]
            cols = 3 if a["type"] == "VEC3" else 1
            offset = view.get("byteOffset", 0) + a.get("byteOffset", 0)
            return np.frombuffer(buf, dtype, a["count"]*cols, offset).reshape(-1, 3)

        groups = {}
        for part in doc["meshes"][0]["primitives"]:
            mat = doc["materials"][part["material"]]
            color = mat["pbrMetallicRoughness"].get("baseColorFactor", [1., 1., 1.])
            # The offline viewers expect display RGB.
            key = "paint" if "paint" in mat["name"] else tuple(np.round(np.sqrt(color[:3]), 2))
            verts = read(part["attributes"]["POSITION"])[:, [0, 2, 1]] * [1., -1., 1.]
            faces = read(part["indices"]).astype(np.int32)
            groups.setdefault(key, []).append((verts, faces))
        points = np.vstack([v for parts in groups.values() for v, _ in parts])
        center = (points.max(0) + points.min(0)) / 2
        scale = ref.dimensions_m / np.ptp(points, axis=0)
        visuals[aid] = []
        for color, parts in groups.items():
            verts = np.vstack([v for v, _ in parts])
            offsets = np.cumsum([0] + [len(v) for v, _ in parts])
            faces = np.vstack([f+i for (_, f), i in zip(parts, offsets)])
            visuals[aid].append((color, (verts-center)*scale, faces))
    return visuals
