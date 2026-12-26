"""Universal terrain-coupled organic 3D spline road network generator.

Builds non-orthogonal, hilly, banked, variable-width road networks over composable
3D topography via `argus.pcg.spline_road` (Single Generative Truth -> MeshGeom road
ribbons + flanking 3D curbs/sidewalks + cut-and-fill DTM + 3D Lanelet2 + roadside layout).

Supported declarative `topology_mode` values (zero hardcoded site coordinates):
- `campus_network`: curved outer arterial loop + S-bend cross spine + oblique Y/T
  junctions + narrow pinch-alley branch + varied L/courtyard buildings + basin pond.
- `mountain_serpentine`: sweeping hillside serpentine circuit + S-bends + ridge climb +
  banked hairpins + rough surface test patches + pine-lined embankments.
- `loop_with_spurs`: general curved ring road + internal chord + side branches.
"""
from __future__ import annotations

import math
import random

import numpy as np
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

from ..ir.core import WorldSpec
from ..ir.extensions import RoadObject
from ..ir.geometry import lane_polygon
from ..pcg.road_assembly import sweep_network
from ..pcg.spline_road import (PinchModifier, RoadEdgeSpec, SurfaceModifier, TerrainFeature,
                               TopographyField, _frame_and_curvature, build_flat_polygon_mesh,
                               voronoi_road_graph)
from ..utils import derived_seed

DEFAULTS = dict(
    topology_mode="campus_network",
    scale_m=95.0,
    cell_size_m=140.0,
    min_edge_m=46.0,
    merge_interior_edges=2,
    narrow_fraction=0.25,
    curve_frac=0.11,
    lane_width_main=3.4,
    lane_width_branch=2.7,
    lane_width_narrow=2.3,
    speed_limit_mps=8.33,
    terrain_amp=4.2,
    terrain_wavelength_m=120.0,
    terrain_slope_xy=(0.015, -0.01),
    terrain_margin=22.0,
    max_grade=0.08,
    max_banking_deg=3.5,
    shoulder_m=11.0,
    carve_m=0.08,
    speed_humps=4,
    potholes=5,
    washboard=2,
    pinch_zones=2,
    has_pond=True,
    trees_spacing_m=14.0,
    max_trees=480,
    buildings_count=10,
    obstacles_count=8,
    georef="nwpu_changan",
)


