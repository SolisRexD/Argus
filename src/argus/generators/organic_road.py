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
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box as sbox
from shapely.ops import unary_union

from .. import __version__
from ..ir.core import (CameraIntrinsics, Environment, GeneratorInfo, Georef, HeightfieldGeom,
                       Material, MeshGeom, Meta, Node, Physics, PrimitiveGeom, Semantic, Sensor,
                       Transform, Trajectory, Waypoint, WGS84Point, WorldSpec)
from ..ir.extensions import Junction, Lane, Lanelet2Info, Marking, RoadNetwork, RoadObject
from ..ir.georef import PRESETS
from ..ir.geometry import lane_polygon, resample_polyline, write_obj_mesh
from ..ontology import default_ontology
from ..pcg.spline_road import (PinchModifier, RoadEdgeSpec, SurfaceModifier, TerrainFeature,
                               TopographyField, _frame_and_curvature, apply_cut_and_fill_dtm,
                               build_flat_polygon_mesh, catmull_rom_chain, drape_and_smooth_z,
                               eval_width_profile, sweep_flank_strip, sweep_road_ribbon,
                               trim_polyline_ends, voronoi_road_graph)
from ..utils import derived_seed, fingerprint, quat_from_yaw, quat_mul
from .road import _bezier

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


def _quat_yaw_pitch(yaw: float, pitch: float) -> tuple[float, float, float, float]:
    q = quat_from_yaw(yaw)
    if abs(pitch) > 1e-9:
        qp = np.array([math.cos(pitch / 2), 0.0, math.sin(pitch / 2), 0.0])
        q = quat_mul(q, qp)
    return tuple(float(v) for v in q)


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

    # 1. Compute junction elevations & junction clearance radii (proportional to max incident road width)
    inc_edges: dict[str, list[RoadEdgeSpec]] = {k: [] for k in topo_nodes}
    for e in edge_specs:
        inc_edges[e.u].append(e)
        inc_edges[e.v].append(e)

    node_z: dict[str, float] = {k: topo.eval_scalar(p[0], p[1]) for k, p in topo_nodes.items()}
    # Lightly relax adjacent junction elevations so every edge respects max_grade effortlessly
    max_grade = float(cfg["max_grade"])
    for _ in range(12):
        for e in edge_specs:
            pu, pv = np.array(topo_nodes[e.u]), np.array(topo_nodes[e.v])
            dist = float(np.linalg.norm(pv - pu))
            lim = max_grade * 0.65 * dist
            dz = node_z[e.v] - node_z[e.u]
            if abs(dz) > lim:
                shift = 0.5 * (abs(dz) - lim) * (1.0 if dz > 0 else -1.0)
                node_z[e.u] += shift
                node_z[e.v] -= shift

    node_r: dict[str, float] = {}
    for nid, inc in inc_edges.items():
        max_w = max((e.lane_width_m for e in inc), default=3.5)
        # Wider radius for higher-degree / oblique intersections so arm mouths never collide
        node_r[nid] = max_w * (1.95 if len(inc) >= 4 else 1.65)

    # 2. Sample, trim, drape, and sweep 3D road ribbons + flanking curbs & sidewalks
    ir_nodes: list[Node] = []
    attachments: dict[str, object] = {}
    paved_meshes: list[tuple[np.ndarray, np.ndarray]] = []
    road_meshes: list[tuple[np.ndarray, np.ndarray]] = []
    curb_ids: list[str] = []
    sidewalk_ids: list[str] = []
    obstacle_refs: list[RoadObject] = []
    markings: list[Marking] = []
    inst_id = 0

    def next_inst() -> int:
        nonlocal inst_id
        inst_id += 1
        return inst_id

    def add_mesh_node(nid: str, verts: np.ndarray, faces: np.ndarray, cls: str, mat: str,
                      fp_pts: list[tuple[float, float]] | None = None, friction: float = 0.85,
                      tags: list[str] | None = None):
        rel = f"attachments/{nid}.obj"
        attachments[rel] = write_obj_mesh(verts, faces, header=f"# Argus organic mesh {nid}")
        bmin = tuple(float(v) for v in verts.min(axis=0))
        bmax = tuple(float(v) for v in verts.max(axis=0))
        ir_nodes.append(Node(
            id=nid,
            transform=Transform(),
            geometry=MeshGeom(file=rel, bounds_min=bmin, bounds_max=bmax, footprint=fp_pts),
            semantic=Semantic(cls=cls, instance_id=next_inst()),
            physics=Physics(friction=friction),
            material=mat,
            tags=list(tags or []),
        ))
        if cls in ("road", "sidewalk", "curb_border"):
            paved_meshes.append((verts, faces))
        if cls == "road":
            road_meshes.append((verts, faces))
        return nid

    def add_box(nid: str, cx: float, cy: float, top_z: float, sx: float, sy: float, sz: float,
                cls: str, yaw: float = 0.0, pitch: float = 0.0, mat: str | None = None,
                friction: float = 0.8, tags: list[str] | None = None):
        ir_nodes.append(Node(
            id=nid,
            transform=Transform(t=(float(cx), float(cy), float(top_z - sz / 2)), r_quat=_quat_yaw_pitch(yaw, pitch)),
            geometry=PrimitiveGeom(shape="box", size=(float(sx), float(sy), float(sz))),
            semantic=Semantic(cls=cls, instance_id=next_inst()),
            physics=Physics(friction=friction),
            material=mat,
            tags=list(tags or []),
        ))
        return nid

    def add_cyl(nid: str, cx: float, cy: float, base_z: float, r: float, h: float, cls: str,
                mat: str | None = None, friction: float = 0.7):
        ir_nodes.append(Node(
            id=nid,
            transform=Transform(t=(float(cx), float(cy), float(base_z + h / 2))),
            geometry=PrimitiveGeom(shape="cylinder", radius=float(r), height=float(h)),
            semantic=Semantic(cls=cls, instance_id=next_inst()),
            physics=Physics(friction=friction),
            material=mat,
        ))
        return nid

    lanes: dict[str, Lane] = {}
    directed_edge_lane: dict[tuple[str, str], str] = {}
    edge_geoms: dict[str, tuple[np.ndarray, np.ndarray]] = {}  # edge_id -> (pts_3d, lane_widths)
    junc_mouth_pts: dict[str, list[tuple[float, float]]] = {k: [] for k in topo_nodes}
    hazard_records: list[dict] = []

    for e in edge_specs:
        raw_2d = catmull_rom_chain(e.control_pts, step_m=1.5)
        pts_2d = trim_polyline_ends(raw_2d, node_r[e.u], node_r[e.v])
        z_arr = drape_and_smooth_z(pts_2d, topo, node_z[e.u], node_z[e.v], max_grade=max_grade, flat_end_m=4.0)
        pts_3d = np.column_stack([pts_2d, z_arr])
        arc, tan, nor, _ = _frame_and_curvature(pts_2d)
        w_prof = eval_width_profile(arc, e.lane_width_m, e.pinch_mods)
        edge_geoms[e.edge_id] = (pts_3d, w_prof)

        # Collect mouth corners for junction apron polygons
        for end_idx, nid in ((0, e.u), (-1, e.v)):
            cx, cy = pts_2d[end_idx]
            nx, ny = nor[end_idx]
            hw = float(w_prof[end_idx])
            junc_mouth_pts[nid].append((float(cx + nx * hw), float(cy + ny * hw)))
            junc_mouth_pts[nid].append((float(cx - nx * hw), float(cy - ny * hw)))

        # Sweep 3D road ribbon mesh
        r_verts, r_faces, r_fp, e_haz = sweep_road_ribbon(
            pts_3d, w_prof, max_banking_deg=e.max_banking_deg, surface_mods=e.surface_mods
        )
        add_mesh_node(f"road_{e.edge_id}", r_verts, r_faces, "road", "asphalt", fp_pts=r_fp, friction=0.9)
        for hi, hz in enumerate(e_haz):
            hazard_records.append({**hz, "edge_id": e.edge_id})
            tx, ty, tz = hz["t_enu"]
            tag_name = "speed_bump" if hz["kind"] == "speed_bump" else ("pothole" if hz["kind"] == "pothole" else "traversability_hazard")
            # Lightweight visual/anchor marker (zero collision; physical shape is already in road mesh!)
            ir_nodes.append(Node(
                id=f"hazard_{e.edge_id}_{hi}",
                transform=Transform(t=(tx, ty, tz)),
                geometry=None,
                semantic=Semantic(cls="road", instance_id=next_inst()),
                tags=[tag_name, "traversability_hazard"],
            ))

        # Sweep 3D flanking curbs & sidewalks on both sides
        for side, stag in ((1, "L"), (-1, "R")):
            c_verts, c_faces, c_fp = sweep_flank_strip(
                pts_3d, w_prof, w_prof + e.curb_width_m, side, e.curb_height_m
            )
            curb_ids.append(add_mesh_node(f"curb_{e.edge_id}_{stag}", c_verts, c_faces, "curb_border", "concrete", fp_pts=c_fp, friction=0.85))
            if e.sidewalk_width_m > 0.2:
                s_verts, s_faces, s_fp = sweep_flank_strip(
                    pts_3d, w_prof + e.curb_width_m, w_prof + e.curb_width_m + e.sidewalk_width_m, side, e.curb_height_m
                )
                sidewalk_ids.append(add_mesh_node(f"sidewalk_{e.edge_id}_{stag}", s_verts, s_faces, "sidewalk", "concrete", fp_pts=s_fp, friction=0.9))

        # Derive 3D two-way lanes (right-hand driving: forward = -nor*w/2, backward = +nor*w/2)
        mean_w = float(np.min(w_prof))
        fwd_pts = [(float(pts_3d[i, 0] - nor[i, 0] * w_prof[i] * 0.5),
                    float(pts_3d[i, 1] - nor[i, 1] * w_prof[i] * 0.5),
                    float(pts_3d[i, 2])) for i in range(len(pts_3d))]
        bwd_pts = [(float(pts_3d[i, 0] + nor[i, 0] * w_prof[i] * 0.5),
                    float(pts_3d[i, 1] + nor[i, 1] * w_prof[i] * 0.5),
                    float(pts_3d[i, 2])) for i in range(len(pts_3d) - 1, -1, -1)]
        lid_f = f"{e.edge_id}_fwd"
        lid_b = f"{e.edge_id}_bwd"
        lanes[lid_f] = Lane(id=lid_f, centerline=fwd_pts, width_m=round(mean_w, 3), speed_limit_mps=e.speed_limit_mps)
        lanes[lid_b] = Lane(id=lid_b, centerline=bwd_pts, width_m=round(mean_w, 3), speed_limit_mps=e.speed_limit_mps)
        directed_edge_lane[(e.u, e.v)] = lid_f
        directed_edge_lane[(e.v, e.u)] = lid_b

        # Dashed centerline paint boxes draped along 3D road Z
        total_len = float(arc[-1])
        s_m = 4.0
        dk = 0
        while s_m + 2.6 < total_len - 4.0:
            i0 = int(np.clip(np.searchsorted(arc, s_m), 0, len(pts_3d) - 2))
            i1 = int(np.clip(np.searchsorted(arc, s_m + 2.6), i0 + 1, len(pts_3d) - 1))
            p0, p1 = pts_3d[i0], pts_3d[i1]
            dp = p1 - p0
            seg_xy = float(math.hypot(dp[0], dp[1]))
            if seg_xy > 0.5:
                mid = 0.5 * (p0 + p1)
                yaw = math.atan2(dp[1], dp[0])
                pitch = -math.atan2(dp[2], seg_xy)
                add_box(f"dash_{e.edge_id}_{dk}", mid[0], mid[1], mid[2] + 0.018, seg_xy, 0.14, 0.015,
                        "road_marking", yaw=yaw, pitch=pitch, mat="marking")
                dk += 1
            s_m += 6.0

    # 3. Build 3D junction aprons, C1 Bezier turn connectors, and crosswalks
    junctions: list[Junction] = []
    for nid, center_xy in topo_nodes.items():
        z_j = node_z[nid]
        mouth_pts = junc_mouth_pts[nid]
        # Convex hull of mouth corners + slight radial pad covers all turns cleanly
        hull = MultiPoint(mouth_pts + [center_xy]).convex_hull.buffer(0.45, join_style=2)
        apron_poly = [tuple(map(float, p)) for p in hull.exterior.coords[:-1]]
        j_verts, j_faces = build_flat_polygon_mesh(apron_poly, z_j, thickness=0.14)
        add_mesh_node(f"road_junc_{nid}", j_verts, j_faces, "road", "asphalt", fp_pts=apron_poly, friction=0.9)

        neighbors = []
        for e in inc_edges[nid]:
            other = e.v if e.u == nid else e.u
            neighbors.append(other)
        jkind = "cross" if len(neighbors) >= 4 else ("tee" if len(neighbors) == 3 else "straight")
        junctions.append(Junction(id=f"J_{nid}", kind=jkind, polygon=apron_poly))

        for prev in neighbors:
            inc_lane = lanes[directed_edge_lane[(prev, nid)]]
            p0_3 = np.array(inc_lane.centerline[-1], float)
            p0_prev = np.array(inc_lane.centerline[-2], float)
            hin = p0_3[:2] - p0_prev[:2]
            hin /= max(float(np.linalg.norm(hin)), 1e-9)
            for nxt in neighbors:
                if nxt == prev:
                    continue
                out_lane = lanes[directed_edge_lane[(nid, nxt)]]
                p2_3 = np.array(out_lane.centerline[0], float)
                p2_nxt = np.array(out_lane.centerline[1], float)
                hout = p2_nxt[:2] - p2_3[:2]
                hout /= max(float(np.linalg.norm(hout)), 1e-9)
                cross_z = float(hin[0] * hout[1] - hin[1] * hout[0])
                dot_v = float(hin[0] * hout[0] + hin[1] * hout[1])
                if dot_v > 0.94:
                    pts2 = resample_polyline([p0_3[:2], p2_3[:2]], 1.0)
                    turn = "straight"
                else:
                    mat = np.column_stack([hin, -hout])
                    det = float(np.linalg.det(mat))
                    if abs(det) > 0.08:
                        ts = np.linalg.solve(mat, p2_3[:2] - p0_3[:2])
                        if 0.4 < ts[0] < node_r[nid] * 2.5 and 0.4 < ts[1] < node_r[nid] * 2.5:
                            ctrl = p0_3[:2] + ts[0] * hin
                        else:
                            ctrl = 0.5 * (p0_3[:2] + p2_3[:2]) + 0.25 * (hin - hout) * float(np.linalg.norm(p2_3[:2] - p0_3[:2]))
                    else:
                        ctrl = 0.5 * (p0_3[:2] + p2_3[:2])
                    pts2 = _bezier(p0_3[:2], ctrl, p2_3[:2], step=0.6)
                    turn = "left" if cross_z > 0 else "right"
                tid = f"turn_{prev}__{nid}__{nxt}"
                pts3 = [(float(q[0]), float(q[1]), float(z_j)) for q in pts2]
                w_turn = round(min(inc_lane.width_m, out_lane.width_m), 3)
                lanes[tid] = Lane(
                    id=tid, centerline=pts3, width_m=w_turn,
                    speed_limit_mps=min(inc_lane.speed_limit_mps, out_lane.speed_limit_mps),
                    junction=f"J_{nid}", turn_direction=turn,
                    predecessors=[inc_lane.id], successors=[out_lane.id],
                )
                inc_lane.successors.append(tid)
                out_lane.predecessors.append(tid)

        # Crosswalk near each incident arm mouth
        for ai, e in enumerate(inc_edges[nid]):
            pts_3d, w_prof = edge_geoms[e.edge_id]
            at_start = (e.u == nid)
            idx = 1 if at_start else len(pts_3d) - 2
            p_c = pts_3d[idx]
            p_n = pts_3d[idx + 1] if at_start else pts_3d[idx - 1]
            d2 = p_n[:2] - p_c[:2]; d2 /= max(float(np.linalg.norm(d2)), 1e-9)
            r2 = np.array([d2[1], -d2[0]])
            hw = float(w_prof[idx])
            yaw = math.atan2(d2[1], d2[0])
            cpoly = [
                tuple((p_c[:2] - d2 * 0.8 - r2 * (hw - 0.2)).tolist()),
                tuple((p_c[:2] + d2 * 0.8 - r2 * (hw - 0.2)).tolist()),
                tuple((p_c[:2] + d2 * 0.8 + r2 * (hw - 0.2)).tolist()),
                tuple((p_c[:2] - d2 * 0.8 + r2 * (hw - 0.2)).tolist()),
            ]
            markings.append(Marking(kind="crosswalk", polyline=cpoly))
            lat = -hw + 0.35
            zk = 0
            while lat + 0.4 < hw - 0.2:
                q2 = p_c[:2] + r2 * (lat + 0.2)
                add_box(f"zebra_{nid}_{ai}_{zk}", q2[0], q2[1], p_c[2] + 0.018, 1.5, 0.4, 0.015,
                        "crosswalk", yaw=yaw, mat="marking")
                lat += 0.85
                zk += 1

    # 4. Terrain-First Cut-and-Fill Heightfield (adaptive grid keeps ~1.4 m cell resolution at large scale)
    all_xy = np.vstack([v[:, :2] for v, _ in paved_meshes])
    margin = float(cfg["terrain_margin"])
    xmin, ymin = float(all_xy[:, 0].min()) - margin, float(all_xy[:, 1].min()) - margin
    xmax, ymax = float(all_xy[:, 0].max()) + margin, float(all_xy[:, 1].max()) + margin
    span = max(xmax - xmin, ymax - ymin)
    cx_w, cy_w = 0.5 * (xmin + xmax), 0.5 * (ymin + ymax)
    xmin, ymin = cx_w - span / 2, cy_w - span / 2
    n_grid = 257 if span <= 320.0 else (385 if span <= 580.0 else 513)
    dx = dy = span / (n_grid - 1)
    xs = xmin + np.arange(n_grid) * dx
    ys = ymin + np.arange(n_grid) * dy
    X, Y = np.meshgrid(xs, ys)
    h_base = topo.eval(X, Y)
    carve_eff = max(float(cfg["carve_m"]), 0.24 + max(0.0, float(cfg["max_banking_deg"]) - 3.5) * 0.08)
    h_final = apply_cut_and_fill_dtm(
        h_base, xmin, ymin, dx, dy, paved_meshes,
        shoulder_m=float(cfg["shoulder_m"]), carve_m=carve_eff,
        road_meshes=road_meshes,
    )
    attachments["attachments/terrain.f32.npy"] = h_final
    ir_nodes.append(Node(
        id="terrain",
        transform=Transform(t=(cx_w, cy_w, 0.0)),
        geometry=HeightfieldGeom(file="attachments/terrain.f32.npy", size=(span, span), rows=n_grid, cols=n_grid),
        semantic=Semantic(cls="grass", instance_id=next_inst()),
        physics=Physics(friction=0.9),
        material="grass",
    ))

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
    from ..ir.geometry import sample_heightfield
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

    def terrain_z(x: float, y: float) -> float:
        return float(sample_heightfield(h_final, xmin, ymin, dx, dy, np.array([x]), np.array([y]))[0])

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

    # 6. Ego preview vehicle & reference trajectory along first edge
    first_lane = lanes[f"{edge_specs[0].edge_id}_fwd"]
    pts_tr = np.asarray(first_lane.centerline, float)
    d_seg = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts_tr, axis=0), axis=1))])
    wps = []
    for i, p in enumerate(pts_tr):
        tvec = pts_tr[min(i + 1, len(pts_tr) - 1)] - pts_tr[max(i - 1, 0)]
        wps.append(Waypoint(t_s=float(d_seg[i] / max(first_lane.speed_limit_mps, 1.0)),
                            t=(float(p[0]), float(p[1]), float(p[2])),
                            r_quat=tuple(quat_from_yaw(math.atan2(tvec[1], tvec[0]))),
                            speed_mps=first_lane.speed_limit_mps))
    ego_yaw = math.atan2((pts_tr[1] - pts_tr[0])[1], (pts_tr[1] - pts_tr[0])[0])
    add_box("ego", pts_tr[0, 0], pts_tr[0, 1], pts_tr[0, 2] + 1.5, 2.92, 1.81, 1.5, "vehicle", yaw=ego_yaw, mat="vehicle")
    sensors = [Sensor(id="cam_front", intrinsics=CameraIntrinsics(width=1920, height=1080, fx=960, fy=960,
                      cx=960, cy=540), mount_node="ego", mount_t=(1.2, 0.0, 1.2))]

    # 7. Georef, materials, and WorldSpec assembly
    gcfg = cfg["georef"]
    if isinstance(gcfg, str):
        g = PRESETS[gcfg]
        georef = Georef(origin_wgs84=WGS84Point(lat=g["lat"], lon=g["lon"], alt_m=g["alt_m"]),
                        utm_zone=g["utm_zone"], utm_north=g["utm_north"], epsg=g["epsg"])
    else:
        georef = Georef.model_validate(gcfg)

    materials = [
        Material(id="asphalt", base_color=(0.21, 0.22, 0.24)),
        Material(id="concrete", base_color=(0.68, 0.66, 0.62)),
        Material(id="marking", base_color=(0.94, 0.94, 0.92)),
        Material(id="grass", base_color=(0.36, 0.54, 0.30)),
        Material(id="building", base_color=(0.72, 0.66, 0.58)),
        Material(id="tree", base_color=(0.18, 0.42, 0.20)),
        Material(id="obstacle", base_color=(0.82, 0.38, 0.14)),
        Material(id="water", base_color=(0.18, 0.46, 0.64)),
        Material(id="vehicle", base_color=(0.16, 0.36, 0.72)),
    ]
    rn = RoadNetwork(
        lanes=list(lanes.values()), junctions=junctions, curbs=curb_ids,
        sidewalks=sidewalk_ids, markings=markings, signs_lights=[],
        obstacles=obstacle_refs, lanelet2=Lanelet2Info(projector=georef.projector),
    )
    world = WorldSpec(
        meta=Meta(id=world_id, name=f"organic_{mode}_{seed}",
                  generator=GeneratorInfo(name="argus.organic_road", version=__version__,
                                          seed=seed, params_hash=fingerprint(cfg))),
        georef=georef, ontology=default_ontology(), materials=materials, nodes=ir_nodes,
        sensors=sensors, trajectories=[Trajectory(id="route_main", waypoints=wps)],
        environment=Environment(sky=(0.55, 0.72, 0.90), ambient=0.5, sun_azimuth_deg=135.0, sun_elevation_deg=42.0),
        extensions={"road_network": rn.model_dump(mode="json")},
    )
    provenance = {
        "config": cfg,
        "topology_mode": mode,
        "edges": len(edge_specs),
        "junctions": len(junctions),
        "hazards": hazard_records,
        "elevation_range_m": [round(float(h_final.min()), 2), round(float(h_final.max()), 2)],
    }
    return world, attachments, provenance
