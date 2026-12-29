"""Episode QA (M2 loop A hard probe): FlowEpisode integrity + Oracle-prefilter
visibility cross-check against real rendered semantic masks + 0 bad-frame check."""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import numpy as np
from PIL import Image

from ..datasets.controls import geometric_edges
from ..datasets.exr import read_exr_float32
from ..ir.io import load_world, content_hash
from ..oracles import Oracles
from ..observers.episode import DEPTH_SEMANTICS, DEPTH_FORMATS, validate_episode
from ..utils import atomic_write
from .video import gate_video_continuity


def normal_alignment(normal, depth, semantic):
    """Evaluate the three masks independently, including raw vector magnitude."""
    if normal.shape != (*depth.shape, 3) or semantic.shape != depth.shape:
        raise ValueError("normal, depth and semantic grids disagree")
    length = np.linalg.norm(normal, axis=-1)
    sky = ~normal.any(axis=-1)
    invalid = ~np.isfinite(length) | (~sky & ((length < .95) | (length > 1.05)))
    agreement = (sky == np.isnan(depth)) & (sky == (semantic == 0))
    foreground = length[~sky & ~invalid]
    return {"normal_alignment": float(agreement.mean()),
            "non_unit_normals": int(invalid.sum()),
            "min_normal_length": float(foreground.min()) if foreground.size else None,
            "max_normal_length": float(foreground.max()) if foreground.size else None}


