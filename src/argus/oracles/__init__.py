"""Oracle aggregate entry: one geometric truth source for samplers, validators, QA."""
from __future__ import annotations

from .bvh import AnalyticBackend, BVHRaycastOracle, Hit, RayBackend
from .clearance import ClearanceOracle
from .frenet import RoadFrenetOracle
from .heightfield import HeightFieldOracle
from .navmesh import GridNavMesh, MultiFloorGridNavMesh, NavMeshOracle


class Oracles:
    def __init__(self, world, world_dir):
        self.world = world
        self.world_dir = world_dir
        self._height = None
        self._ray = None
        self._clear = None
        self._frenet = None
        self._navmesh = None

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

    @property
    def navmesh(self):
        """Lazy 2.5D navmesh for indoor worlds (M3b); GridNavMesh for terrain."""
        if self._navmesh is None:
            if "indoor_layout" in self.world.extensions:
                from shapely.geometry import Point, Polygon
                from shapely.strtree import STRtree
                from ..ir.geometry import node_footprint, node_z_range
                il = self.world.extensions["indoor_layout"]
                blockers = []
                for n in self.world.nodes:
                    if n.semantic is None or n.semantic.cls not in ("wall", "table", "chair", "sofa",
                            "bed", "cabinet", "shelf", "appliance", "prop", "lamp"):
                        continue
                    fp = node_footprint(self.world, n)
                    zr = node_z_range(self.world, n)
                    if fp is not None and not fp.is_empty and zr is not None:
                        blockers.append((fp, zr))
                tree = STRtree([b[0] for b in blockers]) if blockers else None
                floors = {}
                for st in il["storeys"]:
                    rooms = [r for r in il["rooms"] if r["floor_id"] == st["storey_id"]]
                    xs = [p[0] for r in rooms for p in r["polygon"]]
                    ys = [p[1] for r in rooms for p in r["polygon"]]
                    bounds = (min(xs), min(ys), max(xs), max(ys))
                    z = st["z_floor"]
                    def fn(x, y, z=z, tree=tree, blockers=blockers):
                        pt = Point(x, y)
                        if tree is None:
                            return True
                        for i in tree.query(pt):
                            fp, zr = blockers[i]
                            if zr[0] <= z + 0.3 <= zr[1] and fp.contains(pt):
                                return False
                        return True
                    floors[st["storey_id"]] = {"bounds": bounds, "z": z, "walkable_fn": fn}
                self._navmesh = MultiFloorGridNavMesh(floors, il["portals"])
            else:
                hf = self.height
                bounds = (hf.xmin, hf.ymin, hf.xmin + hf.h.shape[1] * hf.dx,
                          hf.ymin + hf.h.shape[0] * hf.dy)
                self._navmesh = GridNavMesh(bounds, 0.5, lambda x, y: (
                    hf.slope_deg(x, y) <= 30 and self.clearance.distance_to(x, y, 0.5) >= 0.35),
                    inflation=0.35)
        return self._navmesh
