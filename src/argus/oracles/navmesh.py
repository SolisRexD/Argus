"""NavMeshOracle abstract interface, 2.5D / multi-floor ready (decision #7).

M3 implements indoor floors/stairs via floor_id + portals; M2 ships a single-floor
grid implementation (GridNavMesh) with robot-radius inflation, reused by M3.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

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
