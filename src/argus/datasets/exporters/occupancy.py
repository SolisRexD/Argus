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
    png_path = out_dir / "occupancy_grid.png"
    out_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img, mode="L").save(png_path)
    gr = bundle["georef"]
    tf = bundle["transform"]
    g = bundle["gsd"]
    H = bundle["shape"][0]
    origin_local = (tf.c - gr.origin_utm[0], tf.f - H * g - gr.origin_utm[1], 0.0)
    meta = {"image": "occupancy_grid.png", "mode": "trinary", "resolution": g,
            "origin": [float(v) for v in origin_local], "negate": 0,
            "occupied_thresh": 0.65, "free_thresh": 0.196}
    yaml_path = out_dir / "occupancy_grid.yaml"
    atomic_write(yaml_path, yaml.safe_dump(meta, sort_keys=False))
    return [png_path, yaml_path]
