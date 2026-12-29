"""Sample complete continuous lane runs. Rejections discard the entire take."""
from __future__ import annotations

import math

import numpy as np

from ..oracles.clearance import ClearanceOracle
from .sampler import ObserverPose, SampleResult, _cam_quat


def _candidates(world, frenet, spec, rng, distance):
    # Prefer active streets with facade and parked-car parallax in the view.
    landmarks = np.array([(*n.transform.t[:2], 3 if "parking" in n.tags else 1)
                          for n in world.nodes if {"building_body", "parking"} & set(n.tags)])
    options = []
    for lane in world.road_network().lanes:
        if lane.junction or lane.speed_limit_mps < spec.speed_mps:
            continue
        if spec.lane_id is not None and lane.id != spec.lane_id:
            continue
        available = frenet.length(lane.id) - distance
        if available < 0:
            continue
        starts = ([spec.start_s_m] if spec.start_s_m is not None else
                  np.linspace(0, available, max(3, 1 + math.ceil(available / 8))))
        for start in starts:
            if start > available:
                continue
            score = rng.random()
            if len(landmarks):
                end = frenet.to_cartesian(lane.id, start + distance)
                xy = np.array(frenet.to_cartesian(lane.id, start)[:2])
                forward = (np.array(end[:2]) - xy) / distance
                delta = landmarks[:, :2] - xy
                dist = np.linalg.norm(delta, axis=1)
                ahead = delta @ forward
                visible = (ahead > .5*dist) & (dist < 55.)
                score += float(np.sum(landmarks[visible, 2] * np.exp(-dist[visible] / 35.)))
            options.append((score, lane.id, float(start)))
    return sorted(options, reverse=True)


def _poses(frenet, lane, start, spec, n):
    points, arc, _ = frenet.lanes[lane]
    s = start + np.arange(n) * (spec.speed_mps / spec.fps)
    # Smooth the centreline with a fixed metric kernel. Extrapolate the end
    # tangents only for the filter, so the first and last frames keep speed.
    extended = np.vstack([points[0] - 1.5*(points[1]-points[0])/arc[1], points,
                          points[-1] + 1.5*(points[-1]-points[-2])/(arc[-1]-arc[-2])])
    knots = np.r_[-1.5, arc, arc[-1]+1.5]
    grid = s[:, None] + np.linspace(-1.5, 1.5, 13)
    kernel = np.hanning(grid.shape[1])
    xyz = np.column_stack([np.interp(grid, knots, axis) @ kernel / kernel.sum() for axis in extended.T])
    xyz[:, 2] += spec.camera_height_m
    direction = np.gradient(xyz, axis=0)
    yaw = np.unwrap(np.arctan2(direction[:, 1], direction[:, 0]))
    pitch = (np.arctan2(direction[:, 2], np.linalg.norm(direction[:, :2], axis=1))
             + math.radians(spec.pitch_deg))
    return [ObserverPose(t=p, r_quat=_cam_quat(yaw[i], pitch[i]), sensor_id=spec.sensor_id,
                         meta={"frame_kind": spec.kind, "lane": lane, "s": float(s[i]),
                               "timestamp_s": i/spec.fps}) for i, p in enumerate(xyz)]


def sample_drive(world, oracles, spec, rng, n, max_tries):
    if not 24 <= n <= 33:
        raise ValueError("trajectory_video requires 24 to 33 frames")
    sensor = next(s for s in world.sensors if s.id == spec.sensor_id)
    ctx = dict(world=world, oracles=oracles, intrinsics=sensor.intrinsics)
    frenet = oracles.frenet
    cars = ClearanceOracle(world, {"vehicle"})

    def blocked(p):
        return (p[2] < oracles.height.height_at(*p[:2]) + .2
                or cars.distance_to(*p) < .5 or oracles.clearance.distance_to(*p) < .5)

    distance = spec.speed_mps * (n-1)/spec.fps
    choices = _candidates(world, frenet, spec, rng, distance)
    for attempt, (_, lane, start) in enumerate(choices[:max_tries], 1):
        poses = _poses(frenet, lane, start, spec, n)
        xyz = np.asarray([p.t for p in poses])
        q = np.asarray([p.r_quat for p in poses])
        if (np.linalg.norm(np.diff(xyz, n=2, axis=0), axis=1).max()*spec.fps**2 > 5.
                or np.min(np.sum(q[1:]*q[:-1], axis=1)) < math.cos(math.radians(1.5))):
            continue
        if any(np.linalg.norm(np.subtract(p.t[:2], frenet.to_cartesian(lane, p.meta["s"])[:2])) > .15
               or blocked(p.t) or any(not c.check(p, ctx) for c in spec.constraints) for p in poses):
            continue
        # At high speed a shutter interval can exceed a metre.
        if any(blocked(point) for a, b in zip(xyz, xyz[1:])
               for point in np.linspace(a, b, math.ceil(np.linalg.norm(b-a)/.2)+1)[1:-1]):
            continue
        return SampleResult(poses, {"tries": attempt, "accepted": n, "lane": lane,
                                    "start_s_m": start, "distance_m": distance, "fps": spec.fps})
    raise ValueError("no uninterrupted driving lane satisfies the video spec and clearance constraints")
