"""ROS-style occupancy grid (PNG + YAML) from the shared raster bundle.

Drivable (free) = road / road_marking / crosswalk. Dynamic actors (vehicle,
pedestrian) are excluded from the static map. Map frame = LocalCartesianUTM.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import yaml
from PIL import Image

from ...utils import atomic_write

FREE_CLASSES = {"road", "road_marking", "crosswalk"}
IGNORE_CLASSES = {"vehicle", "pedestrian", "sky", "fx"}


def export_occupancy(world, bundle: dict, out_dir) -> list[Path]:
    out_dir = Path(out_dir)
    onto = world.ontology.by_id()
    free_ids = {onto[c].stencil for c in FREE_CLASSES if c in onto}
    ignore_ids = {onto[c].stencil for c in IGNORE_CLASSES if c in onto}
    sem = bundle["semantic"]
    img = np.where(np.isin(sem, list(free_ids | ignore_ids)), 254, 0).astype(np.uint8)
    # Rasterization can leave a one-pixel gap when a lane centerline falls on
    # the boundary between two source cells.  Preserve the road-network
    # contract by burning the sampled lane centerlines into the free mask.
    # This is a geometric free-space annotation, not a blanket dilation of
    # obstacles, and keeps the occupancy map aligned with the IR network.
    gr = bundle["georef"]
    tf = bundle["transform"]
    g = float(bundle["gsd"])
    H, W = bundle["shape"]
    origin_local = (tf.c - gr.origin_utm[0], tf.f - H * g - gr.origin_utm[1], 0.0)
    try:
        rn = world.road_network()
    except Exception:
        rn = None
    if rn is not None:
        for lane in rn.lanes:
            pts = np.asarray(lane.centerline, dtype=float)
            dense = []
            for a, b in zip(pts[:-1], pts[1:]):
                length = float(np.linalg.norm(b[:2] - a[:2]))
                count = max(1, int(np.ceil(length / max(g * 0.5, 1e-6))))
                dense.extend(np.linspace(a, b, count, endpoint=False))
            if len(pts):
                dense.append(pts[-1])
            for p in dense:
                lx, ly, _ = gr.enu_to_local(float(p[0]), float(p[1]), float(p[2]))
                c = int((lx - origin_local[0]) / g)
                r = int(H - (ly - origin_local[1]) / g)
                if 0 <= r < H and 0 <= c < W:
                    img[max(0, r - 1):min(H, r + 2), max(0, c - 1):min(W, c + 2)] = 254
    png_path = out_dir / "occupancy_grid.png"
    out_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img, mode="L").save(png_path)
    meta = {"image": "occupancy_grid.png", "mode": "trinary", "resolution": g,
            "origin": [float(v) for v in origin_local], "negate": 0,
            "occupied_thresh": 0.65, "free_thresh": 0.196}
    yaml_path = out_dir / "occupancy_grid.yaml"
    atomic_write(yaml_path, yaml.safe_dump(meta, sort_keys=False))
    return [png_path, yaml_path]
