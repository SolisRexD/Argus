"""InvincibleRover HIL scenario anchor & product1 CAD clearance audit exporter.

Emits `sim_scenario_anchors.json` directly consumable by:
- `gz_actor_manager.py (:18099)`: parked_car, roadblock, pedestrian crossing spots
- `sim_sensor_disturbance.py (:18093)`: pothole & rough-terrain checkpoints
- `pathplanning` / `RoverControl` automated suites: verified ego spawns, multi-lanelet
  patrol start/goal pairs, and 1:1 product1 CAD (2.921 x 1.813 m) lane-width audit.
"""
from __future__ import annotations

from collections import deque
import json
import math
from pathlib import Path

import numpy as np

from ...ir.core import WorldSpec
from ...ir.georef import GeoRef
from ...utils import atomic_write

PRODUCT1_CAD = {
    "name": "product1",
    "length_m": 2.921,
    "width_m": 1.813,
    "height_m": 1.7455,
    "wheelbase_m": 2.0,
    "base_link_z_m": 0.872742,
}


def _display_xy(lat: float, lon: float, display_doc: dict | None) -> list[float] | None:
    if not display_doc:
        return None
    geo = display_doc["georeference"]
    west, south, _, _ = geo["bounds"]
    es, ns = geo["metres_per_degree"]
    return [round((lon - west) * es, 4), round((lat - south) * ns, 4)]


def _lane_sample(pts: np.ndarray, frac: float, m3: np.ndarray) -> tuple[np.ndarray, np.ndarray, float, float]:
    seg = np.diff(pts[:, :2], axis=0)
    lens = np.linalg.norm(seg, axis=1)
    total = float(lens.sum())
    acc = np.concatenate([[0.0], np.cumsum(lens)])
    target = float(np.clip(frac, 0.0, 1.0)) * total
    idx = int(np.searchsorted(acc, target, side="right")) - 1
    idx = max(0, min(idx, len(pts) - 2))
    local_f = (target - acc[idx]) / max(lens[idx], 1e-9)
    p_enu = pts[idx] + local_f * (pts[idx + 1] - pts[idx])
    d_enu = pts[idx + 1, :2] - pts[idx, :2]
    d_map = m3[:2, :2] @ d_enu
    yaw_map = float(math.atan2(d_map[1], d_map[0]))
    return p_enu, m3 @ p_enu, yaw_map, total


