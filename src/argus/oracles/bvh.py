"""BVHRaycastOracle: zero-dependency AABB-BVH + analytic primitive intersection.

Ray backend is a Protocol (decision 2026-12-22 #2): M3/M4 can plug a triangle-level
backend (trimesh/embree) for high-poly ArtLibrary .glb without touching callers.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np
from shapely.geometry import Point, Polygon

from ..ir.core import WorldSpec
from ..ir.geometry import effective_geometry, node_footprint, node_z_range
from ..utils import quat_to_matrix


@dataclass(frozen=True)
class Hit:
    node_id: str
    distance: float
    point: tuple[float, float, float]
    normal: tuple[float, float, float]


@runtime_checkable
class RayBackend(Protocol):
    def intersect(self, origin, direction) -> Hit | None: ...


class AnalyticBackend:
    """AABB-BVH over node bounds; exact box/cylinder/prism intersection inside leaves."""

    def __init__(self, world: WorldSpec):
        self.world = world
        self.items = []
        for n in world.nodes:
            if n.geometry is None:
                continue
            fp = node_footprint(world, n)
            zr = node_z_range(world, n)
            if fp is None or fp.is_empty:
                continue
            if zr is None:  # heightfield: bounds from data handled by caller oracle
                continue
            minx, miny, maxx, maxy = fp.bounds
            self.items.append((n, np.array([minx, miny, zr[0]]), np.array([maxx, maxy, zr[1]])))
        self._build()

    def add_bounds(self, node, lo, hi):
        self.items.append((node, np.asarray(lo, float), np.asarray(hi, float)))
        self._build()

    def _build(self):
        self.lo = np.array([it[1] for it in self.items]) if self.items else np.zeros((0, 3))
        self.hi = np.array([it[2] for it in self.items]) if self.items else np.zeros((0, 3))
        self.tree = self._node(np.arange(len(self.items))) if self.items else None

    def _node(self, idx):
        lo, hi = self.lo[idx].min(axis=0), self.hi[idx].max(axis=0)
        if len(idx) <= 4:
            return (lo, hi, idx, None, None)
        axis = int(np.argmax(hi - lo))
        centers = (self.lo[idx, axis] + self.hi[idx, axis]) / 2
        order = idx[np.argsort(centers)]
        mid = len(order) // 2
        return (lo, hi, None, self._node(order[:mid]), self._node(order[mid:]))

    def intersect(self, origin, direction) -> Hit | None:
        o = np.asarray(origin, float); d = np.asarray(direction, float)
        d = d / np.linalg.norm(d)
        best: Hit | None = None
        stack = [self.tree] if self.tree is not None else []
        while stack:
            lo, hi, idx, left, right = stack.pop()
            t = self._slab(o, d, lo, hi)
            if t is None or (best is not None and t > best.distance):
                continue
            if idx is not None:
                for i in idx:
                    h = self._primitive(self.items[i][0], o, d)
                    if h is not None and (best is None or h.distance < best.distance):
                        best = h
            else:
                stack.append(left); stack.append(right)
        return best

    @staticmethod
    def _slab(o, d, lo, hi):
        tmin, tmax = 0.0, np.inf
        for k in range(3):
            if abs(d[k]) < 1e-12:
                if o[k] < lo[k] or o[k] > hi[k]:
                    return None
            else:
                t1, t2 = (lo[k] - o[k]) / d[k], (hi[k] - o[k]) / d[k]
                tmin = max(tmin, min(t1, t2)); tmax = min(tmax, max(t1, t2))
                if tmin > tmax:
                    return None
        return tmin

    def _primitive(self, node, o, d) -> Hit | None:
        g = effective_geometry(self.world, node)
        if g is None or g.kind != "primitive":
            return None
        t, q = self.world.world_pose(node)
        s = np.array(node.transform.s, float)
        R = quat_to_matrix(q)
        ol = (R.T @ (o - t)) / s
        dl = (R.T @ d) / s
        if g.kind == "primitive" and g.shape == "box":
            hs = np.array(g.size) / 2
            tt = self._slab(ol, dl, -hs, hs)
            if tt is None:
                return None
            p = ol + dl * tt
            k = int(np.argmax(np.abs(p / hs)))
            n = np.zeros(3); n[k] = np.sign(p[k])
            return Hit(node.id, float(tt), tuple(o + d * tt), tuple(R @ n))
        if g.kind == "primitive" and g.shape == "cylinder":
            r, hz = g.radius, g.height / 2
            a = dl[0] ** 2 + dl[1] ** 2
            if a < 1e-14:
                return None
            b = 2 * (ol[0] * dl[0] + ol[1] * dl[1])
            c = ol[0] ** 2 + ol[1] ** 2 - r * r
            disc = b * b - 4 * a * c
            cands = []
            if disc >= 0:
                for s in (-1, 1):
                    tt = (-b + s * np.sqrt(disc)) / (2 * a)
                    if tt > 1e-9 and abs(ol[2] + dl[2] * tt) <= hz:
                        cands.append((tt, np.array([ol[0] + dl[0] * tt, ol[1] + dl[1] * tt, 0.0]) / r))
            if abs(dl[2]) > 1e-12:
                for sz in (-1, 1):
                    tt = (sz * hz - ol[2]) / dl[2]
                    if tt > 1e-9:
                        px, py = ol[0] + dl[0] * tt, ol[1] + dl[1] * tt
                        if px * px + py * py <= r * r:
                            cands.append((tt, np.array([0.0, 0.0, sz])))
            if not cands:
                return None
            tt, n = min(cands, key=lambda c: c[0])
            return Hit(node.id, float(tt), tuple(o + d * tt), tuple(R @ n))
        if g.kind == "primitive" and g.shape == "prism":
            poly = Polygon(g.polygon)
            cands = []
            if abs(dl[2]) > 1e-12:
                for sz, zpl in ((1, g.height), (-1, 0.0)):
                    tt = (zpl - ol[2]) / dl[2]
                    if tt > 1e-9:
                        px, py = ol[0] + dl[0] * tt, ol[1] + dl[1] * tt
                        if poly.covers(Point(px, py)):
                            cands.append((tt, np.array([0.0, 0.0, sz])))
            # vertical walls: 2D ray vs polygon edges
            rings = [list(g.polygon)] + [list(h) for h in g.holes]
            for ring in rings:
                m = len(ring)
                for i in range(m):
                    x1, y1 = ring[i]; x2, y2 = ring[(i + 1) % m]
                    ex, ey = x2 - x1, y2 - y1
                    den = dl[0] * ey - dl[1] * ex
                    if abs(den) < 1e-14:
                        continue
                    tt = ((x1 - ol[0]) * ey - (y1 - ol[1]) * ex) / den
                    u = ((x1 - ol[0]) * dl[1] - (y1 - ol[1]) * dl[0]) / den
                    if tt > 1e-9 and 0 <= u <= 1:
                        z = ol[2] + dl[2] * tt
                        if 0 <= z <= g.height:
                            n = np.array([ey, -ex, 0.0]); n /= np.linalg.norm(n)
                            cands.append((tt, n))
            if not cands:
                return None
            tt, n = min(cands, key=lambda c: c[0])
            return Hit(node.id, float(tt), tuple(o + d * tt), tuple(R @ n))
        return None


class BVHRaycastOracle:
    def __init__(self, world: WorldSpec, backend: RayBackend | None = None):
        self.backend = backend or AnalyticBackend(world)
        self.world = world

    def set_backend(self, backend: RayBackend):
        self.backend = backend

    def raycast(self, origin, direction) -> Hit | None:
        return self.backend.intersect(origin, direction)

    def occluded(self, a, b, eps: float = 1e-3) -> bool:
        a = np.asarray(a, float); b = np.asarray(b, float)
        d = b - a
        dist = float(np.linalg.norm(d))
        h = self.raycast(a, d / dist)
        return h is not None and h.distance < dist - eps

    def pixel_fraction(self, node, cam_t, cam_quat, intrinsics) -> float:
        """Projected AABB area / image area (prefilter estimate; QA re-checks renders)."""
        from ..ir.geometry import effective_geometry, node_footprint, node_z_range
        fp = node_footprint(self.world, node)
        zr = node_z_range(self.world, node)
        if fp is None or zr is None:
            return 0.0
        minx, miny, maxx, maxy = fp.bounds
        R = quat_to_matrix(cam_quat)
        corners = np.array([[x, y, z] for x in (minx, maxx) for y in (miny, maxy) for z in zr])
        local = (corners - np.asarray(cam_t, float)) @ R  # camera looks +X, up +Z, left +Y
        near = 0.05
        # clip the 12 AABB edges against the near plane so partially-behind objects
        # still project their in-front portion (M3a fix)
        keep = [p for p in local if p[0] > near]
        edges = [(i, j) for i in range(8) for j in range(i + 1, 8)
                 if np.count_nonzero(np.abs(corners[i] - corners[j]) > 1e-12) == 1]
        for i, j in edges:
            a, b = local[i], local[j]
            if (a[0] > near) != (b[0] > near):
                t = (near - a[0]) / (b[0] - a[0])
                keep.append(a + t * (b - a))
        if not keep:
            return 0.0
        pts = []
        for p in keep:
            u = intrinsics.cx - intrinsics.fx * p[1] / p[0]
            v = intrinsics.cy - intrinsics.fy * p[2] / p[0]
            pts.append((u, v))
        pts = np.array(pts)
        w = max(0.0, min(pts[:, 0].max(), intrinsics.width) - max(pts[:, 0].min(), 0.0))
        h = max(0.0, min(pts[:, 1].max(), intrinsics.height) - max(pts[:, 1].min(), 0.0))
        return float(w * h / (intrinsics.width * intrinsics.height))
