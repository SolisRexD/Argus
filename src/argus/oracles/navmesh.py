"""NavMeshOracle abstract interface, 2.5D / multi-floor ready (decision #7).

M3 implements indoor floors/stairs via floor_id + portals; M2 ships a single-floor
grid implementation (GridNavMesh) with robot-radius inflation, reused by M3.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

import numpy as np

from shapely.geometry import Point


class NavMeshOracle(ABC):
    @abstractmethod
    def floors(self) -> list[str]: ...

    @abstractmethod
    def portals(self) -> list[dict]:
        """[{from_floor, to_floor, x, y, z, kind: stairs|ramp|door}]"""

    @abstractmethod
    def walkable(self, x, y, floor_id: str | None = None, z: float | None = None) -> bool: ...

    @abstractmethod
    def path(self, a, b, floor_id: str | None = None) -> list[tuple[float, float, float]] | None:
        """a/b = (x, y[, z]); returns polyline or None if unreachable."""

    @abstractmethod
    def sample_free(self, rng, region=None, floor_id: str | None = None): ...


class GridNavMesh(NavMeshOracle):
    """Fine-grid A* with robot-radius inflation over a walkable predicate."""

    def __init__(self, bounds, res, walkable_fn, floor_id="ground", inflation=0.3):
        self.minx, self.miny, self.maxx, self.maxy = bounds
        self.res = res
        self.floor_id = floor_id
        self.walkable_fn = walkable_fn
        self.inflation = inflation
        self.nx = int((self.maxx - self.minx) / res) + 1
        self.ny = int((self.maxy - self.miny) / res) + 1
        self.grid = None

    def _build(self):
        import numpy as np
        g = np.zeros((self.ny, self.nx), bool)
        for j in range(self.ny):
            for i in range(self.nx):
                x, y = self.minx + i * self.res, self.miny + j * self.res
                g[j, i] = self.walkable_fn(x, y)
        if self.inflation > 0:
            r = int(np.ceil(self.inflation / self.res))
            er = g.copy()
            for dj in range(-r, r + 1):
                for di in range(-r, r + 1):
                    if di * di + dj * dj > r * r:
                        continue
                    shifted = np.zeros_like(g)
                    ys0, ys1 = max(0, dj), min(self.ny, self.ny + dj)
                    xs0, xs1 = max(0, di), min(self.nx, self.nx + di)
                    shifted[ys0:ys1, xs0:xs1] = g[ys0 - dj:ys1 - dj, xs0 - di:xs1 - di]
                    er &= shifted
            g = er
        self.grid = g

    def floors(self):
        return [self.floor_id]

    def portals(self):
        return []

    def walkable(self, x, y, floor_id=None, z=None):
        if self.grid is None:
            self._build()
        i = int(round((x - self.minx) / self.res))
        j = int(round((y - self.miny) / self.res))
        if not (0 <= i < self.nx and 0 <= j < self.ny):
            return False
        return bool(self.grid[j, i])

    def path(self, a, b, floor_id=None):
        import heapq
        if self.grid is None:
            self._build()
        def cell(p):
            return (int(round((p[0] - self.minx) / self.res)), int(round((p[1] - self.miny) / self.res)))
        start, goal = cell(a), cell(b)
        for c in (start, goal):
            if not (0 <= c[0] < self.nx and 0 <= c[1] < self.ny) or not self.grid[c[1], c[0]]:
                return None
        open_h = [(0.0, start)]
        gscore = {start: 0.0}
        came = {}
        while open_h:
            _, cur = heapq.heappop(open_h)
            if cur == goal:
                out = []
                while cur in came:
                    out.append((self.minx + cur[0] * self.res, self.miny + cur[1] * self.res, 0.0))
                    cur = came[cur]
                out.append((self.minx + start[0] * self.res, self.miny + start[1] * self.res, 0.0))
                return out[::-1]
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                nxt = (cur[0] + dx, cur[1] + dy)
                if not (0 <= nxt[0] < self.nx and 0 <= nxt[1] < self.ny) or not self.grid[nxt[1], nxt[0]]:
                    continue
                ng = gscore[cur] + self.res * (1.4142 if dx and dy else 1.0)
                if ng < gscore.get(nxt, 1e18):
                    gscore[nxt] = ng
                    came[nxt] = cur
                    dx, dy = abs(nxt[0] - goal[0]), abs(nxt[1] - goal[1])
                    h = (max(dx, dy) + 0.41421356 * min(dx, dy)) * self.res  # octile
                    heapq.heappush(open_h, (ng + h, nxt))
        return None

    def sample_free(self, rng, region=None, floor_id=None):
        if self.grid is None:
            self._build()
        import numpy as np
        ys, xs = np.nonzero(self.grid)
        if len(xs) == 0:
            raise ValueError("no walkable cell")
        for _ in range(200):
            k = rng.randrange(len(xs))
            x, y = self.minx + xs[k] * self.res, self.miny + ys[k] * self.res
            if region is None or region.contains(Point(x, y)):
                return x, y, 0.0
        raise ValueError("sample_free exhausted")

class MultiFloorGridNavMesh(NavMeshOracle):
    """2.5D fine-grid navmesh: per-floor grids + portal graph edges (stairs/doors),
    octile A*, local dirty-region refresh (tile-inspired). M3b."""

    def __init__(self, floors: dict, portals: list, res: float = 0.12, inflation: float = 0.30):
        self.res = res
        self.inflation = inflation
        self._portals = list(portals)
        self._floors = {}
        for fid, f in floors.items():
            minx, miny, maxx, maxy = f["bounds"]
            nx = int((maxx - minx) / res) + 1
            ny = int((maxy - miny) / res) + 1
            raw = np.zeros((ny, nx), bool)
            for j in range(ny):
                for i in range(nx):
                    raw[j, i] = bool(f["walkable_fn"](minx + i * res, miny + j * res))
            self._floors[fid] = {"bounds": f["bounds"], "z": f["z"], "nx": nx, "ny": ny,
                                "raw": raw, "grid": self._erode(raw)}
        self._portal_cells = []
        for p in self._portals:
            ca = self._cell(p["from_floor"], p["x"], p["y"])
            cb = self._cell(p["to_floor"], p["x"], p["y"])
            # stair landings are connection points: force walkable at both ends
            rad = int(np.ceil(0.35 / self.res))
            for fid, c in ((p["from_floor"], ca), (p["to_floor"], cb)):
                f = self._floors[fid]
                i, j = c
                for dj in range(-rad, rad + 1):
                    for di in range(-rad, rad + 1):
                        if di * di + dj * dj > rad * rad:
                            continue
                        ii, jj = i + di, j + dj
                        if 0 <= ii < f["nx"] and 0 <= jj < f["ny"]:
                            f["raw"][jj, ii] = True
                            f["grid"][jj, ii] = True
            self._portal_cells.append((p, ca, cb))

    def _erode(self, raw, region=None):
        r = int(np.ceil(self.inflation / self.res))
        ny, nx = raw.shape
        out = raw.copy()
        js = range(ny) if region is None else range(max(0, region[1]), min(ny, region[3] + 1))
        is_ = range(nx) if region is None else range(max(0, region[0]), min(nx, region[2] + 1))
        for j in js:
            for i in is_:
                ok = True
                for dj in range(-r, r + 1):
                    for di in range(-r, r + 1):
                        if di * di + dj * dj > r * r:
                            continue
                        jj, ii = j + dj, i + di
                        if not (0 <= jj < ny and 0 <= ii < nx) or not raw[jj, ii]:
                            ok = False
                            break
                    if not ok:
                        break
                out[j, i] = ok
        return out

    def _cell(self, fid, x, y):
        f = self._floors[fid]
        minx, miny, _, _ = f["bounds"]
        return (int(round((x - minx) / self.res)), int(round((y - miny) / self.res)))

    def _xy(self, fid, cell):
        f = self._floors[fid]
        minx, miny, _, _ = f["bounds"]
        return (minx + cell[0] * self.res, miny + cell[1] * self.res)

    def floors(self):
        return list(self._floors)

    def portals(self):
        return [dict(p) for p in self._portals]

    def walkable(self, x, y, floor_id=None, z=None):
        fid = floor_id or next(iter(self._floors))
        if z is not None and floor_id is None:
            fid = min(self._floors, key=lambda k: abs(self._floors[k]["z"] - z))
        f = self._floors[fid]
        i, j = self._cell(fid, x, y)
        if not (0 <= i < f["nx"] and 0 <= j < f["ny"]):
            return False
        return bool(f["grid"][j, i])

    def sample_free(self, rng, region=None, floor_id=None):
        fid = floor_id or rng.choice(self._floors())
        f = self._floors[fid]
        ys, xs = np.nonzero(f["grid"])
        if len(xs) == 0:
            raise ValueError(f"no walkable cell on {fid}")
        for _ in range(300):
            k = rng.randrange(len(xs))
            x, y = self._xy(fid, (xs[k], ys[k]))
            if region is None or region.contains(Point(x, y)):
                return (x, y, f["z"])
        raise ValueError("sample_free exhausted")

    def invalidate_region(self, floor_id, bbox, walkable_fn=None):
        """Local dirty-region refresh: recompute raw cells in bbox (+inflation halo)
        and re-erode only the affected window."""
        f = self._floors[floor_id]
        minx, miny, _, _ = f["bounds"]
        r = int(np.ceil(self.inflation / self.res))
        i0 = int((bbox[0] - minx) / self.res) - r
        j0 = int((bbox[1] - miny) / self.res) - r
        i1 = int((bbox[2] - minx) / self.res) + r
        j1 = int((bbox[3] - miny) / self.res) + r
        i0, j0 = max(0, i0), max(0, j0)
        i1, j1 = min(f["nx"] - 1, i1), min(f["ny"] - 1, j1)
        fn = walkable_fn or f.get("walkable_fn")
        for j in range(j0, j1 + 1):
            for i in range(i0, i1 + 1):
                x, y = self._xy(floor_id, (i, j))
                f["raw"][j, i] = bool(fn(x, y)) if fn else f["raw"][j, i]
        f["grid"] = self._erode(f["raw"], region=(i0 + r, j0 + r, i1 - r, j1 - r))

    def path(self, a, b, floor_id=None):
        import heapq
        fa = floor_id or min(self._floors, key=lambda k: abs(self._floors[k]["z"] - (a[2] if len(a) > 2 else 0)))
        fb = floor_id or min(self._floors, key=lambda k: abs(self._floors[k]["z"] - (b[2] if len(b) > 2 else 0)))
        start = (fa, *self._cell(fa, a[0], a[1]))
        goal = (fb, *self._cell(fb, b[0], b[1]))
        for nd in (start, goal):
            f = self._floors[nd[0]]
            if not (0 <= nd[1] < f["nx"] and 0 <= nd[2] < f["ny"]) or not f["grid"][nd[2], nd[1]]:
                return None
        portal_adj = {}
        for p, ca, cb in self._portal_cells:
            portal_adj.setdefault((p["from_floor"], *ca), []).append((p["to_floor"], *cb))
            portal_adj.setdefault((p["to_floor"], *cb), []).append((p["from_floor"], *ca))
        open_h = [(0.0, start)]
        g = {start: 0.0}
        came = {}
        while open_h:
            _, cur = heapq.heappop(open_h)
            if cur == goal:
                out = []
                while cur in came:
                    fid, i, j = cur
                    x, y = self._xy(fid, (i, j))
                    out.append((x, y, self._floors[fid]["z"]))
                    cur = came[cur]
                fid, i, j = start
                x, y = self._xy(fid, (i, j))
                out.append((x, y, self._floors[fid]["z"]))
                return out[::-1]
            fid, i, j = cur
            f = self._floors[fid]
            neigh = []
            for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                ni, nj = i + di, j + dj
                if 0 <= ni < f["nx"] and 0 <= nj < f["ny"] and f["grid"][nj, ni]:
                    neigh.append(((fid, ni, nj), self.res * (1.41421356 if di and dj else 1.0)))
            for nxt in portal_adj.get(cur, []):
                nf = self._floors[nxt[0]]
                if 0 <= nxt[1] < nf["nx"] and 0 <= nxt[2] < nf["ny"] and nf["grid"][nxt[2], nxt[1]]:
                    neigh.append((nxt, abs(nf["z"] - f["z"]) + 0.5))
            for nxt, cost in neigh:
                ng = g[cur] + cost
                if ng < g.get(nxt, 1e18):
                    g[nxt] = ng
                    came[nxt] = cur
                    nf = self._floors[nxt[0]]
                    dx = abs(nxt[1] - goal[1]) * self.res
                    dy = abs(nxt[2] - goal[2]) * self.res
                    h = max(dx, dy) + 0.41421356 * min(dx, dy) + abs(nf["z"] - self._floors[goal[0]]["z"])
                    heapq.heappush(open_h, (ng + h, nxt))
        return None