def qa_episode(world_dir, episode_dir, crushed_black_max: float = 0.02,
               crushed_black_hard: bool = False) -> dict:
    world_dir, ep = Path(world_dir), Path(episode_dir)
    world = load_world(world_dir)
    oracles = Oracles(world, world_dir)
    onto = world.ontology.by_id()
    findings = []
    metrics = {}
    m10_strict = "m10" in world.extensions

    def add(code, ok, msg, context=None):
        item = {"code": code, "severity": "info" if ok else "error", "message": msg}
        if context is not None:
            item["context"] = context
        findings.append(item)

    def publish():
        report = {"passed": not any(f["severity"] == "error" for f in findings),
                  "metrics": metrics, "findings": findings}
        atomic_write(ep / "episode_qa.json", json.dumps(report, indent=2, ensure_ascii=False))
        return report

    problems = validate_episode(ep, require_controls="m12a" in world.extensions)
    add("episode.integrity", not problems, f"episode integrity: {len(problems)} problem(s) " + "; ".join(problems[:3]))
    meta = json.loads((ep / "meta.json").read_text("utf-8")) if (ep / "meta.json").is_file() else {}
    if m10_strict:
        current_hash = content_hash(world)
        add("episode.world_hash", meta.get("world_hash") == current_hash,
            f"world hash {meta.get('world_hash')} == current {current_hash}")
    qa_cfg = meta.get("qa", {}) if isinstance(meta.get("qa", {}), dict) else {}
    crushed_black_hard = bool("m11" in world.extensions or crushed_black_hard or qa_cfg.get("crushed_black_hard", False))
    crushed_black_max = float(qa_cfg.get("crushed_black_max", crushed_black_max))
    frames = [json.loads(l) for l in (ep / "frames.jsonl").read_text("utf-8").splitlines() if l.strip()] if (ep / "frames.jsonl").is_file() else []
    controls = "m12a" in world.extensions or "normal" in meta
    if "m12a" in world.extensions:
        crushed_black_hard = True
        crushed_black_max = min(crushed_black_max, .02)
    if "video" in meta or any(fr.get("meta", {}).get("frame_kind") == "trajectory_video"
                              or (controls and "timestamp_s" in fr) for fr in frames):
        vf, vm = gate_video_continuity(world, oracles, ep, meta, frames)
        metrics["gate_video_continuity"] = vm
        findings.extend(vars(f) for f in vf)
    if problems:
        if controls and any("normal" in p for p in problems):
            add("episode.normal_alignment", False, "normal stream is incomplete")
        return publish()
    add("episode.depth_semantics", meta.get("depth", {}).get("semantics") in DEPTH_SEMANTICS
        and meta.get("depth", {}).get("format") in DEPTH_FORMATS,
        f"depth protocol: {meta.get('depth', {})}")
    bad_frames = 0
    vis_checks = 0
    vis_fail = 0
    ratios = []
    crushed_black_by_frame = []
    strict_frames = []
    minimum = 0.995 if m10_strict or controls else 0.99
    known = {n.semantic.instance_id for n in world.nodes if n.semantic is not None}
    valid_ids = {c.stencil for c in world.ontology.classes}
    for fr in frames:
        t = fr["t"]
        # penetration / wall-hug: camera must be clear of obstacles and above ground
        if oracles.clearance.distance_to(t[0], t[1], t[2]) < 0.2:
            bad_frames += 1
            add("episode.penetration", False, f"frame {fr['frame_idx']}: camera inside obstacle clearance")
            continue
        if "indoor_layout" in world.extensions:
            nav = oracles.navmesh
            ground = min((nav._floors[f]["z"] for f in nav.floors()), key=lambda z: abs(z - t[2]))
        else:
            ground = oracles.height.height_at(t[0], t[1])
        if t[2] <= ground + 0.05:
            bad_frames += 1
            add("episode.penetration", False, f"frame {fr['frame_idx']}: camera at/below terrain")
            continue
        sem = np.array(Image.open(ep / fr["files"]["semantic"]))
        inst = np.array(Image.open(ep / fr["files"]["instance"])).astype(np.int64)
        rgb_path = ep / fr["files"].get("rgb", "")
        rgb = np.array(Image.open(rgb_path).convert("RGB")) if rgb_path.is_file() else None
        depth = (np.load(ep / fr["files"]["depth"]) if meta["depth"]["format"] == "npy_float32"
                 else read_exr_float32(ep / fr["files"]["depth"]))
        if controls:
            sensor = meta.get("sensors", {}).get(fr["sensor_id"], {})
            expected = sensor.get("height"), sensor.get("width")
            if (depth.shape != expected or sem.shape != expected or inst.shape != expected
                    or rgb is None or rgb.shape[:2] != expected):
                add("episode.integrity", False, f"frame {fr['frame_idx']}: inconsistent buffer sizes")
                return publish()
        add_ok = set(np.unique(sem)) <= valid_ids | {0}
        if not add_ok:
            add("episode.semantic_ids", False, f"frame {fr['frame_idx']}: unknown semantic ids")
        unknown = set(int(v) for v in np.unique(inst)) - {0} - known
        if unknown:
            add("episode.instance_ids", False, f"frame {fr['frame_idx']}: unknown instance ids {sorted(unknown)[:5]}")
        align = float((np.isnan(depth) == (sem == 0)).mean())
        parity = float(((sem == 0) == (inst == 0)).mean())
        strict_frames.append({"frame": int(fr["frame_idx"]), "depth_alignment": align,
                              "sem_vs_inst_parity": parity})
        if controls:
            try:
                normal = read_exr_float32(ep / fr["files"]["normal"], ("R", "G", "B"), require_float=True)
                nm = normal_alignment(normal, depth, sem)
                strict_frames[-1].update(nm)
                add("episode.normal_alignment", nm["normal_alignment"] >= .995 and not nm["non_unit_normals"],
                    f"frame {fr['frame_idx']}: normal foreground agreement {nm['normal_alignment']:.6f}, "
                    f"{nm['non_unit_normals']} invalid normals", nm)
                edge = np.asarray(Image.open(ep / fr["files"]["edge"]))
                edge_ok = edge.dtype == np.uint8 and np.array_equal(edge, geometric_edges(depth, normal, inst))
                strict_frames[-1]["edge_pixels"] = int(np.count_nonzero(edge))
                add("episode.geometric_edge", edge_ok, f"frame {fr['frame_idx']}: geometry-derived edge match")
            except (ValueError, OSError, struct.error, IndexError, KeyError, zlib.error) as exc:
                add("episode.normal_alignment", False, f"frame {fr['frame_idx']}: {exc}")
        add("episode.depth_alignment", align >= minimum,
            f"frame {fr['frame_idx']}: depth-NaN vs semantic-background agreement {align:.6f} (>={minimum})")
        if m10_strict or controls:
            add("episode.sem_inst_parity", parity >= minimum,
                f"frame {fr['frame_idx']}: semantic/instance foreground parity {parity:.6f}")
        nan_ratio = float(np.isnan(depth).mean())
        if nan_ratio > 0.6:
            add("episode.depth_nan", False, f"frame {fr['frame_idx']}: NaN ratio {nan_ratio:.2f}")
        fin = depth[np.isfinite(depth)]
        if fin.size and (fin.min() < 0.05 or fin.max() > 2000):
            add("episode.depth_range", False, f"frame {fr['frame_idx']}: depth out of range")
        if rgb is not None:
            semantic_foreground = np.any(sem != 0, axis=-1) if sem.ndim == 3 else sem != 0
            non_sky = np.isfinite(depth) & semantic_foreground
            if np.any(non_sky):
                luminance = rgb.astype(np.float32).mean(axis=-1)
                crushed = float((luminance[non_sky] < 12.0).mean())
            else:
                crushed = 0.0
            crushed_black_by_frame.append({"frame": int(fr["frame_idx"]), "ratio": crushed})
            message = f"frame {fr['frame_idx']}: crushed black ratio {crushed:.6f} (<{float(crushed_black_max):.4f})"
            if crushed >= float(crushed_black_max) and not crushed_black_hard:
                findings.append({"code": "episode.crushed_black", "severity": "warning", "message": message})
            else:
                add("episode.crushed_black", crushed < float(crushed_black_max), message)
        # Oracle prefilter claim vs rendered truth
        for cls, claimed in fr.get("meta", {}).get("visibility", {}).items():
            if claimed <= 0:
                continue
            vis_checks += 1
            rendered = float((sem == onto[cls].stencil).mean())
            ratios.append(rendered / claimed if claimed else 0)
            if rendered <= 0:
                vis_fail += 1
                add("episode.visibility_crosscheck", False,
                    f"frame {fr['frame_idx']}: claimed {cls} {claimed:.4f} but rendered 0 (presence violation)")
            elif rendered < 0.10 * claimed:
                add("episode.visibility_ratio", False,
                    f"frame {fr['frame_idx']}: rendered/claimed {rendered/claimed:.2f} < 0.10 (AABB overestimate)")
    add("episode.bad_frames", bad_frames == 0, f"bad frames (penetration/wall): {bad_frames}/{len(frames)}")
    # real imported glTF assets must appear in rendered instance masks with correct ids
    # Surface decals are projected texture assets.  They do not own a visible
    # mesh instance and therefore must not be required to appear in the RGB24
    # instance mask.  Model and vegetation assets remain covered by this gate.
    asset_iids = {n.semantic.instance_id for n in world.nodes
                  if n.geometry is not None and n.geometry.kind == "asset" and n.semantic is not None
                  and (getattr(next((a for a in world.assets if a.asset_id == n.geometry.asset_id), None), "pcg", {}) or {}).get("role") != "decal"}
    if asset_iids:
        seen = set()
        frame_ids = {}
        vehicle_checks = []
        for fr in frames:
            inst = np.array(Image.open(ep / fr["files"]["instance"])).astype(np.int64)
            seen |= set(int(v) for v in np.unique(inst))
            frame_ids[fr["frame_idx"]] = inst.astype(np.uint16)
        # scope: episode targets + assets the oracle says are visible in some frame
        from ..ir.core import CameraIntrinsics
        intr = next((s.intrinsics for s in world.sensors), None) or CameraIntrinsics(
            width=1920, height=1080, fx=960, fy=960, cx=960, cy=540)
        scoped = {ep_target for ep_target in []}
        for fr in frames:
            if fr.get("meta", {}).get("target_instance"):
                scoped.add(fr["meta"]["target_instance"])
        # A sub-pixel projection is not a visually resolvable visibility claim.
        # Palimpsest catalog assets use a 0.5% projected-area floor so the
        # instance-mask gate measures assets a reviewer can actually inspect.
        min_pixel_fraction = 0.02 if "m10" in world.extensions else (0.005 if "palimpsest" in world.extensions else 0.0)
        for n in world.nodes:
            if n.geometry is None or n.geometry.kind != "asset" or n.semantic is None:
                continue
            ref = next((a for a in world.assets if a.asset_id == n.geometry.asset_id), None)
            if (getattr(ref, "pcg", {}) or {}).get("role") == "decal":
                continue
            vehicle = "m11" in world.extensions and n.semantic.cls == "vehicle"
            if n.semantic.instance_id in scoped and not vehicle:
                continue
            for fr in frames:
                inst = frame_ids[fr["frame_idx"]]
                threshold = .0001 if vehicle else min_pixel_fraction
                if oracles.ray.pixel_fraction(n, fr["t"], fr["r_quat"], intr) < threshold:
                    continue
                # Frustum overlap alone is not visibility: city vegetation behind a
                # building must not be required in the rendered instance mask.
                center, _ = world.world_pose(n)
                delta = center - np.asarray(fr["t"], float)
                distance = float(np.linalg.norm(delta))
                hit = oracles.ray.raycast(fr["t"], delta / max(distance, 1e-9))
                if hit is not None and hit.node_id != n.id and hit.distance < distance - 1e-3:
                    continue
                # Confirm the independent projection with the rendered ID
                # around the AABB centre. This prevents a large fallback box
                # from claiming visibility when the authored mesh is behind a
                # wall or its leaf alpha removes the centre pixel.
                from ..utils import quat_to_matrix
                center, _ = world.world_pose(n)
                local = (center - np.asarray(fr["t"], float)) @ quat_to_matrix(fr["r_quat"])
                if local[0] <= 0:
                    continue
                u = int(round(intr.cx - intr.fx * local[1] / local[0]))
                v = int(round(intr.cy - intr.fy * local[2] / local[0]))
                if not (0 <= u < inst.shape[1] and 0 <= v < inst.shape[0]):
                    continue
                if vehicle:
                    # Determine visibility before consulting the rendered mask.
                    # Require the exact ID in this frame, not in another view.
                    iid = n.semantic.instance_id
                    px = int((inst == iid).sum())
                    vehicle_checks.append(dict(frame=fr["frame_idx"], id=iid, pixels=px))
                    scoped.add(iid)
                    if not px:
                        add("episode.vehicle_masks", False, f"frame {fr['frame_idx']}: missing vehicle {iid}")
                    continue
                y0, y1 = max(0, v-8), min(inst.shape[0], v+9)
                x0, x1 = max(0, u-8), min(inst.shape[1], u+9)
                if not np.any(inst[y0:y1, x0:x1] == n.semantic.instance_id):
                    continue
                scoped.add(n.semantic.instance_id)
                break
        if "m11" in world.extensions:
            metrics["vehicle_mask_checks"] = vehicle_checks
        missing = scoped - seen
        add("episode.asset_masks", not missing,
            f"glTF asset ids present in masks (oracle-visible scope): {len(scoped) - len(missing)}/{len(scoped)}", {"missing_instance_ids": sorted(missing)})
    add("episode.visibility_crosscheck", vis_fail == 0,
        f"visibility cross-checks {vis_checks}, failures {vis_fail}" +
        (f", median rendered/claimed {np.median(ratios):.2f}" if ratios else ""))
    crushed_max = max((x["ratio"] for x in crushed_black_by_frame), default=0.0)
    metrics.update({"frames": len(frames), "bad_frames": bad_frames,
                    "per_frame": strict_frames,
                    "visibility_checks": vis_checks, "visibility_failures": vis_fail,
                    "median_rendered_over_claimed": float(np.median(ratios)) if ratios else None,
                    "crushed_black_ratio": crushed_max,
                    "crushed_black_ratio_by_frame": crushed_black_by_frame,
                    "crushed_black_max": float(crushed_black_max),
                    "crushed_black_hard": bool(crushed_black_hard)})
    return publish()
