"""Stage 3b: compile the IR into a static offline three.js preview (no CDN)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np

from ..assets.vehicle import vehicle_visuals
from ..utils import quat_to_matrix
from ..ir.core import WorldSpec
from ..ir.geometry import (chain_scale, effective_geometry,
                           lane_boundaries, mesh_world_vertices, node_footprint, node_z_range,
                           terrain_lod)
from ..utils import atomic_write

STATIC = Path(__file__).parent / "static"
ENVELOPE_CLASSES = {"building", "tree", "obstacle", "traffic_sign", "prop", "bench", "fence"}


def build_preview(world: WorldSpec, world_dir, out_dir=None) -> Path:
    world_dir = Path(world_dir)
    out = Path(out_dir) if out_dir else world_dir / "preview"
    (out / "vendor").mkdir(parents=True, exist_ok=True)
    for f in ("three.module.min.js", "OrbitControls.js"):
        shutil.copyfile(STATIC / "vendor" / f, out / "vendor" / f)
    shutil.copyfile(STATIC / "app.js", out / "app.js")
    onto = {c.id: {"color": list(c.color), "stencil": c.stencil} for c in world.ontology.classes}
    site = world.extensions.get("palimpsest")
    colors = {m.id: m.base_color for m in world.materials} if site else {}
    nodes, heightfield, obstacles = [], None, []
    xs, ys = [], []
    vehicles = vehicle_visuals(world) if "m11" in world.extensions else {}
    for n in world.nodes:
        g = n.geometry
        if g is None or "decal" in n.tags:
            continue
        t, q = world.world_pose(n)
        if g.kind == "heightfield":
            h = np.load(world_dir / g.file)
            stride = max(1, (max(h.shape) - 1) // 256)
            h_disp = terrain_lod(world, n, world_dir, h, stride)
            # PlaneGeometry vertices run north->south; flip row order so terrain matches ENU (+Y north).
            heightfield = {"data": [round(float(v), 3) for v in h_disp[::-1].ravel()],
                           "rows": int(h_disp.shape[0]), "cols": int(h_disp.shape[1]),
                           "size": list(g.size), "t": t.tolist()}
            # Optional M10 four-channel terrain weights share the DTM lattice.
            # Keep them in the preview payload so Three.js can render the same
            # physical/biome split as the engine adapters.  Older worlds simply
            # omit this field and retain the historical elevation tint.
            splat_file = getattr(g, "splatmap_file", None)
            if splat_file:
                splat = np.load(world_dir / splat_file, allow_pickle=False)
                if splat.ndim != 3 or splat.shape[-1] != 4:
                    raise ValueError("heightfield splatmap must be HxWx4")
                if splat.shape[:2] != h.shape:
                    raise ValueError("heightfield splatmap and DTM must share a lattice")
                splat_lod = splat[::stride, ::stride][::-1]
                heightfield["splat"] = [round(float(v), 5) for v in splat_lod.ravel()]
                heightfield["splat_channels"] = list(getattr(g, "splat_channels", ()) or ())
            if site:
                grid = site["hydrology"]["grid"]
                moisture = np.load(world_dir / grid["layers"]["moisture"], allow_pickle=False)
                if (moisture.shape != h.shape or not np.allclose(grid["origin"], t[:2]-np.array(g.size)/2)
                        or not np.allclose(grid["dx"]*(np.array(h.shape[::-1])-1), g.size)):
                    raise ValueError("biome raster and DTM must share an ENU lattice")
                heightfield["moisture"] = [round(float(v), 3) for v in moisture[::stride, ::stride][::-1].ravel()]
            fp = node_footprint(world, n)
            xs += list(fp.exterior.coords.xy[0]); ys += list(fp.exterior.coords.xy[1])
            continue
        style = {"color": colors[n.material]} if n.material in colors else {}
        if "photoreal_vehicle" in n.tags and g.asset_id in vehicles:
            for i, (shade, verts, faces) in enumerate(vehicles[g.asset_id]):
                xyz = (verts * chain_scale(world, n)) @ quat_to_matrix(q).T + t
                color = style.get("color", (.34, .36, .38)) if shade == "paint" else shade
                nodes.append(dict(id=f"{n.id}_{i}", cls="vehicle", tags=n.tags, color=color,
                                  t=[0, 0, 0], q=[1, 0, 0, 0], s=[1, 1, 1],
                                  geom=dict(shape="mesh", verts=xyz.round(4).ravel().tolist(),
                                            faces=faces.ravel().tolist())))
            continue
        if g.kind == "mesh":
            verts, faces = mesh_world_vertices(world, n, world_dir)
            geom = {
                "shape": "mesh",
                "verts": [round(float(v), 3) for v in verts.ravel()],
                "faces": [int(i) for i in faces.ravel()],
            }
            nodes.append({"id": n.id, "cls": n.semantic.cls if n.semantic else "prop",
                          "tags": list(n.tags or []), "t": [0.0, 0.0, 0.0], "q": [1.0, 0.0, 0.0, 0.0],
                          "s": [1.0, 1.0, 1.0], "geom": geom, **style})
            if len(verts):
                xs += [float(verts[:, 0].min()), float(verts[:, 0].max())]
                ys += [float(verts[:, 1].min()), float(verts[:, 1].max())]
            continue
        g = effective_geometry(world, n)
        if g is None or g.kind != "primitive":
            raise ValueError(f"preview: geometry {g.kind if g else None} not supported")
        geom = {"shape": g.shape}
        if g.shape == "box":
            geom["size"] = list(g.size)
        elif g.shape == "cylinder":
            geom.update(radius=g.radius, height=g.height)
        else:
            geom.update(polygon=[list(p) for p in g.polygon],
                        holes=[[list(p) for p in h] for h in g.holes], height=g.height)
        sc = chain_scale(world, n).tolist()
        nodes.append({"id": n.id, "cls": n.semantic.cls if n.semantic else "prop",
                      "tags": list(n.tags or []), "t": t.tolist(), "q": q.tolist(), "s": sc, "geom": geom, **style})
        fp = node_footprint(world, n)
        if fp is not None:
            xs += list(fp.exterior.coords.xy[0]); ys += list(fp.exterior.coords.xy[1])
        if n.semantic is not None and n.semantic.cls in ENVELOPE_CLASSES:
            zr = node_z_range(world, n)
            minx, miny, maxx, maxy = fp.bounds
            obstacles.append({"id": n.id, "min": [minx, miny, zr[0]], "max": [maxx, maxy, zr[1]]})
    lanes = []
    if "road_network" in world.extensions:
        for l in world.road_network().lanes:
            left, right = lane_boundaries(l)
            lanes.append({"id": l.id, "centerline": [list(p) for p in l.centerline],
                          "left": left.tolist(), "right": right.tolist(), "junction": l.junction})
            xs += [p[0] for p in l.centerline]; ys += [p[1] for p in l.centerline]
    traj = None
    if world.trajectories:
        traj = [list(w.t) for w in world.trajectories[0].waypoints]
    indoor = None
    if "indoor_layout" in world.extensions:
        il = world.extensions["indoor_layout"]
        indoor = {"rooms": [{"id": r["room_id"], "polygon": r["polygon"], "z": r["z_floor"]} for r in il["rooms"]],
                  "portals": il["portals"], "paths": []}
        ep_file = Path(world_dir) / "ovon_episodes.json"
        if ep_file.is_file():
            indoor["paths"] = [e["path"] for e in json.loads(ep_file.read_text("utf-8"))]
    payload = {"meta": {"name": world.meta.name, "seed": world.meta.generator.seed}, "indoor": indoor,
               "ontology": onto, "nodes": nodes, "heightfield": heightfield, "lanes": lanes,
               "obstacles": obstacles, "trajectory": traj,
               "bounds": [min(xs), min(ys), max(xs), max(ys)]}
    html = (STATIC / "index_template.html").read_text("utf-8").replace(
        "__PAYLOAD__", json.dumps(payload, separators=(",", ":"), allow_nan=False))
    atomic_write(out / "index.html", html)
    return out
