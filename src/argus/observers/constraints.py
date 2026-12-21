"""Declarative spatial constraints (RFC-0002 §4, decision #4): pure Python objects,
JSON-serializable via pydantic schema; no Scenic runtime dependency."""
from __future__ import annotations

from typing import Annotated, Literal, Union

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import Point, Polygon

from ..utils import quat_to_matrix


class Constraint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str

    def check(self, pose, ctx) -> bool:
        raise NotImplementedError


class Region(Constraint):
    kind: Literal["region"] = "region"
    polygon: list[tuple[float, float]]

    def check(self, pose, ctx):
        return Polygon(self.polygon).covers(Point(pose.t[0], pose.t[1]))


class Clearance(Constraint):
    kind: Literal["clearance"] = "clearance"
    min_m: float = 0.5

    def check(self, pose, ctx):
        return ctx["oracles"].clearance.distance_to(pose.t[0], pose.t[1], pose.t[2]) >= self.min_m


class HeightAGL(Constraint):
    kind: Literal["height_agl"] = "height_agl"
    min_m: float
    max_m: float

    def check(self, pose, ctx):
        agl = pose.t[2] - ctx["oracles"].height.height_at(pose.t[0], pose.t[1])
        return self.min_m <= agl <= self.max_m


class Orientation(Constraint):
    kind: Literal["orientation"] = "orientation"
    pitch_deg: tuple[float, float] = (-90.0, 90.0)
    yaw_deg: tuple[float, float] | None = None

    def check(self, pose, ctx):
        d = quat_to_matrix(pose.r_quat) @ np.array([1.0, 0, 0])
        pitch = float(np.degrees(np.arctan2(d[2], np.hypot(d[0], d[1]))))
        if not self.pitch_deg[0] <= pitch <= self.pitch_deg[1]:
            return False
        if self.yaw_deg is not None:
            yaw = float(np.degrees(np.arctan2(d[1], d[0]))) % 360
            lo, hi = self.yaw_deg
            ok = (lo <= yaw <= hi) if lo <= hi else (yaw >= lo or yaw <= hi)
            if not ok:
                return False
        return True


class DistanceTo(Constraint):
    kind: Literal["distance_to"] = "distance_to"
    target_class: str | None = None
    node_id: str | None = None
    min_m: float = 0.0
    max_m: float = 1e9

    def check(self, pose, ctx):
        from ..ir.geometry import node_footprint
        world = ctx["world"]
        pt = Point(pose.t[0], pose.t[1])
        best = 1e18
        for n in world.nodes:
            if self.node_id is not None and n.id != self.node_id:
                continue
            if self.target_class is not None and (n.semantic is None or n.semantic.cls != self.target_class):
                continue
            fp = node_footprint(world, n)
            if fp is not None and not fp.is_empty:
                best = min(best, fp.distance(pt))
        return self.min_m <= best <= self.max_m


class Visibility(Constraint):
    kind: Literal["visibility"] = "visibility"
    target_class: str
    min_pixel_fraction: float = 0.02

    def check(self, pose, ctx):
        world, oracles = ctx["world"], ctx["oracles"]
        intr = ctx["intrinsics"]
        best = 0.0
        for n in world.nodes:
            if n.semantic is None or n.semantic.cls != self.target_class:
                continue
            frac = oracles.ray.pixel_fraction(n, pose.t, pose.r_quat, intr)
            if frac <= 0:
                continue
            from ..ir.geometry import node_footprint, node_z_range
            zr = node_z_range(world, n)
            fp = node_footprint(world, n)
            c = fp.centroid
            target = (c.x, c.y, (zr[0] + zr[1]) / 2)
            d = np.array(target) - np.array(pose.t)
            dist = float(np.linalg.norm(d))
            h = oracles.ray.raycast(pose.t, d / dist)
            # a hit on the target itself is NOT occlusion (target point is inside it)
            if h is None or h.node_id == n.id or h.distance >= dist - 1e-3:
                best = max(best, frac)
        pose.meta.setdefault("visibility", {})[self.target_class] = round(best, 5)
        return best >= self.min_pixel_fraction


class NotOccluded(Constraint):
    kind: Literal["not_occluded"] = "not_occluded"
    node_id: str

    def check(self, pose, ctx):
        from ..ir.geometry import node_footprint, node_z_range
        n = ctx["world"].node(self.node_id)
        fp, zr = node_footprint(ctx["world"], n), node_z_range(ctx["world"], n)
        c = fp.centroid
        target = np.array([c.x, c.y, (zr[0] + zr[1]) / 2])
        d = target - np.array(pose.t)
        dist = float(np.linalg.norm(d))
        h = ctx["oracles"].ray.raycast(pose.t, d / dist)
        return h is None or h.node_id == self.node_id or h.distance >= dist - 1e-3


class SurfaceSlope(Constraint):
    kind: Literal["surface_slope"] = "surface_slope"
    max_deg: float

    def check(self, pose, ctx):
        return ctx["oracles"].height.slope_deg(pose.t[0], pose.t[1]) <= self.max_deg


ConstraintUnion = Annotated[
    Union[Region, Clearance, HeightAGL, Orientation, DistanceTo, Visibility, NotOccluded, SurfaceSlope],
    Field(discriminator="kind"),
]


def constraint_schema() -> dict:
    from pydantic import TypeAdapter
    return TypeAdapter(ConstraintUnion).json_schema()
