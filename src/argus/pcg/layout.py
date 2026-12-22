"""Generic SupportSurface layout solver: analytic proposals + layered placement +
bounded backtracking, real-footprint pairwise collision freedom. Domain-neutral
(floor / table top / sidewalk / roof). No indoor nouns hardcoded.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union


@dataclass
class SupportSurface:
    polygon: list[tuple[float, float]]
    z: float = 0.0
    forbidden: list[list[tuple[float, float]]] = field(default_factory=list)

    def poly(self):
        return Polygon(self.polygon)

    def free(self):
        p = self.poly()
        if self.forbidden:
            p = p.difference(unary_union([Polygon(f) for f in self.forbidden]))
        return p


@dataclass
class PlaceRequest:
    req_id: str
    footprint: tuple[float, float]          # (dx, dy) local bbox at yaw=0
    constraints: list = field(default_factory=list)
    margin: float = 0.02


@dataclass
class Placement:
    req_id: str
    x: float
    y: float
    yaw: float


def _rect_fp(x, y, yaw, dx, dy, margin):
    c, s = math.cos(yaw), math.sin(yaw)
    hx, hy = dx / 2 + margin, dy / 2 + margin
    pts = [(x + c * px - s * py, y + s * px + c * py)
           for px, py in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy))]
    return Polygon(pts)


class LayoutSolver:
    def __init__(self, surface: SupportSurface, rng: random.Random, max_backtracks: int = 64):
        self.surface = surface
        self.rng = rng
        self.max_backtracks = max_backtracks
        self.placed: list[tuple[PlaceRequest, Placement, Polygon]] = []
        self.stats = {"proposals": 0, "backtracks": 0}

    def _proposals(self, req: PlaceRequest):
        """Analytic 1D proposals along edges (inward normal) + interior grid fallback."""
        free = self.surface.free()
        poly = self.surface.poly()
        coords = list(poly.exterior.coords)[:-1]
        dx, dy = req.footprint
        for cons in req.constraints:
            kind = cons.get("kind")
            if kind in ("edge", "against_edge"):
                edges = cons.get("edges") or list(range(len(coords)))
                for ei in edges:
                    a = np.array(coords[ei]); b = np.array(coords[(ei + 1) % len(coords)])
                    e = b - a
                    L = float(np.linalg.norm(e))
                    if L < 1e-9:
                        continue
                    u = e / L
                    n = np.array([-u[1], u[0]])          # left normal
                    mid = (a + b) / 2
                    if not poly.covers(Point(*(mid + n * 0.05))):
                        n = -n                              # inward
                    parallel = cons.get("parallel", False)
                    if parallel:
                        yaw = math.atan2(n[1], n[0]) + math.pi / 2   # long axis along edge
                        depth = dy / 2 + req.margin + 1e-9
                        along = dx
                    else:
                        yaw = math.atan2(n[1], n[0])            # Argus +X forward = inward normal
                        depth = dx / 2 + req.margin + 1e-9
                        along = dy
                    n_samples = max(2, int(L / max(along, 0.2)))
                    t_lo = min(0.5, (along / 2 + req.margin) / L)
                    for t in np.linspace(t_lo, 1 - t_lo, n_samples):
                        p = a + e * t + n * depth
                        yield float(p[0]), float(p[1]), yaw
                return  # explicit edge request: never silently fall back to interior
            elif kind == "facing":
                tx, ty = cons["target"]
                for _ in range(24):
                    p = free.centroid if free.is_empty else Point(
                        self.rng.uniform(*free.bounds[0::2]), self.rng.uniform(*free.bounds[1::2]))
                    if not free.covers(p):
                        continue
                    yaw = math.atan2(ty - p.y, tx - p.x)
                    yield float(p.x), float(p.y), yaw
        # interior fallback grid (shuffled deterministically)
        minx, miny, maxx, maxy = free.bounds
        pts = [(x, y) for y in np.arange(miny + dy / 2 + req.margin + 1e-9, maxy - dy / 2 - req.margin + 1e-9, max(dy, 0.25))
               for x in np.arange(minx + dx / 2 + req.margin + 1e-9, maxx - dx / 2 - req.margin + 1e-9, max(dx, 0.25))]
        self.rng.shuffle(pts)
        for x, y in pts:
            if free.covers(Point(x, y)):
                yield float(x), float(y), self.rng.uniform(0, 2 * math.pi)

    def _collides(self, fp: Polygon, ignore: str | None = None):
        for req, pl, other in self.placed:
            if req.req_id == ignore:
                continue
            if fp.intersects(other):
                return True
        return False

    def solve(self, requests: list[PlaceRequest]) -> list[Placement]:
        self.placed = []
        order = list(requests)
        idx = 0
        gens = {}
        backtracks = 0
        while idx < len(order):
            req = order[idx]
            if req.req_id not in gens:
                gens[req.req_id] = self._proposals(req)
            got = None
            for x, y, yaw in gens[req.req_id]:
                self.stats["proposals"] += 1
                fp = _rect_fp(x, y, yaw, *req.footprint, req.margin)
                if not self.surface.free().covers(fp):
                    continue
                if self._collides(fp):
                    continue
                got = (x, y, yaw, fp)
                break
            if got is None:
                backtracks += 1
                self.stats["backtracks"] = backtracks
                if backtracks > self.max_backtracks or idx == 0:
                    raise RuntimeError(f"layout infeasible at {req.req_id}")
                idx -= 1
                prev = order[idx]
                self.placed = [p for p in self.placed if p[0].req_id != prev.req_id]
                gens.pop(req.req_id, None)   # drop exhausted generator; prev keeps advancing
                continue
            x, y, yaw, fp = got
            self.placed.append((req, Placement(req.req_id, x, y, yaw), fp))
            idx += 1
        return [pl for _, pl, _ in self.placed]
