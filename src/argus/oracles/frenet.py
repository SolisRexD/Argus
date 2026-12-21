"""RoadFrenetOracle: (lane, s, d) <-> cartesian along lane centerlines."""
from __future__ import annotations

import numpy as np


class RoadFrenetOracle:
    def __init__(self, world):
        self.lanes = {}
        rn = world.road_network() if "road_network" in world.extensions else None
        if rn is None:
            return
        for l in rn.lanes:
            pts = np.asarray(l.centerline, float)
            seg = np.linalg.norm(np.diff(pts[:, :2], axis=0), axis=1)
            cum = np.concatenate([[0.0], np.cumsum(seg)])
            self.lanes[l.id] = (pts, cum, l.width_m)

    def to_frenet(self, x, y):
        best = None
        for lid, (pts, cum, w) in self.lanes.items():
            for i in range(len(pts) - 1):
                a, b = pts[i, :2], pts[i + 1, :2]
                ab = b - a
                L2 = float(ab @ ab)
                if L2 < 1e-12:
                    continue
                t = float(np.clip(((np.array([x, y]) - a) @ ab) / L2, 0, 1))
                p = a + t * ab
                dist = float(np.linalg.norm(np.array([x, y]) - p))
                if best is None or dist < best[0]:
                    n = np.array([-ab[1], ab[0]]) / np.sqrt(L2)
                    d = float((np.array([x, y]) - p) @ n)
                    best = (dist, lid, float(cum[i] + t * np.sqrt(L2)), d)
        if best is None:
            raise ValueError("world has no lanes")
        return best[1], best[2], best[3]

    def to_cartesian(self, lane_id, s, d=0.0):
        pts, cum, w = self.lanes[lane_id]
        s = float(np.clip(s, 0, cum[-1]))
        i = int(np.searchsorted(cum, s, side="right") - 1)
        i = min(max(i, 0), len(pts) - 2)
        t = (s - cum[i]) / max(cum[i + 1] - cum[i], 1e-12)
        a, b = pts[i], pts[i + 1]
        p = a + t * (b - a)
        ab = b[:2] - a[:2]
        n = np.array([-ab[1], ab[0]]) / np.linalg.norm(ab)
        return float(p[0] + n[0] * d), float(p[1] + n[1] * d), float(p[2])

    def length(self, lane_id) -> float:
        return float(self.lanes[lane_id][1][-1])