def _build_topology(mode: str, scale: float, rng: random.Random, cfg: dict) -> tuple[dict[str, tuple[float, float]], list[RoadEdgeSpec], list[TerrainFeature], list[Polygon]]:
    """Construct an organic non-orthogonal planar graph + terrain features from parameters."""
    w_main = float(cfg["lane_width_main"])
    w_br = float(cfg["lane_width_branch"])
    w_nar = float(cfg["lane_width_narrow"])
    spd = float(cfg["speed_limit_mps"])
    bank = float(cfg["max_banking_deg"])
    R = float(scale)

    def j(val: float, mag: float) -> float:
        return val + rng.uniform(-mag, mag)

    nodes: dict[str, tuple[float, float]] = {}
    edges: list[RoadEdgeSpec] = []
    feats: list[TerrainFeature] = []
    parcels: list[Polygon] = []

    if mode in ("voronoi_district", "alpine_network"):
        is_alpine = (mode == "alpine_network")
        nodes, raw_edges, parcels = voronoi_road_graph(
            extent_m=2.0 * R,
            cell_size_m=float(cfg["cell_size_m"]),
            rng=rng,
            min_edge_m=float(cfg["min_edge_m"]),
            min_angle_deg=46.0,
            merge_interior_edges=int(cfg["merge_interior_edges"]),
            narrow_fraction=float(cfg["narrow_fraction"]),
            curve_frac=float(cfg["curve_frac"]),
        )
        for idx, (u, v, ctrl, role) in enumerate(raw_edges):
            if role == "arterial":
                lw, sp, sw, bk = w_main, spd, (1.5 if is_alpine else 2.5), bank
            elif role == "narrow":
                lw, sp, sw, bk = w_nar, spd * 0.65, (1.0 if is_alpine else 1.7), bank * (0.9 if is_alpine else 0.6)
            else:
                lw, sp, sw, bk = w_br, spd * 0.85, (1.2 if is_alpine else 2.1), bank * 0.85
            edges.append(RoadEdgeSpec(
                f"{role}_{idx}", u, v, ctrl,
                lane_width_m=lw, speed_limit_mps=sp, road_class=role,
                max_banking_deg=bk, sidewalk_width_m=sw,
            ))
        amp = float(cfg["terrain_amp"])
        if is_alpine:
            feats = [
                TerrainFeature("hill", R * 0.48, R * 0.40, amp * 1.25, R * 0.44, R * 0.34, 0.4),
                TerrainFeature("hill", -R * 0.52, R * 0.36, amp * 1.05, R * 0.38, R * 0.36, -0.35),
                TerrainFeature("hill", R * 0.12, -R * 0.56, amp * 0.90, R * 0.42, R * 0.30, 0.2),
                TerrainFeature("basin", -R * 0.14, -R * 0.08, -amp * 0.80, R * 0.34, R * 0.28, -0.2),
                TerrainFeature("basin", -R * 0.50, -R * 0.48, -amp * 0.65, R * 0.28, R * 0.24, 0.3),
            ]
        else:
            feats = [
                TerrainFeature("hill", R * 0.46, R * 0.42, amp * 1.05, R * 0.38, R * 0.32, 0.45),
                TerrainFeature("hill", -R * 0.48, -R * 0.32, amp * 0.90, R * 0.36, R * 0.36, -0.35),
                TerrainFeature("hill", -R * 0.38, R * 0.48, amp * 0.78, R * 0.32, R * 0.28, 0.25),
                TerrainFeature("hill", R * 0.52, -R * 0.38, amp * 0.72, R * 0.30, R * 0.32, -0.2),
                TerrainFeature("basin", R * 0.06, -R * 0.06, -amp * 0.72, R * 0.24, R * 0.20, 0.15),
            ]
    elif mode == "mountain_serpentine":
        # Sweeping hillside figure-loop with steep S-bend serpentine spine & scenic overlook
        nodes = {
            "J0": (j(-R * 0.92, 5.0), j(-R * 0.55, 5.0)),
            "J1": (j(R * 0.15, 6.0), j(-R * 0.65, 5.0)),
            "J2": (j(R * 0.95, 5.0), j(-R * 0.10, 5.0)),
            "J3": (j(R * 0.65, 6.0), j(R * 0.78, 5.0)),
            "J4": (j(-R * 0.35, 6.0), j(R * 0.72, 5.0)),
            "J5": (j(-R * 0.98, 5.0), j(R * 0.20, 5.0)),
        }
        # Curved outer mountain pass loop with dramatic S-curves
        def arc_mid(a, b, bend):
            pa, pb = np.array(nodes[a]), np.array(nodes[b])
            d = pb - pa; n = np.array([-d[1], d[0]]) / max(np.linalg.norm(d), 1e-6)
            return [tuple(pa), tuple(0.5 * (pa + pb) + n * bend), tuple(pb)]

        def s_curve(a, b, b1, b2):
            pa, pb = np.array(nodes[a]), np.array(nodes[b])
            d = pb - pa; n = np.array([-d[1], d[0]]) / max(np.linalg.norm(d), 1e-6)
            return [
                tuple(pa),
                tuple(pa + 0.33 * d + n * b1),
                tuple(pa + 0.67 * d + n * b2),
                tuple(pb),
            ]

        edges = [
            RoadEdgeSpec("pass_south", "J0", "J1", s_curve("J0", "J1", -14.0, 12.0), w_main, spd, "serpentine", bank, 1.4),
            RoadEdgeSpec("pass_east_climb", "J1", "J2", arc_mid("J1", "J2", -18.0), w_main, spd * 0.85, "serpentine", bank + 1.0, 1.4),
            RoadEdgeSpec("pass_ridge_ne", "J2", "J3", s_curve("J2", "J3", -16.0, 14.0), w_br, spd * 0.8, "serpentine", bank + 1.0, 1.2),
            RoadEdgeSpec("pass_north_crest", "J3", "J4", arc_mid("J3", "J4", -15.0), w_main, spd * 0.85, "serpentine", bank, 1.4),
            RoadEdgeSpec("pass_west_desc", "J4", "J5", s_curve("J4", "J5", -14.0, 12.0), w_main, spd * 0.85, "serpentine", bank + 1.0, 1.4),
            RoadEdgeSpec("pass_west_loop", "J5", "J0", arc_mid("J5", "J0", -14.0), w_main, spd, "serpentine", bank, 1.4),
            # Internal narrow switchback shortcut across the ridge
            RoadEdgeSpec("ridge_shortcut", "J1", "J4", s_curve("J1", "J4", -12.0, 16.0), w_nar, spd * 0.65, "narrow", bank + 0.5, 1.0),
        ]
        feats = [
            TerrainFeature("hill", R * 0.45, R * 0.35, float(cfg["terrain_amp"]) * 1.15, R * 0.48, R * 0.38, 0.4),
            TerrainFeature("hill", -R * 0.50, R * 0.55, float(cfg["terrain_amp"]) * 0.85, R * 0.40, R * 0.35, -0.3),
            TerrainFeature("basin", -R * 0.25, -R * 0.15, -float(cfg["terrain_amp"]) * 0.65, R * 0.35, R * 0.30, 0.2),
        ]
    else:
        # "campus_network" / "loop_with_spurs": organic 6-node ring + central hub + curved chords + narrow alley
        ang0 = rng.uniform(0.0, math.pi / 3.0)
        ring_names = [f"R{i}" for i in range(6)]
        for i, nm in enumerate(ring_names):
            th = ang0 + i * (2.0 * math.pi / 6.0) + rng.uniform(-0.14, 0.14)
            rad = R * rng.uniform(0.84, 1.06)
            nodes[nm] = (rad * math.cos(th), rad * math.sin(th))
        nodes["C0"] = (j(0.0, R * 0.10), j(0.0, R * 0.10))

        def curved(u, v, bend_frac=0.14):
            pu, pv = np.array(nodes[u]), np.array(nodes[v])
            d = pv - pu; L = float(np.linalg.norm(d))
            n = np.array([-d[1], d[0]]) / max(L, 1e-6)
            return [tuple(pu), tuple(0.5 * (pu + pv) + n * (L * bend_frac)), tuple(pv)]

        def s_bend(u, v, amp_frac=0.14):
            pu, pv = np.array(nodes[u]), np.array(nodes[v])
            d = pv - pu; L = float(np.linalg.norm(d))
            n = np.array([-d[1], d[0]]) / max(L, 1e-6)
            return [
                tuple(pu),
                tuple(pu + 0.33 * d + n * (L * amp_frac)),
                tuple(pu + 0.67 * d - n * (L * amp_frac)),
                tuple(pv),
            ]

        # Outer organic arterial ring (6 curved arcs, slightly outward-bowed)
        for i in range(6):
            u = ring_names[i]
            v = ring_names[(i + 1) % 6]
            edges.append(RoadEdgeSpec(
                f"ring_{i}", u, v, curved(u, v, bend_frac=-rng.uniform(0.10, 0.18)),
                lane_width_m=w_main, speed_limit_mps=spd, road_class="arterial",
                max_banking_deg=bank, sidewalk_width_m=2.6,
            ))
        # Internal S-bend cross-campus feeder + oblique branch + narrow alley into central hub C0
        edges.append(RoadEdgeSpec(
            "spine_west", ring_names[3], "C0", s_bend(ring_names[3], "C0", amp_frac=0.13),
            lane_width_m=w_br, speed_limit_mps=spd * 0.85, road_class="branch",
            max_banking_deg=bank * 0.8, sidewalk_width_m=2.2,
        ))
        edges.append(RoadEdgeSpec(
            "spine_east", "C0", ring_names[0], s_bend("C0", ring_names[0], amp_frac=-0.12),
            lane_width_m=w_br, speed_limit_mps=spd * 0.85, road_class="branch",
            max_banking_deg=bank * 0.8, sidewalk_width_m=2.2,
        ))
        # Narrow campus alley (2.3 m lane width!) connecting north ring node to central hub
        edges.append(RoadEdgeSpec(
            "narrow_alley_north", ring_names[1], "C0", curved(ring_names[1], "C0", bend_frac=0.15),
            lane_width_m=w_nar, speed_limit_mps=spd * 0.65, road_class="narrow",
            max_banking_deg=bank * 0.5, sidewalk_width_m=1.8,
        ))
        # Oblique south-west branch creating an asymmetric 4-way/oblique central hub
        edges.append(RoadEdgeSpec(
            "branch_south", "C0", ring_names[4], curved("C0", ring_names[4], bend_frac=-0.14),
            lane_width_m=w_br, speed_limit_mps=spd * 0.8, road_class="branch",
            max_banking_deg=bank * 0.8, sidewalk_width_m=2.0,
        ))
        feats = [
            TerrainFeature("hill", R * 0.42, R * 0.48, float(cfg["terrain_amp"]) * 0.95, R * 0.42, R * 0.34, 0.5),
            TerrainFeature("hill", -R * 0.55, -R * 0.30, float(cfg["terrain_amp"]) * 0.75, R * 0.38, R * 0.42, -0.4),
            TerrainFeature("basin", R * 0.32, -R * 0.40, -float(cfg["terrain_amp"]) * 0.70, R * 0.28, R * 0.24, 0.2),
        ]

    # Attach composable surface modifiers (speed humps, bowl potholes, washboard, width pinches)
    n_humps = int(cfg["speed_humps"])
    n_pots = int(cfg["potholes"])
    n_wash = int(cfg["washboard"])
    n_pinch = int(cfg["pinch_zones"])
    for k in range(n_humps):
        e = edges[k % len(edges)]
        e.surface_mods.append(SurfaceModifier("speed_hump", 0.32 + 0.14 * (k // len(edges)), 1.6, 0.085))
    for k in range(n_pots):
        e = edges[(k + 1) % len(edges)]
        side = -1.0 if k % 2 == 0 else 1.0
        e.surface_mods.append(SurfaceModifier(
            "pothole", 0.58 + 0.12 * (k // len(edges)), 2.2, -0.11,
            lat_offset_m=side * e.lane_width_m * 0.48, lat_radius_m=min(0.85, e.lane_width_m * 0.34),
        ))
    for k in range(n_wash):
        e = edges[(k + 2) % len(edges)]
        e.surface_mods.append(SurfaceModifier("washboard", 0.72, 7.0, 0.032))
    for k in range(n_pinch):
        e = edges[(k + 3) % len(edges)]
        if e.lane_width_m > 2.6:
            e.pinch_mods.append(PinchModifier(0.45, 16.0, -(e.lane_width_m - w_nar)))

    return nodes, edges, feats, parcels


def generate(config: dict, seed: int, world_id: str = "organic_road") -> tuple[WorldSpec, dict, dict]:
    cfg = {**DEFAULTS, **config}
    mode = str(cfg["topology_mode"])
    rng = random.Random(derived_seed("organic_road", seed, mode))
    topo_nodes, edge_specs, feats, parcels = _build_topology(mode, float(cfg["scale_m"]), rng, cfg)
    topo = TopographyField(
        seed=derived_seed("topo", seed, mode),
        base_amp=float(cfg["terrain_amp"]),
        wavelength_m=float(cfg["terrain_wavelength_m"]),
        features=feats,
        slope_xy=tuple(cfg["terrain_slope_xy"]),
    )

    scene = sweep_network(topo_nodes, edge_specs, topo, cfg)
    add_box, add_cyl, add_mesh_node = scene.add_box, scene.add_cyl, scene.add_mesh_node
    lanes, junctions, edge_geoms = scene.lanes, scene.junctions, scene.edge_geoms
    obstacle_refs = scene.obstacle_refs
    xmin, ymin, span = scene.xmin, scene.ymin, scene.span
    terrain_z = scene.terrain_z

    # Optional natural basin pond (sits strictly below terrain rim inside basin feature or nearest parcel)
    pond_poly = None
    if cfg.get("has_pond"):
        basin = next((f for f in feats if f.kind == "basin"), None)
        if basin is not None:
            road_union_tmp = unary_union([lane_polygon(l).buffer(4.0) for l in lanes.values()])
            px_c, py_c = basin.x, basin.y
            pr = min(basin.radius_x * 0.42, 42.0)
            if parcels:
                # Place lake inside the largest/nearest interior parcel to the basin
                best_p = min(parcels, key=lambda p: p.centroid.distance(Point(basin.x, basin.y)))
                c_pt = best_p.representative_point()
                px_c, py_c = float(c_pt.x), float(c_pt.y)
                max_r = max(8.0, float(c_pt.distance(best_p.exterior)) * 0.65)
                pr = min(pr, max_r)
            for scale_try in (1.0, 0.72, 0.5):
                rr = pr * scale_try
                if rr < 5.0:
                    continue
                c_pts = [(px_c + rr * math.cos(2 * math.pi * k / 24),
                          py_c + rr * 0.78 * math.sin(2 * math.pi * k / 24)) for k in range(24)]
                pond_cand = Polygon(c_pts)
                if not pond_cand.intersects(road_union_tmp):
                    pond_poly = pond_cand
                    p_z = float(min(topo.eval_scalar(x, y) for x, y in c_pts)) + 0.35
                    pv, pf = build_flat_polygon_mesh(c_pts, p_z, thickness=0.25)
                    add_mesh_node(
                        "basin_pond", pv, pf, "prop", "water",
                        fp_pts=c_pts, friction=0.2, tags=["water", "pond"],
                    )
                    break

    # 5. Structured roadside arc-length trees + varied hillside buildings & obstacles
    road_keepout = unary_union(
        [lane_polygon(l).buffer(0.95) for l in lanes.values()]
        + [Polygon(j.polygon).buffer(0.9) for j in junctions]
        + ([pond_poly.buffer(1.8)] if pond_poly is not None else [])
    )
    placed: list[tuple[tuple[float, float, float, float], Polygon]] = []

    def conflicts(fp: Polygon) -> bool:
        b = fp.bounds
        if fp.intersects(road_keepout):
            return True
        for pb, pp in placed:
            if b[2] < pb[0] or b[0] > pb[2] or b[3] < pb[1] or b[1] > pb[3]:
                continue
            if fp.intersects(pp):
                return True
        return False

    def record_placed(fp: Polygon):
        placed.append((fp.bounds, fp))
    # 5a. Arc-length lined roadside trees (natural avenues & mountain pines)
    tree_step = float(cfg["trees_spacing_m"])
    max_trees = int(cfg.get("max_trees", 480))
    t_idx = 0
    for e in edge_specs:
        if t_idx >= max_trees:
            break
        pts_3d, w_prof = edge_geoms[e.edge_id]
        arc, _, nor, _ = _frame_and_curvature(pts_3d[:, :2])
        total = float(arc[-1])
        s_t = 6.0
        while s_t < total - 6.0 and t_idx < max_trees:
            i = int(np.clip(np.searchsorted(arc, s_t), 0, len(pts_3d) - 1))
            for side in (-1, 1):
                if t_idx >= max_trees or rng.random() < 0.25:
                    continue
                off = float(w_prof[i]) + e.curb_width_m + max(e.sidewalk_width_m, 1.4) + rng.uniform(1.2, 3.0)
                tx = float(pts_3d[i, 0] + nor[i, 0] * side * off)
                ty = float(pts_3d[i, 1] + nor[i, 1] * side * off)
                rad = rng.uniform(1.1, 2.0) if span > 350.0 else rng.uniform(1.0, 1.6)
                fp = Point(tx, ty).buffer(rad + 0.35)
                if not (xmin + 4 < tx < xmin + span - 4 and ymin + 4 < ty < ymin + span - 4):
                    continue
                if conflicts(fp):
                    continue
                record_placed(fp)
                tz = terrain_z(tx, ty)
                th = rng.uniform(4.8, 8.5) if span > 350.0 else rng.uniform(4.2, 7.0)
                add_cyl(f"tree_{t_idx}_trunk", tx, ty, tz - 0.5, 0.18, 2.0, "tree", "tree")
                add_cyl(f"tree_{t_idx}", tx, ty, tz + 1.3, rad, th - 1.3, "tree", "tree")
                t_idx += 1
            s_t += tree_step

    # 5b. Varied L-shaped / stepped buildings embedded deeply into hillside terrain
    n_bld = int(cfg["buildings_count"])
    b_idx = 0
    build_parcels = [p for p in parcels if pond_poly is None or not p.intersects(pond_poly)]
    for attempt in range(n_bld * 22):
        if b_idx >= n_bld:
            break
        if build_parcels:
            p = build_parcels[attempt % len(build_parcels)]
            px0, py0, px1, py1 = p.bounds
            bx = rng.uniform(px0 + 6.0, max(px0 + 6.5, px1 - 6.0))
            by = rng.uniform(py0 + 6.0, max(py0 + 6.5, py1 - 6.0))
            if not p.contains(Point(bx, by)):
                continue
        else:
            bx = rng.uniform(xmin + 16.0, xmin + span - 16.0)
            by = rng.uniform(ymin + 16.0, ymin + span - 16.0)
        yaw = rng.uniform(0.0, math.pi)
        if span > 350.0:
            w1, d1 = rng.uniform(15.0, 28.0), rng.uniform(10.0, 17.0)
        else:
            w1, d1 = rng.uniform(11.0, 18.0), rng.uniform(7.5, 12.0)
        c, s = math.cos(yaw), math.sin(yaw)
        corners = [(-w1 / 2, -d1 / 2), (w1 / 2, -d1 / 2), (w1 / 2, d1 / 2), (-w1 / 2, d1 / 2)]
        rot_pts = [(bx + c * x - s * y, by + s * x + c * y) for x, y in corners]
        fp = Polygon(rot_pts).buffer(2.5)
        if conflicts(fp):
            continue
        record_placed(fp)
        czs = [terrain_z(px, py) for px, py in rot_pts]
        bz_min, bz_max = min(czs), max(czs)
        bz_base = bz_min - 2.2  # deep hillside foundation skirt prevents corner floating
        bh = (bz_max - bz_base) + rng.uniform(8.0, 19.0 if span > 350.0 else 15.0)
        add_box(f"building_{b_idx}_main", bx, by, bz_base + bh, w1, d1, bh, "building", yaw=yaw, mat="building", friction=0.7)
        # Secondary wing (L-shape / stepped podium)
        w2, d2, h2 = w1 * 0.55, d1 * 0.65, bh * rng.uniform(0.48, 0.74)
        wx = bx + c * (w1 * 0.25) - s * (d1 * 0.45)
        wy = by + s * (w1 * 0.25) + c * (d1 * 0.45)
        wfp = Point(wx, wy).buffer(max(w2, d2) * 0.55)
        if not wfp.intersects(road_keepout):
            add_box(f"building_{b_idx}_wing", wx, wy, bz_base + h2, w2, d2, h2, "building", yaw=yaw, mat="building", friction=0.7)
        b_idx += 1

    # 5b2. Scatter park/hillside woodland groves on large worlds so hills feel lush and natural
    if span > 350.0 and t_idx < max_trees:
        grove_budget = min(max_trees - t_idx, 140)
        for _ in range(grove_budget * 5):
            if t_idx >= max_trees:
                break
            tx = rng.uniform(xmin + 14.0, xmin + span - 14.0)
            ty = rng.uniform(ymin + 14.0, ymin + span - 14.0)
            rad = rng.uniform(1.4, 2.5)
            fp = Point(tx, ty).buffer(rad + 0.6)
            if conflicts(fp):
                continue
            record_placed(fp)
            tz = terrain_z(tx, ty)
            th = rng.uniform(5.5, 10.5)
            add_cyl(f"tree_{t_idx}_trunk", tx, ty, tz - 0.5, 0.2, 2.2, "tree", "tree")
            add_cyl(f"tree_{t_idx}", tx, ty, tz + 1.4, rad, th - 1.4, "tree", "tree")
            t_idx += 1

    # 5c. Roadside bollards / barriers / boulders along embankments (clear of lanes)
    n_obs = int(cfg["obstacles_count"])
    o_idx = 0
    for _ in range(n_obs * 15):
        if o_idx >= n_obs:
            break
        e = edge_specs[o_idx % len(edge_specs)]
        pts_3d, w_prof = edge_geoms[e.edge_id]
        i = rng.randint(2, max(2, len(pts_3d) - 3))
        _, _, nor, _ = _frame_and_curvature(pts_3d[:, :2])
        side = rng.choice((-1, 1))
        off = float(w_prof[i]) + e.curb_width_m + rng.uniform(1.1, 2.6)
        ox = float(pts_3d[i, 0] + nor[i, 0] * side * off)
        oy = float(pts_3d[i, 1] + nor[i, 1] * side * off)
        sx, sy, sh = rng.uniform(0.9, 1.8), rng.uniform(0.6, 1.2), rng.uniform(0.7, 1.2)
        fp = Point(ox, oy).buffer(max(sx, sy) * 0.7)
        if conflicts(fp):
            continue
        record_placed(fp)
        oz = terrain_z(ox, oy)
        oid = add_box(f"obstacle_{o_idx}", ox, oy, oz + sh, sx, sy, sh, "obstacle",
                      yaw=rng.uniform(0, math.pi), mat="obstacle", friction=0.6)
        obstacle_refs.append(RoadObject(node_ref=oid))
        o_idx += 1

    world, attachments, provenance = scene.finish(
        cfg, seed, world_id, generator="argus.organic_road", name=f"organic_{mode}_{seed}")
    provenance["topology_mode"] = mode
    return world, attachments, provenance
