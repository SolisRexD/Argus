"""Procedural road test-course generator (M1 vertical slice).

Outputs pure WorldSpec IR: straight / tee / cross / roundabout networks with
lanes, junctions, curbs, sidewalks, markings, signs, obstacles and a carved
terrain heightfield (Terrain-Road Carve: 5-10 cm below every paved surface).
Deterministic for a given (seed, config). No engine imports.
"""
from __future__ import annotations

import math
import random

import numpy as np
from shapely.geometry import Point, Polygon, box as sbox
from shapely.ops import unary_union

from .. import __version__
from ..ir.core import (CameraIntrinsics, Georef, GeneratorInfo, HeightfieldGeom, Meta, Node,
                       Physics, PrimitiveGeom, Semantic, Sensor, Transform, Trajectory,
                       Waypoint, WGS84Point, WorldSpec, Material)
from ..ir.extensions import (Junction, Lane, Lanelet2Info, Marking, RoadNetwork, RoadObject,
                             Roundabout, SignLight)
from ..ir.georef import PRESETS
from ..ir.geometry import resample_polyline
from ..ontology import default_ontology
from ..utils import derived_seed, fingerprint, quat_from_yaw

DEFAULTS = dict(
    kind="cross", approach_len=45.0, lane_width=3.5, lanes_per_dir=1,
    speed_limit_mps=8.33, sidewalk_width=3.0, curb_width=0.3, curb_height=0.15,
    terrain_amp=0.25, terrain_margin=10.0, roundabout_radius=12.0,
    buildings=(2, 6), trees=(4, 10), obstacles=(3, 8), georef="nwpu_changan",
)
DIRS = {"E": (1.0, 0.0), "N": (0.0, 1.0), "W": (-1.0, 0.0), "S": (0.0, -1.0)}
OPP = {"E": "W", "W": "E", "N": "S", "S": "N"}
ARMS = {"cross": ["E", "N", "W", "S"], "tee": ["E", "W", "S"],
        "straight": ["E", "W"], "roundabout": ["E", "N", "W", "S"]}
ROAD_TOP = 0.0
SLAB_T = 0.08