def export_rover_anchors(world: WorldSpec, out_dir: Path, display_doc: dict | None = None) -> list[Path]:
    """Generate `sim_scenario_anchors.json` from IR road_network + georef."""
    if "road_network" not in world.extensions:
        raise ValueError("rover_anchors export requires road_network extension")
    out_dir = Path(out_dir)
    gr = GeoRef(world.georef) if world.georef is not None else None
    m3 = gr.map_frame_matrix() if gr is not None else np.eye(3)
    rn = world.road_network()
    if display_doc is None and (out_dir / "rover_display" / "display_map.json").is_file():
        display_doc = json.loads((out_dir / "rover_display" / "display_map.json").read_text("utf-8"))

    # Lanelet relation IDs match export_lanelet2() ordering (200001 + index).
    lane_rel_id = {lane.id: 200001 + idx for idx, lane in enumerate(rn.lanes)}
    by_id = {lane.id: lane for lane in rn.lanes}

    def pack_point(p_enu: np.ndarray, p_map: np.ndarray, yaw_map: float) -> dict:
        rec = {
            "map_xy": [round(float(p_map[0]), 4), round(float(p_map[1]), 4)],
            "z_m": round(float(p_map[2]), 4),
            "yaw_rad": round(yaw_map, 6),
        }
        if gr is not None:
            lat, lon, alt = gr.enu_to_wgs84(float(p_enu[0]), float(p_enu[1]), float(p_enu[2]))
            rec["wgs84"] = {"lat": round(lat, 8), "lon": round(lon, 8), "alt_m": round(alt, 3)}
            dxy = _display_xy(lat, lon, display_doc)
            if dxy is not None:
                rec["display_xy"] = dxy
        return rec

    # 1. 1:1 product1 CAD lateral clearance audit
    widths = [float(l.width_m) for l in rn.lanes]
    narrow_lanes = []
    for l in rn.lanes:
        side_clear = (float(l.width_m) - PRODUCT1_CAD["width_m"]) * 0.5
        if side_clear < 0.35:
            narrow_lanes.append({
                "lane_id": l.id,
                "lanelet_id": lane_rel_id[l.id],
                "width_m": round(float(l.width_m), 3),
                "lateral_clearance_per_side_m": round(side_clear, 3),
                "strict_tight_lt_15cm": side_clear < 0.15,
            })
    width_audit = {
        "lane_count": len(widths),
        "min_width_m": round(float(min(widths)), 3),
        "p05_width_m": round(float(np.percentile(widths, 5)), 3),
        "median_width_m": round(float(np.median(widths)), 3),
        "narrow_lane_count_lt_35cm_side": len(narrow_lanes),
        "strict_narrow_count_lt_15cm_side": sum(1 for x in narrow_lanes if x["strict_tight_lt_15cm"]),
        "narrow_lanes": narrow_lanes[:40],
    }

    # 2. Ego spawns + dynamic actor obstacle spots on straight non-junction lanes
    ego_spawns = []
    obstacle_spots = []
    grade_segments = []
    straight_lanes = [l for l in rn.lanes if l.junction is None and len(l.centerline) >= 3]
    # Prefer inbound/interior lanes that have outgoing successors so ego never spawns on a dead-end exit.
    straight_lanes.sort(key=lambda l: (
        0 if l.successors else 1,
        -float(np.linalg.norm(np.diff(np.asarray(l.centerline)[:, :2], axis=0), axis=1).sum()),
        l.id,
    ))

    for l in straight_lanes:
        pts = np.asarray(l.centerline, float)
        p_enu, p_map, yaw_map, total = _lane_sample(pts, 0.25, m3)
        if total >= 12.0 and len(ego_spawns) < 6:
            ego_spawns.append({
                "lane_id": l.id,
                "lanelet_id": lane_rel_id[l.id],
                "lane_length_m": round(total, 2),
                "forward_clear_m": round(total * 0.75, 2),
                **pack_point(p_enu, p_map, yaw_map),
            })
        if total >= 18.0 and len(obstacle_spots) < 12:
            oe, om, oy, _ = _lane_sample(pts, 0.62, m3)
            obstacle_spots.append({
                "lane_id": l.id,
                "lanelet_id": lane_rel_id[l.id],
                "recommended_types": ["parked_car", "roadblock"],
                **pack_point(oe, om, oy),
            })
        # Check longitudinal grades (>= 3%) for TerrainGrid 3.0 slope testing
        dz = np.abs(np.diff(pts[:, 2]))
        ds = np.maximum(np.linalg.norm(np.diff(pts[:, :2], axis=0), axis=1), 1e-6)
        grades = dz / ds
        if len(grades) and float(grades.max()) >= 0.03:
            k = int(np.argmax(grades))
            ge = 0.5 * (pts[k] + pts[k + 1])
            gm = m3 @ ge
            d_map = m3[:2, :2] @ (pts[k + 1, :2] - pts[k, :2])
            grade_segments.append({
                "lane_id": l.id,
                "lanelet_id": lane_rel_id[l.id],
                "max_grade_pct": round(float(grades.max()) * 100.0, 2),
                **pack_point(ge, gm, float(math.atan2(d_map[1], d_map[0]))),
            })

    # 3. Multi-lanelet reachable patrol routes (BFS over lane.successors)
    patrol_routes = []
    for sp in ego_spawns[:4]:
        start_id = sp["lane_id"]
        q = deque([(start_id, [start_id])])
        visited = {start_id}
        best_path = None
        while q:
            cur, path = q.popleft()
            if len(path) >= 3 and by_id[cur].junction is None and cur != start_id:
                if best_path is None or len(path) > len(best_path):
                    best_path = path
                if len(path) >= 5:
                    break
            if len(path) >= 9:
                continue
            # Prefer straight, roundabout, and wide left turns over zero-radius right pivots
            # (matches 2.921 m Ackermann turning radius and Lanelet2 RoutingGraph).
            succs = sorted(
                by_id[cur].successors,
                key=lambda s: 1 if by_id[s].turn_direction == "right" else 0,
            )
            for nxt in succs:
                if nxt not in visited:
                    visited.add(nxt)
                    q.append((nxt, path + [nxt]))
        if best_path:
            goal_lane = by_id[best_path[-1]]
            g_pts = np.asarray(goal_lane.centerline, float)
            ge, gm, gy, _ = _lane_sample(g_pts, 0.75, m3)
            patrol_routes.append({
                "name": f"route_{len(patrol_routes) + 1}",
                "start_lane_id": start_id,
                "start_lanelet_id": lane_rel_id[start_id],
                "goal_lane_id": goal_lane.id,
                "goal_lanelet_id": lane_rel_id[goal_lane.id],
                "hop_count": len(best_path),
                "ordered_lanelet_ids": [lane_rel_id[lid] for lid in best_path],
                "start": {k: sp[k] for k in ("map_xy", "z_m", "yaw_rad", "wgs84", "display_xy") if k in sp},
                "goal": pack_point(ge, gm, gy),
            })

    # 4. Pedestrian crosswalk endpoints (curb-to-curb)
    ped_crossings = []
    for idx, mk in enumerate(rn.markings):
        if mk.kind != "crosswalk" or len(mk.polyline) < 4:
            continue
        arr = np.asarray(mk.polyline, float)
        # Longest axis of crosswalk rectangle is curb-to-curb crossing axis.
        edges = [arr[(i + 1) % len(arr)] - arr[i] for i in range(len(arr))]
        lens = [float(np.linalg.norm(e)) for e in edges]
        long_i = int(np.argmax(lens))
        p0 = 0.5 * (arr[long_i] + arr[(long_i - 1) % len(arr)])
        p1 = 0.5 * (arr[(long_i + 1) % len(arr)] + arr[(long_i + 2) % len(arr)])
        a_enu = np.array([p0[0], p0[1], 0.0])
        b_enu = np.array([p1[0], p1[1], 0.0])
        a_map, b_map = m3 @ a_enu, m3 @ b_enu
        yaw = float(math.atan2(b_map[1] - a_map[1], b_map[0] - a_map[0]))
        ped_crossings.append({
            "id": f"crosswalk_{idx}",
            "width_m": round(float(np.linalg.norm(b_map[:2] - a_map[:2])), 2),
            "start": pack_point(a_enu, a_map, yaw),
            "end": pack_point(b_enu, b_map, yaw),
        })

    # 5. Embedded terrain hazards (speed bumps & potholes) from world nodes
    terrain_hazards = []
    for n in world.nodes:
        tags = set(n.tags or [])
        if not (tags & {"speed_bump", "pothole", "traversability_hazard"}):
            continue
        t_enu, q_enu = world.world_pose(n)
        t_map = m3 @ t_enu
        kind = "speed_bump" if "speed_bump" in tags else ("pothole" if "pothole" in tags else "hazard")
        if "washboard" in tags:
            kind = "washboard"
        terrain_hazards.append({
            "node_id": n.id,
            "kind": kind,
            "tags": sorted(tags),
            **pack_point(t_enu, t_map, 0.0),
        })

    doc = {
        "schema_version": "argus_rover_anchors/1.0",
        "world_id": world.meta.id,
        "vehicle_cad": PRODUCT1_CAD,
        "lane_width_audit": width_audit,
        "ego_spawns": ego_spawns,
        "patrol_routes": patrol_routes,
        "dynamic_actor_spots": {
            "obstacles": obstacle_spots,
            "pedestrian_crossings": ped_crossings[:16],
        },
        "terrain_hazards": {
            "physical_features": terrain_hazards,
            "grade_segments": grade_segments,
        },
    }
    out_path = out_dir / "sim_scenario_anchors.json"
    atomic_write(out_path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return [out_path]
