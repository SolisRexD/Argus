"""ClearanceOracle: STRtree footprint distances with z-range awareness."""
from __future__ import annotations

import numpy as np
from shapely.geometry import Point
from shapely.strtree import STRtree

from ..ir.geometry import node_footprint, node_z_range

OBSTACLE_CLASSES = {"building", "tree", "obstacle", "traffic_sign", "prop", "bench", "fence"}


class ClearanceOracle:
    def __init__(self, world, classes=OBSTACLE_CLASSES):
        self.entries = []
        for n in world.nodes:
            if n.semantic is None or n.semantic.cls not in classes:
                continue
            fp = node_footprint(world, n)
            zr = node_z_range(world, n)
            if fp is None or zr is None or fp.is_empty:
                continue
            self.entries.append((n.id, fp, zr))
        self.geoms = [e[1] for e in self.entries]
        self.tree = STRtree(self.geoms) if self.geoms else None

    def distance_to(self, x, y, z=1.0, classes=None) -> float:
        if self.tree is None:
            return float("inf")
        pt = Point(x, y)
        best = float("inf")
        for i in self.tree.query(pt.buffer(max(best, 50.0)) if best != float("inf") else pt.buffer(50.0)):
            nid, fp, zr = self.entries[i]
            if zr[1] < z - 3.5 or zr[0] > z + 3.5:
                continue
            best = min(best, float(fp.distance(pt)))
        return best

    def clear(self, x, y, z=1.0, min_dist=0.5) -> bool:
        return self.distance_to(x, y, z) >= min_dist