def _circle(cx, cy, r, n=64):
    return [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _bezier(p0, p1, p2, step=0.5):
    p0, p1, p2 = map(lambda p: np.asarray(p, float), (p0, p1, p2))
    approx = np.linalg.norm(p1 - p0) + np.linalg.norm(p2 - p1)
    n = max(int(math.ceil(approx / step)), 2)
    t = np.linspace(0, 1, n + 1)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2


def _yaw_of(d):
    return math.atan2(d[1], d[0])


class _Builder:
    def __init__(self):
        self.nodes: list[Node] = []
        self._inst = 0

    def add(self, nid, geom, cls, t=(0, 0, 0), yaw=0.0, pitch=0.0, material=None, friction=0.8, tags=None):
        self._inst += 1
        q = quat_from_yaw(yaw)
        if abs(pitch) > 1e-9:
            from ..utils import quat_mul
            qp = np.array([math.cos(pitch / 2), 0.0, math.sin(pitch / 2), 0.0])
            q = quat_mul(q, qp)
        self.nodes.append(Node(
            id=nid, transform=Transform(t=tuple(float(v) for v in t), r_quat=tuple(float(v) for v in q)),
            geometry=geom, semantic=Semantic(cls=cls, instance_id=self._inst),
            physics=Physics(friction=friction), material=material, tags=list(tags or [])))
        return nid

    def box(self, nid, cx, cy, top_z, sx, sy, sz, cls, yaw=0.0, pitch=0.0, material=None, friction=0.8, tags=None):
        return self.add(nid, PrimitiveGeom(shape="box", size=(sx, sy, sz)), cls,
                        t=(cx, cy, top_z - sz / 2), yaw=yaw, pitch=pitch, material=material,
                        friction=friction, tags=tags)

    def prism(self, nid, polygon, holes, base_z, height, cls, material=None, friction=0.8):
        return self.add(nid, PrimitiveGeom(shape="prism", polygon=[tuple(p) for p in polygon],
                                           holes=[[tuple(p) for p in h] for h in holes], height=height),
                        cls, t=(0, 0, base_z), material=material, friction=friction)

    def cylinder(self, nid, cx, cy, base_z, r, h, cls, material=None):
        return self.add(nid, PrimitiveGeom(shape="cylinder", radius=r, height=h), cls,
                        t=(cx, cy, base_z + h / 2), material=material)


def generate(config: dict, seed: int, world_id: str = "world") -> tuple[WorldSpec, dict, dict]:
    cfg = {**DEFAULTS, **config}
    kind = cfg["kind"]
    if kind not in ARMS:
        raise ValueError(f"kind must be one of {sorted(ARMS)}")
    if cfg["lanes_per_dir"] != 1:
        raise ValueError("M1 supports lanes_per_dir == 1")
    rng = random.Random(derived_seed("road", seed, kind))
    w = float(cfg["lane_width"])
    J = w  # half road width (one lane per direction)
    L = float(cfg["approach_len"])
    if L < J + 15:
        raise ValueError("approach_len too short")
    cw, ch = float(cfg["curb_width"]), float(cfg["curb_height"])
    speed = float(cfg["speed_limit_mps"])
    arms = ARMS[kind]
    b = _Builder()
    lanes: dict[str, Lane] = {}
    markings: list[Marking] = []
    curb_ids: list[str] = []
    sidewalk_ids: list[str] = []
    sign_refs: list[SignLight] = []
    obstacle_refs: list[RoadObject] = []

    grade_amp = float(cfg.get("road_grade_amp", 0.0))
    n_bumps = int(cfg.get("speed_bumps", 0))
    n_potholes = int(cfg.get("potholes", 0))
    has_profile = (grade_amp > 0.0 or n_potholes > 0) and kind != "roundabout"

    # ---- road slabs -------------------------------------------------------
    if kind == "roundabout":
        r_island = float(cfg["roundabout_radius"])
        r_outer = r_island + w
        r_c = r_island + w / 2
        r0 = r_outer
        b.prism("road_ring", _circle(0, 0, r_outer), [_circle(0, 0, r_island)], -SLAB_T, SLAB_T, "road", "asphalt")
    else:
        r0 = J
        b.box("road_junction", 0, 0, ROAD_TOP, 2 * J, 2 * J, SLAB_T, "road", material="asphalt")

    def arm_z(s: float) -> float:
        if grade_amp <= 0.0:
            return ROAD_TOP
        s0, s1 = r0 + 8.0, L - 2.0
        if s <= s0 or s >= s1 or s1 <= s0:
            return ROAD_TOP
        u = (s - s0) / (s1 - s0)
        return ROAD_TOP + grade_amp * 0.5 * (1.0 - math.cos(2.0 * math.pi * u))

    pothole_specs: list[tuple[str, float, float]] = []
    if n_potholes > 0 and kind != "roundabout":
        for pi in range(n_potholes):
            arm_p = arms[pi % len(arms)]
            s_p = r0 + 18.0 + (pi // len(arms)) * 18.0
            if s_p + 2.0 < L - 4.0:
                lat_p = (-w / 2) if (pi % 2 == 0) else (w / 2)
                pothole_specs.append((arm_p, s_p, lat_p))
    for a in arms:
        d = DIRS[a]
        r_vec = (d[1], -d[0])
        # slab extends 1 m past the lane end (road continues off-site); roundabout
        # arms also reach 3 m inward so entry/exit curves stay on pavement at the mouth
        inner = r0 - 3.0 if kind == "roundabout" else r0
        if not has_profile:
            b.box(f"road_{a}", d[0] * (inner + L + 1.0) / 2, d[1] * (inner + L + 1.0) / 2, ROAD_TOP,
                  L + 1.0 - inner, 2 * J, SLAB_T, "road", yaw=_yaw_of(d), material="asphalt")
        else:
            # Segmented 2 m sloped slabs with optional physical recessed potholes.
            arm_phs = [ph for ph in pothole_specs if ph[0] == a]
            step = 2.0
            s_cur = inner
            seg_i = 0
            while s_cur < L + 1.0 - 1e-6:
                s_nxt = min(L + 1.0, s_cur + step)
                s_mid = 0.5 * (s_cur + s_nxt)
                seg_len = s_nxt - s_cur
                z0, z1 = arm_z(s_cur), arm_z(s_nxt)
                z_mid = 0.5 * (z0 + z1)
                pitch = -math.atan2(z1 - z0, seg_len)
                seg_surf_len = math.hypot(seg_len, z1 - z0) + 0.04
                hit_ph = next((ph for ph in arm_phs if abs(ph[1] - s_mid) <= step * 0.55), None)
                if hit_ph is None:
                    cx, cy = d[0] * s_mid, d[1] * s_mid
                    b.box(f"road_{a}_{seg_i}", cx, cy, z_mid, seg_surf_len, 2 * J, SLAB_T,
                          "road", yaw=_yaw_of(d), pitch=pitch, material="asphalt")
                else:
                    # Split transversely around the recessed 1.5 m wide x 0.11 m deep pothole pit.
                    _, _, lat_c = hit_ph
                    ph_half = min(0.75, w * 0.38)
                    lat_lo, lat_hi = max(-J + 0.1, lat_c - ph_half), min(J - 0.1, lat_c + ph_half)
                    bands = [
                        ("L", -J, lat_lo, z_mid, None),
                        ("pit", lat_lo, lat_hi, z_mid - 0.11, ["pothole", "traversability_hazard"]),
                        ("R", lat_hi, J, z_mid, None),
                    ]
                    for tag_b, y0, y1, z_top, tags_b in bands:
                        bw = y1 - y0
                        if bw < 0.05:
                            continue
                        lat_m = 0.5 * (y0 + y1)
                        cx = d[0] * s_mid + r_vec[0] * lat_m
                        cy = d[1] * s_mid + r_vec[1] * lat_m
                        b.box(f"road_{a}_{seg_i}_{tag_b}", cx, cy, z_top, seg_surf_len, bw, SLAB_T,
                              "road", yaw=_yaw_of(d), pitch=pitch, material="asphalt", tags=tags_b)
                s_cur = s_nxt
                seg_i += 1

    # Optional physical 3D speed bumps across approach arms (TerrainGrid 3.0 & suspension test)
    if n_bumps > 0 and kind != "roundabout":
        for bi in range(n_bumps):
            arm_b = arms[bi % len(arms)]
            s_b = r0 + 12.0 + (bi // len(arms)) * 20.0
            if s_b + 1.0 < L - 3.0:
                d = DIRS[arm_b]
                zb = arm_z(s_b)
                b.box(f"speed_bump_{bi}", d[0] * s_b, d[1] * s_b, zb + 0.085,
                      0.65, 2 * J - 0.25, 0.085, "road", yaw=_yaw_of(d),
                      material="sign", friction=0.85, tags=["speed_bump", "traversability_hazard"])

    # ---- approach lanes ----------------------------------------------------
    def add_lane(lid, pts, junction=None, turn=None, arm_dir=None):
        if arm_dir is not None and grade_amp > 0.0:
            ad = np.asarray(arm_dir, float)
            pts3 = [(float(p[0]), float(p[1]), arm_z(float(p[0] * ad[0] + p[1] * ad[1]))) for p in pts]
        else:
            pts3 = [(float(p[0]), float(p[1]), ROAD_TOP) for p in pts]
        lanes[lid] = Lane(id=lid, centerline=pts3, width_m=w, speed_limit_mps=speed,
                          junction=junction, turn_direction=turn)

    for a in arms:
        d = np.array(DIRS[a]); r = np.array([d[1], -d[0]])
        off_in, off_out = -r * w / 2, r * w / 2
        if kind != "roundabout":
            add_lane(f"{a}_in", resample_polyline([d * L + off_in, d * r0 + off_in], 1.0), arm_dir=d)
            add_lane(f"{a}_out", resample_polyline([d * r0 + off_out, d * L + off_out], 1.0), arm_dir=d)

    junctions: list[Junction] = []
    if kind == "roundabout":
        theta = {a: math.atan2(DIRS[a][1], DIRS[a][0]) for a in arms}
        merge = {a: theta[a] + math.radians(15) for a in arms}
        diverge = {a: theta[a] - math.radians(15) for a in arms}
        ring_ids = {}
        mouth_ids = {}
        for i, a in enumerate(arms):
            nxt = arms[(i + 1) % len(arms)]
            a0, a1 = merge[a], diverge[nxt]
            while a1 <= a0:
                a1 += 2 * math.pi
            n = max(int(math.ceil(r_c * (a1 - a0) / 0.5)), 2)
            ang = np.linspace(a0, a1, n + 1)
            pts = [(r_c * math.cos(t), r_c * math.sin(t)) for t in ang]
            rid = f"ring_{a}"
            ring_ids[a] = rid
            add_lane(rid, pts, junction="J1")
            # Continuous 30-deg mouth arc bridging diverge[a] -> merge[a] so full-ring
            # Lanelet2 RoutingGraph traversal has zero geometric gap.
            m0, m1 = diverge[a], merge[a]
            while m1 <= m0:
                m1 += 2 * math.pi
            nm = max(int(math.ceil(r_c * (m1 - m0) / 0.5)), 2)
            mang = np.linspace(m0, m1, nm + 1)
            mpts = [(r_c * math.cos(t), r_c * math.sin(t)) for t in mang]
            mid = f"ring_mouth_{a}"
            mouth_ids[a] = mid
            add_lane(mid, mpts, junction="J1")
        for a in arms:
            d = np.array(DIRS[a]); r = np.array([d[1], -d[0]])
            off_in, off_out = -r * w / 2, r * w / 2
            gate_in = d * r0 + off_in
            p_ring = np.array([r_c * math.cos(merge[a]), r_c * math.sin(merge[a])])
            tan_in = np.array([-math.sin(merge[a]), math.cos(merge[a])])
            merge_curve = _bezier(gate_in, p_ring - tan_in * 3.0, p_ring)
            pts_in = np.vstack([resample_polyline([d * L + off_in, gate_in], 1.0)[:-1], merge_curve])
            add_lane(f"{a}_in", pts_in)
            p_div = np.array([r_c * math.cos(diverge[a]), r_c * math.sin(diverge[a])])
            tan = np.array([-math.sin(diverge[a]), math.cos(diverge[a])])
            gate_out = d * r0 + off_out
            div_curve = _bezier(p_div, p_div + tan * 4.0, gate_out)
            pts_out = np.vstack([div_curve[:-1], resample_polyline([gate_out, d * L + off_out], 1.0)])
            add_lane(f"{a}_out", pts_out)
        for i, a in enumerate(arms):
            nxt = arms[(i + 1) % len(arms)]
            lanes[f"{a}_in"].successors = [ring_ids[a]]
            lanes[ring_ids[a]].predecessors = [f"{a}_in", mouth_ids[a]]
            lanes[ring_ids[a]].successors = [mouth_ids[nxt], f"{nxt}_out"]
            lanes[mouth_ids[nxt]].predecessors = [ring_ids[a]]
            lanes[mouth_ids[nxt]].successors = [ring_ids[nxt]]
            lanes[f"{nxt}_out"].predecessors = [ring_ids[a]]
        junctions.append(Junction(id="J1", kind="roundabout", polygon=_circle(0, 0, r_outer),
                                  roundabout=Roundabout(center=(0.0, 0.0), radius_m=r_island,
                                                        entries=[f"{a}_in" for a in arms])))
        # central island + curbs
        b.prism("island_grass", _circle(0, 0, r_island - cw), [], 0.0, ch, "grass", "grass")
        curb_ids.append(b.prism("curb_island", _circle(0, 0, r_island), [_circle(0, 0, r_island - cw)],
                                0.0, ch, "curb_border", "concrete"))
    else:
        for a in arms:
            for c in arms:
                if c == a:
                    continue
                lid = f"{a}in_{c}out"
                p0 = np.array(lanes[f"{a}_in"].centerline[-1][:2])
                p2 = np.array(lanes[f"{c}_out"].centerline[0][:2])
                if c == OPP[a]:
                    pts = resample_polyline([p0, p2], 1.0)
                    turn = "straight"
                else:
                    hin = -np.array(DIRS[a]); hout = np.array(DIRS[c])
                    # control point: intersection of the two heading lines
                    mat = np.column_stack([hin, -hout])
                    ts = np.linalg.solve(mat, p2 - p0)
                    ctrl = p0 + ts[0] * hin
                    pts = _bezier(p0, ctrl, p2)
                    turn = "left" if float(hin[0] * hout[1] - hin[1] * hout[0]) > 0 else "right"
                add_lane(lid, pts, junction="J1", turn=turn)
                lanes[f"{a}_in"].successors.append(lid)
                lanes[lid].predecessors = [f"{a}_in"]
                lanes[lid].successors = [f"{c}_out"]
                lanes[f"{c}_out"].predecessors.append(lid)
        jkind = {"cross": "cross", "tee": "tee", "straight": "straight"}[kind]
        junctions.append(Junction(id="J1", kind=jkind,
                                  polygon=[(-J, -J), (J, -J), (J, J), (-J, J)]))

    # ---- markings ----------------------------------------------------------
    for a in arms:
        d = np.array(DIRS[a]); r = np.array([d[1], -d[0]])
        yaw = _yaw_of(d)

        def strip(nid, along0, along1, lat0, lat1, cls, top=0.012, thick=0.012):
            c_along, c_lat = (along0 + along1) / 2, (lat0 + lat1) / 2
            cx, cy = d * c_along + r * c_lat
            z_off = arm_z(c_along) if grade_amp > 0.0 else ROAD_TOP
            b.box(nid, cx, cy, z_off + top, along1 - along0, lat1 - lat0, thick, cls, yaw=yaw, material="marking")

        def wp(along, lat):
            p = d * along + r * lat
            return (float(p[0]), float(p[1]))

        for side, tag in ((1, "L"), (-1, "R")):
            lat = side * (J - 0.15)
            if grade_amp <= 0.0:
                strip(f"edge_{a}_{tag}", r0 + 0.3, L - 0.3, lat - 0.06, lat + 0.06, "road_marking")
            else:
                s_e = r0 + 0.3
                ek = 0
                while s_e < L - 0.3 - 1e-6:
                    s_e2 = min(L - 0.3, s_e + 4.0)
                    strip(f"edge_{a}_{tag}_{ek}", s_e, s_e2, lat - 0.06, lat + 0.06, "road_marking")
                    s_e = s_e2
                    ek += 1
            markings.append(Marking(kind="solid", polyline=[wp(r0 + 0.3, lat), wp(L - 0.3, lat)],
                                    node_ref=f"edge_{a}_{tag}" if grade_amp <= 0.0 else f"edge_{a}_{tag}_0"))
        if True:
            k = 0
            s = r0 + 4.0
            while s + 3.0 < L - 1.0:
                strip(f"dash_{a}_{k}", s, s + 3.0, -0.075, 0.075, "road_marking")
                markings.append(Marking(kind="dashed", polyline=[wp(s, 0), wp(s + 3.0, 0)],
                                        node_ref=f"dash_{a}_{k}"))
                s += 6.0; k += 1
        # crosswalk band just outside the junction / ring
        cw0, cw1 = r0 + 0.6, r0 + 2.4
        k = 0
        lat = -J + 0.3
        while lat + 0.45 < J - 0.2:
            strip(f"zebra_{a}_{k}", cw0, cw1, lat, lat + 0.45, "crosswalk")
            lat += 0.85; k += 1
        markings.append(Marking(kind="crosswalk",
                                polyline=[wp(cw0, -J + 0.2), wp(cw1, -J + 0.2), wp(cw1, J - 0.2), wp(cw0, J - 0.2)]))
        # stop line on the inbound half, behind the crosswalk
        strip(f"stop_{a}", r0 + 3.0, r0 + 3.3, -J + 0.2, -0.15, "road_marking")
        markings.append(Marking(kind="stop_line", polyline=[wp(r0 + 3.15, -J + 0.2), wp(r0 + 3.15, -0.15)],
                                node_ref=f"stop_{a}"))

    # ---- sidewalk blocks + closed curb rings --------------------------------
    area = sbox(-L, -L, L, L)
    arm_rects = []
    for a in arms:
        d = DIRS[a]
        if d[0] != 0:
            x0, x1 = sorted([d[0] * r0, d[0] * L])
            arm_rects.append(sbox(x0, -J, x1, J))
        else:
            y0, y1 = sorted([d[1] * r0, d[1] * L])
            arm_rects.append(sbox(-J, y0, J, y1))
    cuts = list(arm_rects)
    if kind == "roundabout":
        cuts.append(Point(0, 0).buffer(r_outer + cw, quad_segs=64))
        # widen the arm openings inward so entry/exit curves never graze the outer curb
        mouth_rects = []
        for a in arms:
            d = DIRS[a]
            if d[0] != 0:
                x0, x1 = sorted([d[0] * (r0 - 3.0), d[0] * L])
                mouth_rects.append(sbox(x0, -J, x1, J))
            else:
                y0, y1 = sorted([d[1] * (r0 - 3.0), d[1] * L])
                mouth_rects.append(sbox(-J, y0, J, y1))
        outer_ring = Point(0, 0).buffer(r_outer + cw, quad_segs=64).difference(
            Point(0, 0).buffer(r_outer, quad_segs=64)).difference(unary_union(mouth_rects))
        for i, seg in enumerate(getattr(outer_ring, "geoms", [outer_ring])):
            curb_ids.append(b.prism(f"curb_ring_{i}", list(seg.exterior.coords)[:-1], [], 0.0, ch,
                                    "curb_border", "concrete"))
    else:
        cuts.append(sbox(-J, -J, J, J))
    blocks = area.difference(unary_union(cuts))
    block_polys = [g for g in getattr(blocks, "geoms", [blocks]) if g.area > 1.0]
    for i, poly in enumerate(block_polys):
        outer = list(poly.exterior.coords)[:-1]
        sidewalk_ids.append(b.prism(f"sidewalk_{i}", outer, [], 0.0, ch, "sidewalk", "concrete", friction=0.9))
        inner = poly.buffer(-cw)
        holes = [list(inner.exterior.coords)[:-1]] if not inner.is_empty and inner.area > 0.5 else []
        curb_ids.append(b.prism(f"curb_{i}", outer, holes, 0.0, ch, "curb_border", "concrete"))

    # ---- buildings / trees / obstacles / signs ------------------------------
    placed: list[Polygon] = []

    def place(poly: Polygon, setback: float, size_fn, tries=80):
        zone = poly.buffer(-setback)
        if zone.is_empty:
            return None
        minx, miny, maxx, maxy = zone.bounds
        for _ in range(tries):
            x = rng.uniform(minx, maxx); y = rng.uniform(miny, maxy)
            fp = size_fn(x, y)
            if fp is not None and zone.contains(fp) and not any(fp.intersects(p) for p in placed):
                placed.append(fp)
                return x, y, fp
        return None

    nb = rng.randint(*cfg["buildings"])
    for i in range(nb):
        poly = block_polys[i % len(block_polys)]
        sx, sy = rng.uniform(6, 10), rng.uniform(6, 10)
        got = place(poly, 2.5 + max(sx, sy) / 2, lambda x, y: sbox(x - sx / 2, y - sy / 2, x + sx / 2, y + sy / 2))
        if got:
            x, y, _ = got
            h = rng.uniform(6, 15)
            b.box(f"building_{i}", x, y, ch + h, sx, sy, h, "building", material="building", friction=0.7)
    nt = rng.randint(*cfg["trees"])
    for i in range(nt):
        poly = block_polys[i % len(block_polys)]
        rad = rng.uniform(0.9, 1.4)
        got = place(poly, 1.2 + rad, lambda x, y: Point(x, y).buffer(rad))
        if got:
            x, y, _ = got
            h = rng.uniform(3.5, 5.5)
            b.cylinder(f"tree_{i}_trunk", x, y, ch, 0.12, 1.0, "tree", "tree")
            b.cylinder(f"tree_{i}", x, y, ch + 1.0, rad, h - 1.0, "tree", "tree")
    no = rng.randint(*cfg["obstacles"])
    for i in range(no):
        poly = block_polys[i % len(block_polys)]
        sx, sy = rng.uniform(0.8, 2.0), rng.uniform(0.8, 2.0)
        got = place(poly, 0.6 + max(sx, sy) / 2, lambda x, y: sbox(x - sx / 2, y - sy / 2, x + sx / 2, y + sy / 2))
        if got:
            x, y, _ = got
            h = rng.uniform(0.5, 1.2)
            nid = b.box(f"obstacle_{i}", x, y, ch + h, sx, sy, h, "obstacle", material="obstacle", friction=0.6)
            obstacle_refs.append(RoadObject(node_ref=nid))
    for a in arms:
        d = np.array(DIRS[a]); r = np.array([d[1], -d[0]])
        along = r0 + (4.0 if kind == "roundabout" else 3.4)
        lat = -(J + (0.8 if kind == "roundabout" else 0.6))
        p = d * along + r * lat
        if not any(poly.contains(Point(p)) for poly in block_polys):
            continue
        b.cylinder(f"sign_{a}_pole", p[0], p[1], ch, 0.05, 2.0, "traffic_sign", "sign")
        nid = b.box(f"sign_{a}", p[0], p[1], ch + 2.3, 0.6, 0.06, 0.6, "traffic_sign",
                    yaw=_yaw_of(d), material="sign")
        sign_refs.append(SignLight(node_ref=nid, regulatory="stop"))

    # ---- terrain heightfield with Terrain-Road Carve -------------------------
    margin = float(cfg["terrain_margin"])
    E = L + margin
    n = 257
    res = 2 * E / (n - 1)
    xs = np.linspace(-E, E, n)
    X, Y = np.meshgrid(xs, xs)  # row index -> y increasing (row 0 = south)
    amp = float(cfg["terrain_amp"])
    f1, f2, f3 = rng.uniform(0.04, 0.12), rng.uniform(0.04, 0.12), rng.uniform(0.02, 0.06)
    p1, p2, p3 = rng.uniform(0, 6.28), rng.uniform(0, 6.28), rng.uniform(0, 6.28)
    h = amp * (0.6 * np.sin(X * f1 + p1) * np.cos(Y * f2 + p2) + 0.4 * np.sin((X + Y) * f3 + p3))
    carve = rng.uniform(0.05, 0.10)
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    grid_tf = from_origin(-E, E, res, res)
    world_tmp = WorldSpec(meta=Meta(id="tmp", name="tmp", generator=GeneratorInfo(
        name="argus.road", version=__version__, seed=seed, params_hash="tmp")),
        ontology=default_ontology(), nodes=b.nodes or [Node(id="dummy")])
    for node in b.nodes:
        if node.semantic is None or node.semantic.cls not in ("road", "sidewalk", "curb_border", "grass"):
            continue
        from ..ir.geometry import node_footprint, node_z_range
        fp = node_footprint(world_tmp, node)
        zr = node_z_range(world_tmp, node)
        if fp is None or zr is None or fp.is_empty:
            continue
        pad_fp = fp.buffer(res * 1.5) if node.semantic.cls == "road" else fp
        mask = rasterize([(pad_fp, 1)], out_shape=(n, n), transform=grid_tf, fill=0, dtype=np.uint8)[::-1].astype(bool)
        h[mask] = np.minimum(h[mask], zr[1] - carve)
    b.add("terrain", HeightfieldGeom(file="attachments/terrain.f32.npy", size=(2 * E, 2 * E), rows=n, cols=n),
          "grass", material="grass", friction=0.9)

    # ---- ego trajectory + camera --------------------------------------------
    if kind == "roundabout":
        route = ["W_in", "ring_W", "S_out"]
    else:
        route = ["W_in", "Win_Eout", "E_out"]
    pts = []
    for lid in route:
        cl = [tuple(p) for p in lanes[lid].centerline]
        pts.extend(cl if not pts else cl[1:])
    pts = np.asarray(pts, float)
    dist = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    wps = []
    for i, p in enumerate(pts):
        tangent = pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)]
        yaw = math.atan2(tangent[1], tangent[0])
        wps.append(Waypoint(t_s=float(dist[i] / speed), t=tuple(p + np.array([0, 0, 0.0])),
                            r_quat=tuple(quat_from_yaw(yaw)), speed_mps=speed))
    ego_yaw = math.atan2((pts[1] - pts[0])[1], (pts[1] - pts[0])[0])
    b.box("ego", pts[0][0], pts[0][1], 1.5, 4.2, 1.8, 1.5, "vehicle", yaw=ego_yaw, material="vehicle")
    sensors = [Sensor(id="cam_front", intrinsics=CameraIntrinsics(width=1920, height=1080, fx=960, fy=960,
                      cx=960, cy=540), mount_node="ego", mount_t=(1.5, 0.0, 1.2))]
    trajectories = [Trajectory(id="route_a", waypoints=wps)]

    # ---- georef + assembly ---------------------------------------------------
    gcfg = cfg["georef"]
    if isinstance(gcfg, str):
        g = PRESETS[gcfg]
        georef = Georef(origin_wgs84=WGS84Point(lat=g["lat"], lon=g["lon"], alt_m=g["alt_m"]),
                        utm_zone=g["utm_zone"], utm_north=g["utm_north"], epsg=g["epsg"])
    else:
        georef = Georef.model_validate(gcfg)
    materials = [
        Material(id="asphalt", base_color=(0.22, 0.22, 0.24)),
        Material(id="concrete", base_color=(0.62, 0.62, 0.60)),
        Material(id="marking", base_color=(0.92, 0.92, 0.90)),
        Material(id="grass", base_color=(0.35, 0.55, 0.30)),
        Material(id="building", base_color=(0.55, 0.50, 0.45)),
        Material(id="tree", base_color=(0.18, 0.38, 0.18)),
        Material(id="obstacle", base_color=(0.80, 0.40, 0.10)),
        Material(id="sign", base_color=(0.80, 0.80, 0.10)),
        Material(id="vehicle", base_color=(0.10, 0.20, 0.55)),
    ]
    rn = RoadNetwork(lanes=list(lanes.values()), junctions=junctions, curbs=curb_ids,
                     sidewalks=sidewalk_ids, markings=markings, signs_lights=sign_refs,
                     obstacles=obstacle_refs, lanelet2=Lanelet2Info(projector=georef.projector))
    params_hash = fingerprint(cfg)
    world = WorldSpec(
        meta=Meta(id=world_id, name=f"road_{kind}_{seed}",
                  generator=GeneratorInfo(name="argus.road", version=__version__, seed=seed,
                                          params_hash=params_hash)),
        georef=georef, ontology=default_ontology(), materials=materials, nodes=b.nodes,
        sensors=sensors, trajectories=trajectories,
        extensions={"road_network": rn.model_dump(mode="json")})
    attachments = {"attachments/terrain.f32.npy": h.astype(np.float32)}
    provenance = {"config": cfg, "carve_depth_m": carve}
    return world, attachments, provenance
