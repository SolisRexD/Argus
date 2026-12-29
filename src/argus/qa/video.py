"""Independent checks on published trajectories, controls and frame clocks."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..observers.episode import CONTROL_STREAMS
from ..oracles.clearance import ClearanceOracle
from ..utils import quat_to_matrix, sha256_file
from ..validators import Finding


def gate_video_continuity(world, oracles, episode_dir, meta, frames):
    """Check one directed-lane take against the actual lane and saved rasters."""
    code = "gate_video_continuity"
    errors = []
    stats = {"frames": len(frames)}

    def report():
        stats["violations"] = len(errors)
        return [Finding(code, "error" if errors else "info", ", ".join(errors[:6])
                        if errors else "continuous lane trajectory with six synchronized rasters",
                        stats)], stats

    video = meta.get("video", {})
    fps = video.get("fps", 0)
    if (video.get("kind") != "trajectory_video" or not 24 <= len(frames) <= 33
            or video.get("frame_count") != len(frames) or meta.get("frame_count") != len(frames)
            or not isinstance(fps, int) or not 12 <= fps <= 15):
        errors.append("missing or invalid video spec, rate or frame count")
        return report()
    lane_id = frames[0].get("meta", {}).get("lane")
    lane = next((l for l in world.road_network().lanes if l.id == lane_id), None)
    if lane is None or lane.junction or video.get("lane_id") not in (None, lane_id):
        errors.append("unknown or ineligible driving lane")
        return report()
    try:
        speed = float(video["speed_mps"])
        height = float(video["camera_height_m"])
        xyz = np.array([fr["t"] for fr in frames], float)
        q = np.array([fr["r_quat"] for fr in frames], float)
        s = np.array([fr["meta"]["s"] for fr in frames], float)
        times = np.array([fr["timestamp_s"] for fr in frames], float)
    except (KeyError, ValueError, TypeError):
        errors.append("invalid camera pose, timestamp or lane station")
        return report()
    if (xyz.shape != (len(frames), 3) or q.shape != (len(frames), 4)
            or not all(np.isfinite(a).all() for a in (q, xyz, times, s))
            or not np.allclose(np.linalg.norm(q, axis=1), 1., atol=1e-5)
            or not 1 <= speed <= min(15, lane.speed_limit_mps) or not 1 <= height <= 3):
        errors.append("invalid pose, mounting height or lane speed")
        return report()
    if not np.allclose(times, np.arange(len(frames))/fps, rtol=0, atol=1e-6):
        errors.append("non-uniform frame clock")
    if (s[0] < 0 or s[-1] > oracles.frenet.length(lane_id)+1e-6
            or not np.allclose(np.diff(s), speed/fps, atol=1e-5)
            or (video.get("start_s_m") is not None and abs(video["start_s_m"]-s[0]) > 1e-5)):
        errors.append("lane stations violate the requested run")
    centers = np.array([oracles.frenet.to_cartesian(lane_id, v) for v in s])
    lateral = np.linalg.norm(xyz[:, :2]-centers[:, :2], axis=1)
    if lateral.max() > .15 or np.max(abs(xyz[:, 2]-centers[:, 2]-height)) > .1:
        errors.append("camera left the lane or mounting height")
    motion = np.diff(xyz, axis=0)
    steps = np.linalg.norm(motion, axis=1)
    angle = 2*np.degrees(np.arccos(np.clip(abs(np.sum(q[1:]*q[:-1], axis=1)), 0, 1)))
    accel = np.linalg.norm(np.diff(motion, axis=0), axis=1)*fps**2
    forward = np.array([quat_to_matrix(r)[:, 0] for r in q])
    delta = np.gradient(xyz, axis=0)
    looking_ahead = np.sum(forward*delta, axis=1)/np.maximum(1e-8, np.linalg.norm(delta, axis=1))
    if (np.max(np.abs(steps*fps-speed)) > .1*speed or angle.max() > 3.
            or accel.max() > 5. or looking_ahead.min() < np.cos(np.radians(25))):
        errors.append("pose jump, stall or camera pointing away from travel")
    # Also sample between shutter times. Narrow objects can lie between frames.
    cars = ClearanceOracle(world, {"vehicle"})
    clearance = []
    for step, p, diff in zip(steps, xyz, motion):
        for t in np.linspace(0., 1., max(2, int(np.ceil(step/.2))+1)):
            x, y, z = p+t*diff
            clearance.append(min(oracles.clearance.distance_to(x, y, z),
                                 cars.distance_to(x, y, z), z-oracles.height.height_at(x, y)))
    if min(clearance) < .2:
        errors.append("camera path intersects geometry or terrain")
    rgb_digests = set()
    for i, frame in enumerate(frames):
        context = frame.get("meta", {})
        if (frame.get("frame_idx") != i or frame.get("sensor_id") != video.get("sensor_id")
                or context.get("lane") != lane_id or context.get("timestamp_s") != times[i]):
            errors.append(f"frame {i}: inconsistent camera, lane or timestamp")
        for key in CONTROL_STREAMS:
            ext = "exr" if key in ("depth", "normal") else "png"
            expected = f"{key}/frame_{i:04d}.{ext}"
            file = Path(episode_dir)/expected
            if frame.get("files", {}).get(key) != expected or not file.is_file():
                errors.append(f"frame {i}: missing or displaced {key}")
                continue
            digest = sha256_file(file)
            if digest != frame.get("sha256", {}).get(key):
                errors.append(f"frame {i}: changed {key} payload")
            if key == "rgb":
                rgb_digests.add(digest)
    if len(rgb_digests) != len(frames):
        errors.append("missing or repeated RGB frames during motion")
    stats.update(lane=lane_id, fps=fps, elapsed_s=float(times[-1]), distance_m=float(steps.sum()),
                 max_lane_deviation_m=float(lateral.max()), min_clearance_m=float(min(clearance)),
                 min_speed_mps=float(steps.min()*fps), max_speed_mps=float(steps.max()*fps),
                 max_rotation_step_deg=float(angle.max()), max_acceleration_mps2=float(accel.max()),
                 distinct_rgb_frames=len(rgb_digests), checked_streams=list(CONTROL_STREAMS))
    return report()
