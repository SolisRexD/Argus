"""Oracle aggregate entry: one geometric truth source for samplers, validators, QA."""
from __future__ import annotations

from .bvh import AnalyticBackend, BVHRaycastOracle, Hit, RayBackend
from .clearance import ClearanceOracle
from .frenet import RoadFrenetOracle
from .heightfield import HeightFieldOracle
from .navmesh import GridNavMesh, NavMeshOracle


class Oracles:
    def __init__(self, world, world_dir):
        self.world = world
        self.world_dir = world_dir
        self._height = None
        self._ray = None
        self._clear = None
        self._frenet = None

    @property
    def height(self) -> HeightFieldOracle:
        if self._height is None:
            self._height = HeightFieldOracle(self.world, self.world_dir)
        return self._height

    @property
    def ray(self) -> BVHRaycastOracle:
        if self._ray is None:
            self._ray = BVHRaycastOracle(self.world)
            if self._height is not None or any(
                    n.geometry is not None and n.geometry.kind == "heightfield" for n in self.world.nodes):
                hf = self.height
                self._ray.backend.add_bounds(hf.node, (hf.xmin, hf.ymin, float(hf.h.min())),
                                             (hf.xmin + hf.h.shape[1] * hf.dx, hf.ymin + hf.h.shape[0] * hf.dy, float(hf.h.max())))
        return self._ray

    @property
    def clearance(self) -> ClearanceOracle:
        if self._clear is None:
            self._clear = ClearanceOracle(self.world)
        return self._clear

    @property
    def frenet(self) -> RoadFrenetOracle:
        if self._frenet is None:
            self._frenet = RoadFrenetOracle(self.world)
        return self._frenet
