"""OVON episode sampling (M3b): 3D-DOM target crawl + 2.5D navmesh geodesic start
sampling + BVH (near-plane clipped) visibility-checked goal viewpoints.
Consumes M3a kernel; outputs ovon_episodes.json + capture-kit plan.
"""
from __future__ import annotations

import math

import numpy as np

from ..ir.query import select
from ..pcg.seeds import SeedStream
from ..utils import quat_from_yaw, quat_mul
from .sampler import ObserverPose, _cam_quat
from .specs import ObserverSpec


class OVONEpisodeSpec(ObserverSpec):
    kind: str = "ovon"
    target_vocab: list[str] = ["lamp", "clock"]
    min_geo_m: float = 3.0
    max_geo_m: float = 30.0
    min_pixel_fraction: float = 0.01
    view_height: tuple[float, float] = (1.4, 1.7)
    view_radius: tuple[float, float] = (1.2, 2.6)
    n_episodes: int = 4
    cross_floor: bool = False


def _path_len(path):
    return float(sum(math.dist(path[i], path[i + 1]) for i in range(len(path) - 1)))


def sample_ovon(world, oracles, spec: OVONEpisodeSpec, stream: SeedStream, n: int | None = None,
                cross_floor: bool = False):
    rng = stream.rng()
    nav = oracles.navmesh
    targets = []
    for vocab in spec.target_vocab:
        targets += [t for t in select(world, open_vocab=vocab)
                    if t.geometry is not None and t.semantic is not None]
    if not targets:
        raise ValueError("no open-vocab targets in world")
    intr = next(s for s in world.sensors if s.id == spec.sensor_id).intrinsics if world.sensors else None
    if intr is None:
        from ..ir.core import CameraIntrinsics
        intr = CameraIntrinsics(width=1920, height=1080, fx=960, fy=960, cx=960, cy=540)
    episodes, poses, stats = [], [], {"tries": 0, "rejected": {}}
    want = n or spec.n_episodes
    tries = 0
    while len(episodes) < want and tries < 4000:
        tries += 1
        tgt = rng.choice(targets)
        tpos, _ = world.world_pose(tgt)
        floor = min(nav.floors(), key=lambda f: abs(nav._floors[f]["z"] - tpos[2]))
        fz = nav._floors[floor]["z"]
        start_floor = rng.choice(nav.floors()) if (cross_floor or spec.cross_floor) else floor
        start = nav.sample_free(rng, floor_id=start_floor)
        ang = rng.uniform(0, 2 * math.pi)
        rad = rng.uniform(*spec.view_radius)
        vx, vy = tpos[0] + math.cos(ang) * rad, tpos[1] + math.sin(ang) * rad
        vz = fz + rng.uniform(*spec.view_height)
        if not nav.walkable(vx, vy, floor_id=floor):
            stats["rejected"]["viewpoint_blocked"] = stats["rejected"].get("viewpoint_blocked", 0) + 1
            continue
        if oracles.clearance.distance_to(vx, vy, vz) < 0.3:
            stats["rejected"]["clearance"] = stats["rejected"].get("clearance", 0) + 1
            continue
        yaw = math.atan2(tpos[1] - vy, tpos[0] - vx)
        pitch = math.radians(-8.0)
        pose = ObserverPose(t=(vx, vy, vz), r_quat=_cam_quat(yaw, pitch), sensor_id=spec.sensor_id,
                            meta={"target_instance": tgt.semantic.instance_id})
        frac = oracles.ray.pixel_fraction(tgt, pose.t, pose.r_quat, intr)
        if frac < spec.min_pixel_fraction:
            stats["rejected"]["visibility"] = stats["rejected"].get("visibility", 0) + 1
            continue
        d = np.array(tpos) - np.array(pose.t)
        dist = float(np.linalg.norm(d))
        h = oracles.ray.raycast(pose.t, d / dist)
        if h is not None and h.node_id != tgt.id and h.distance < dist - 1e-3:
            stats["rejected"]["occluded"] = stats["rejected"].get("occluded", 0) + 1
            continue
        path = nav.path(start, (vx, vy, vz))
        if path is None:
            stats["rejected"]["unreachable"] = stats["rejected"].get("unreachable", 0) + 1
            continue
        geo = _path_len(path)
        if not spec.min_geo_m <= geo <= spec.max_geo_m:
            stats["rejected"]["geodesic_range"] = stats["rejected"].get("geodesic_range", 0) + 1
            continue
        pose.meta.update({"visibility": {tgt.semantic.cls: round(frac, 5)},
                          "target_class": tgt.semantic.cls, "open_vocab": tgt.semantic.open_vocab})
        episodes.append({"task_id": f"ovon_{len(episodes)}", "target_instance": tgt.semantic.instance_id,
                         "target_class": tgt.semantic.cls, "open_vocab": tgt.semantic.open_vocab,
                         "start": list(start), "start_floor": start_floor, "goal_floor": floor,
                         "goal_viewpoint": [vx, vy, vz],
                         "geodesic_m": round(geo, 3), "path": [list(q) for q in path]})
        poses.append(pose)
    stats["tries"] = tries
    stats["accepted"] = len(episodes)
    return episodes, poses, stats
