"""ObserverSampler: deterministic rejection sampling with Oracle prefiltering.
Invalid poses (penetration / wall-hugging / insufficient target coverage) never
reach the render engine; rejection stats are reported for QA."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from pydantic import BaseModel, ConfigDict
from shapely.geometry import Point, Polygon

from ..pcg.seeds import SeedStream
from ..utils import quat_from_yaw, quat_mul, quat_to_matrix
from .constraints import Visibility
from .specs import AerialSpec, RobotTaskSpec, StreetViewSpec, TrajectoryVideoSpec


class ObserverPose(BaseModel):
    model_config = ConfigDict(extra="forbid")
    t: tuple[float, float, float]
    r_quat: tuple[float, float, float, float]
    sensor_id: str
    meta: dict = {}


@dataclass
class SampleResult:
    poses: list[ObserverPose]
    stats: dict = field(default_factory=dict)


def _cam_quat(yaw: float, pitch: float):
    qy = quat_from_yaw(yaw)
    qp = np.array([math.cos(pitch / 2), 0.0, -math.sin(pitch / 2), 0.0])  # R_y(-pitch): dir_z = sin(pitch)
    return tuple(quat_mul(qy, qp))


class ObserverSampler:
    def __init__(self, world, oracles):
        self.world = world
        self.oracles = oracles

    def _intrinsics(self, sensor_id):
        s = next((s for s in self.world.sensors if s.id == sensor_id), None)
        return s.intrinsics if s else None

    def _candidates_street(self, spec: StreetViewSpec, rng):
        fr = self.oracles.frenet
        lanes = spec.lane_ids or list(fr.lanes)
        while True:
            lid = rng.choice(lanes)
            s = rng.uniform(*spec.s_range) * fr.length(lid)
            w = fr.lanes[lid][2]
            d = rng.uniform(-spec.lateral_frac * w / 2, spec.lateral_frac * w / 2)
            x, y, z = fr.to_cartesian(lid, s, d)
            pts, cum, _ = fr.lanes[lid]
            i = min(int(np.searchsorted(cum, s, side="right") - 1), len(pts) - 2)
            tan = pts[i + 1, :2] - pts[i, :2]
            yaw = math.atan2(tan[1], tan[0]) + math.radians(rng.uniform(-spec.yaw_jitter_deg, spec.yaw_jitter_deg))
            pitch = math.radians(rng.uniform(*spec.pitch_deg))
            agl = rng.uniform(*spec.height_agl)
            t = (x, y, self.oracles.height.height_at(x, y) + agl)
            yield ObserverPose(t=t, r_quat=_cam_quat(yaw, pitch), sensor_id=spec.sensor_id,
                               meta={"lane": lid, "s": round(s, 3), "d": round(d, 3)})

    def _candidates_aerial(self, spec: AerialSpec, rng):
        intr = self._intrinsics(spec.sensor_id)
        of, os_ = spec.overlaps()
        alt = spec.gsd_m * intr.fx                      # GSD = alt / fx_px
        foot_w = spec.gsd_m * intr.width
        foot_h = spec.gsd_m * intr.height
        dx, dy = foot_w * (1 - os_), foot_h * (1 - of)
        if spec.region:
            poly = Polygon(spec.region)
        else:
            xs, ys = [], []
            from ..ir.geometry import node_footprint
            for n in self.world.nodes:
                fp = node_footprint(self.world, n)
                if fp is not None and not fp.is_empty:
                    xs += list(fp.exterior.coords.xy[0]); ys += list(fp.exterior.coords.xy[1])
            poly = Polygon([(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))])
        minx, miny, maxx, maxy = poly.bounds
        # inset by half footprint so every frame is fully inside the world
        minx += foot_w / 2; maxx -= foot_w / 2
        miny += foot_h / 2; maxy -= foot_h / 2
        # roof clearance over whole region
        from ..ir.geometry import node_z_range
        roof = max((node_z_range(self.world, n)[1] for n in self.world.nodes
                    if n.geometry is not None and node_z_range(self.world, n) is not None), default=0.0)
        grid = [(x, y) for y in np.arange(miny, maxy + dy / 2, dy)
                for x in np.arange(minx, maxx + dx / 2, dx)]
        rng.shuffle(grid)
        for x, y in grid:
            if not poly.covers(Point(x, y)):
                continue
            z = max(self.oracles.height.height_at(x, y) + alt, roof + spec.roof_margin_m)
            pitch = math.radians(spec.pitch_deg)
            yield ObserverPose(t=(float(x), float(y), float(z)),
                               r_quat=_cam_quat(math.radians(90.0), pitch),
                               sensor_id=spec.sensor_id,
                               meta={"gsd_m": spec.gsd_m, "alt_agl": round(z - self.oracles.height.height_at(x, y), 2),
                                     "overlap": [of, os_]})

    def _candidates_robot(self, spec: RobotTaskSpec, rng):
        from ..oracles.navmesh import GridNavMesh
        hf = self.oracles.height
        bounds = (hf.xmin, hf.ymin, hf.xmin + hf.h.shape[1] * hf.dx, hf.ymin + hf.h.shape[0] * hf.dy)
        nav = GridNavMesh(bounds, 0.5, lambda x, y: (
            hf.slope_deg(x, y) <= spec.slope_max_deg()
            and self.oracles.clearance.distance_to(x, y, hf.height_at(x, y) + 0.5) >= spec.robot_radius_m),
            inflation=spec.robot_radius_m)
        while True:
            a = nav.sample_free(rng)
            b = nav.sample_free(rng)
            raw_path = nav.path(a, b)
            if raw_path is None:
                continue
            path = [(float(p[0]), float(p[1]), hf.height_at(p[0], p[1])) for p in raw_path]
            L = float(sum(np.linalg.norm(np.array(path[i + 1]) - np.array(path[i])) for i in range(len(path) - 1)))
            if not spec.min_path_m <= L <= spec.max_path_m:
                continue
            yield ObserverPose(t=path[0], r_quat=(1, 0, 0, 0), sensor_id=spec.sensor_id,
                               meta={"goal": list(path[-1]), "path_len_m": round(L, 2), "level": spec.level,
                                     "path": [list(p) for p in path]})

    def sample(self, spec, stream: SeedStream, n: int, max_tries: int = 6000) -> SampleResult:
        rng = stream.rng()
        if isinstance(spec, TrajectoryVideoSpec):
            from .trajectory import sample_drive
            return sample_drive(self.world, self.oracles, spec, rng, n, max_tries)
        gen = {"streetview": self._candidates_street, "aerial": self._candidates_aerial,
               "robot_task": self._candidates_robot}[spec.kind](spec, rng)
        ctx = {"world": self.world, "oracles": self.oracles, "intrinsics": self._intrinsics(spec.sensor_id)}
        constraints = list(spec.constraints)
        if isinstance(spec, StreetViewSpec):
            constraints += [Visibility(**t) for t in spec.targets]
        poses, rejects, tries = [], {}, 0
        for pose in gen:
            tries += 1
            if tries > max_tries:
                break
            bad = None
            for c in constraints:
                if not c.check(pose, ctx):
                    bad = c.kind
                    break
            if bad:
                rejects[bad] = rejects.get(bad, 0) + 1
                continue
            poses.append(pose)
            if len(poses) >= n:
                break
        return SampleResult(poses, {"tries": tries, "accepted": len(poses), "rejected_by_constraint": rejects})
