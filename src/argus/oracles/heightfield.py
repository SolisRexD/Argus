"""HeightFieldOracle: millimetre-consistent elevation/normal/slope/roughness queries."""
from __future__ import annotations

import numpy as np

from ..ir.geometry import heightfield_grid, sample_heightfield


class HeightFieldOracle:
    def __init__(self, world, world_dir):
        node = next(n for n in world.nodes
                    if n.geometry is not None and n.geometry.kind == "heightfield")
        self.node = node
        self.h, self.xmin, self.ymin, self.dx, self.dy = heightfield_grid(world, node, world_dir)
        self._gy, self._gx = np.gradient(self.h, self.dy, self.dx)

    def height_at(self, x: float, y: float) -> float:
        return float(sample_heightfield(self.h, self.xmin, self.ymin, self.dx, self.dy,
                                        np.array([x]), np.array([y]))[0])

    def _grad(self, x, y):
        fx = np.clip((x - self.xmin) / self.dx, 0, self.h.shape[1] - 1 - 1e-9)
        fy = np.clip((y - self.ymin) / self.dy, 0, self.h.shape[0] - 1 - 1e-9)
        x0, y0 = int(fx), int(fy)
        tx, ty = fx - x0, fy - y0
        gx = (self._gx[y0, x0] * (1 - tx) + self._gx[y0, x0 + 1] * tx) * (1 - ty) + \
             (self._gx[y0 + 1, x0] * (1 - tx) + self._gx[y0 + 1, x0 + 1] * tx) * ty
        gy = (self._gy[y0, x0] * (1 - tx) + self._gy[y0, x0 + 1] * tx) * (1 - ty) + \
             (self._gy[y0 + 1, x0] * (1 - tx) + self._gy[y0 + 1, x0 + 1] * tx) * ty
        return float(gx), float(gy)

    def normal_at(self, x, y):
        gx, gy = self._grad(x, y)
        n = np.array([-gx, -gy, 1.0])
        return n / np.linalg.norm(n)

    def slope_deg(self, x, y) -> float:
        gx, gy = self._grad(x, y)
        return float(np.degrees(np.arctan(np.hypot(gx, gy))))

    def roughness(self, x, y, win: float = 1.0) -> float:
        """Std of height residual after removing local plane (metres)."""
        r = int(max(1, round(win / self.dx)))
        cx = int(round((x - self.xmin) / self.dx)); cy = int(round((y - self.ymin) / self.dy))
        y0, y1 = max(0, cy - r), min(self.h.shape[0], cy + r + 1)
        x0, x1 = max(0, cx - r), min(self.h.shape[1], cx + r + 1)
        patch = self.h[y0:y1, x0:x1]
        yy, xx = np.mgrid[0:patch.shape[0], 0:patch.shape[1]]
        A = np.column_stack([xx.ravel(), yy.ravel(), np.ones(patch.size)])
        coef, *_ = np.linalg.lstsq(A, patch.ravel(), rcond=None)
        return float(np.std(patch.ravel() - A @ coef))
