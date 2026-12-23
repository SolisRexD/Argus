"""Multi-block urban PCG (M4a). Pure IR; no engine/GPU dependencies.

A macro road graph drives standard road_network/1.0, closed city blocks drive
parcel subdivision and a small building split grammar. Street filling consumes
M3a Binder + LayoutSolver; all ArtLibrary references remain portable.
"""
from __future__ import annotations

import math
import random
from pathlib import Path

import numpy as np
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box as sbox
from shapely.ops import split, unary_union

from .. import __version__
from ..catalog.binder import Binder, SemanticSlot
from ..ir.core import (AssetGeom, AssetRef, CameraIntrinsics, Environment, GeneratorInfo, Georef,
                       HeightfieldGeom, Material, Meta, Node, PrimitiveGeom, Semantic, Sensor,
                       Socket, Transform, Trajectory, Waypoint, WGS84Point, WorldSpec)
from ..ir.extensions import (BuildingLot, CityBlock, Junction, Lane, Lanelet2Info, Marking,
                             RoadNetwork, RoadObject, RoofSurface, SignLight, UrbanBlock, UrbanParcel)
from ..ir.georef import PRESETS
from ..ir.geometry import node_footprint, node_z_range, resample_polyline
from ..ontology import default_ontology
from ..pcg.layout import LayoutSolver, PlaceRequest, SupportSurface
from ..utils import derived_seed, fingerprint, quat_from_yaw
from .road import SLAB_T, _bezier, _Builder

DEFAULTS = dict(nx=2, ny=2, block_size=(42.0, 38.0), jitter_m=0.0, lane_width=3.5,
                speed_limit_mps=8.33, sidewalk_width=3.0, curb_width=0.3, curb_height=0.15,
                terrain_amp=0.12, terrain_margin=10.0, parcel_depth=1, vegetation_per_block=3,
                props_per_block=3, georef="nwpu_changan")


def _poly(poly):
    return [tuple(map(float, p)) for p in poly.exterior.coords[:-1]]


def _subdivide(poly, depth, min_area=70.0):
    if depth <= 0 or poly.area < min_area * 2:
        return [poly]
    rect = poly.minimum_rotated_rectangle
    c = list(rect.exterior.coords)[:4]
    edges = [(np.linalg.norm(np.array(c[i]) - np.array(c[(i + 1) % 4])), i) for i in range(4)]
    _, i = max(edges)
    u = np.array(c[(i + 1) % 4]) - np.array(c[i])
    u /= np.linalg.norm(u)
    normal = np.array([-u[1], u[0]])
    ctr = np.array(poly.centroid.coords[0])
    line = LineString([ctr - normal * 200, ctr + normal * 200])
    parts = [g for g in split(poly, line).geoms if g.area > min_area * 0.45]
    if len(parts) < 2:
        return [poly]
    out = []
    for part in parts:
        out.extend(_subdivide(part, depth - 1, min_area))
    return out


def _rect_params(poly):
    rect = poly.minimum_rotated_rectangle
    c = np.array(rect.exterior.coords[:4])
    lens = [np.linalg.norm(c[(i + 1) % 4] - c[i]) for i in range(4)]
    i = int(np.argmax(lens))
    u = c[(i + 1) % 4] - c[i]
    return tuple(rect.centroid.coords[0]), (float(lens[i]), float(lens[(i + 1) % 4])), float(math.atan2(u[1], u[0]))


def _ref_for(a):
    return AssetRef(asset_id=a["asset_id"], root_var=a.get("root_var"), rel_path=a.get("rel_path"),
                    content_hash=next((f.get("sha256") for f in a.get("files", [])
                                       if f["path"].endswith(a.get("primary_file") or "\0")), None),
                    dimensions_m=tuple(a["dimensions_m"]) if a.get("dimensions_m") else None,
                    mesh_rel_path=a.get("mesh_rel_path"),
                    pivot_offset=tuple(a.get("pivot_offset") or (0, 0, 0)))


def _choose(catalog, category, words):
    pool = [a for a in catalog.get("assets", []) if a.get("category") == category
            and a.get("license_tier") == "cc0"]
    for word in words:
        hit = next((a for a in pool if word in (a["asset_id"] + " " + " ".join(a.get("open_vocab", []))).lower()), None)
        if hit:
            return hit
    return pool[0] if pool else None


def generate(config: dict, seed: int, world_id: str = "urban") -> tuple[WorldSpec, dict, dict]:
    cfg = {**DEFAULTS, **config}
    nx, ny = int(cfg["nx"]), int(cfg["ny"])
    if nx < 1 or ny < 1:
        raise ValueError("nx/ny must be positive")
    rng = random.Random(derived_seed("urban", seed))
    b = _Builder()
    w = float(cfg["lane_width"]); J = w
    bw, bh = map(float, cfg["block_size"])
    px, py = bw + 2 * J, bh + 2 * J
    speed = float(cfg["speed_limit_mps"])
    ch, cw, sw = float(cfg["curb_height"]), float(cfg["curb_width"]), float(cfg["sidewalk_width"])
    centers = {}
    for i in range(nx + 1):
        for j in range(ny + 1):
            x = (i - nx / 2) * px; y = (j - ny / 2) * py
            jit = float(cfg["jitter_m"])
            if 0 < i < nx: x += rng.uniform(-jit, jit)
            if 0 < j < ny: y += rng.uniform(-jit, jit)
            centers[(i, j)] = np.array([x, y])
    edges = []
    for i, j in centers:
        for di, dj in ((1, 0), (0, 1)):
            q = (i + di, j + dj)
            if q in centers: edges.append(((i, j), q))

    # Road slabs and graph intersections.
    for (i, j), p in centers.items():
        b.box(f"road_junction_{i}_{j}", *p, 0.0, 2 * J, 2 * J, SLAB_T, "road", material="asphalt")
    lanes = {}
    directed = {}
    for ei, (a, c) in enumerate(edges):
        pa, pc = centers[a], centers[c]
        d = (pc - pa) / np.linalg.norm(pc - pa); r = np.array([d[1], -d[0]])
        length = float(np.linalg.norm(pc - pa))
        mid = (pa + pc) / 2
        b.box(f"road_edge_{ei}", *mid, 0.0, length, 2 * J, SLAB_T, "road",
              yaw=math.atan2(d[1], d[0]), material="asphalt")
        for src, dst, dd, rr in ((a, c, d, r), (c, a, -d, -r)):
            p0 = centers[src] + dd * J + rr * w / 2
            p1 = centers[dst] - dd * J + rr * w / 2
            lid = f"edge_{src[0]}_{src[1]}__{dst[0]}_{dst[1]}"
            pts = [(float(p[0]), float(p[1]), 0.0) for p in resample_polyline([p0, p1], 1.0)]
            lanes[lid] = Lane(id=lid, centerline=pts, width_m=w, speed_limit_mps=speed)
            directed[(src, dst)] = lid
        # Road edge lines + dashed centre line.
        for side, tag in ((1, "L"), (-1, "R")):
            off = r * side * (J - 0.15)
            p0, p1 = pa + d * (J + .3) + off, pc - d * (J + .3) + off
            line = resample_polyline([p0, p1], 1.0)
            markings_poly = [(float(p[0]), float(p[1])) for p in line]
            mid2 = (p0 + p1) / 2
            nid = b.box(f"edge_line_{ei}_{tag}", *mid2, .012, float(np.linalg.norm(p1 - p0)), .12, .012,
                        "road_marking", yaw=math.atan2(d[1], d[0]), material="marking")
        s = J + 4.0; k = 0
        while s + 3 < length - J - 1:
            p0, p1 = pa + d * s, pa + d * (s + 3)
            mid2 = (p0 + p1) / 2
            b.box(f"urban_dash_{ei}_{k}", *mid2, .012, 3.0, .15, .012, "road_marking",
                  yaw=math.atan2(d[1], d[0]), material="marking")
            s += 6; k += 1

    markings = []
    junctions = []
    for jid, src in enumerate(centers):
        neighbors = [c if a == src else a for a, c in edges if a == src or c == src]
        kind = "cross" if len(neighbors) == 4 else "tee" if len(neighbors) == 3 else "straight"
        p = centers[src]
        junctions.append(Junction(id=f"J_{src[0]}_{src[1]}", kind=kind,
                                  polygon=[(p[0] - J, p[1] - J), (p[0] + J, p[1] - J),
                                           (p[0] + J, p[1] + J), (p[0] - J, p[1] + J)]))
        # Incoming edge -> outgoing edge connectors, no U-turn.
        for prev in neighbors:
            incoming = lanes[directed[(prev, src)]]
            hin = (p - centers[prev]) / np.linalg.norm(p - centers[prev])
            for nxt in neighbors:
                if nxt == prev: continue
                outgoing = lanes[directed[(src, nxt)]]
                hout = (centers[nxt] - p) / np.linalg.norm(centers[nxt] - p)
                p0 = np.array(incoming.centerline[-1][:2]); p2 = np.array(outgoing.centerline[0][:2])
                if np.allclose(hin, hout, atol=1e-3):
                    pts = resample_polyline([p0, p2], 1.0)
                    turn = "straight"
                else:
                    mat = np.column_stack([hin, -hout])
                    det = float(np.linalg.det(mat))
                    if abs(det) > 1e-4:
                        ts = np.linalg.solve(mat, p2 - p0)
                        if ts[0] > 0.2 and ts[1] > 0.2:
                            ctrl = p0 + ts[0] * hin
                        else:
                            ctrl = 0.5 * (p0 + p2)
                    else:
                        ctrl = 0.5 * (p0 + p2)
                    pts = _bezier(p0, ctrl, p2)
                    turn = "left" if float(hin[0] * hout[1] - hin[1] * hout[0]) > 0 else "right"
                lid = f"turn_{prev[0]}_{prev[1]}__{src[0]}_{src[1]}__{nxt[0]}_{nxt[1]}"
                lanes[lid] = Lane(id=lid, centerline=[(float(q[0]), float(q[1]), 0.0) for q in pts],
                                  width_m=w, speed_limit_mps=speed, junction=f"J_{src[0]}_{src[1]}", turn_direction=turn)
                incoming.successors.append(lid); outgoing.predecessors.append(lid)
                lanes[lid].predecessors = [incoming.id]; lanes[lid].successors = [outgoing.id]
        # Crosswalk and stop line per arm.
        for ai, nxt in enumerate(neighbors):
            d = (centers[nxt] - p) / np.linalg.norm(centers[nxt] - p); r = np.array([d[1], -d[0]])
            yaw = math.atan2(d[1], d[0])
            def wp(along, lat):
                q = p + d * along + r * lat
                return (float(q[0]), float(q[1]))
            lat = -J + .3; k = 0
            while lat + .45 < J - .2:
                q = p + d * (J + 1.5) + r * (lat + .225)
                b.box(f"zebra_{jid}_{ai}_{k}", *q, .012, 1.8, .45, .012, "crosswalk", yaw=yaw, material="marking")
                lat += .85; k += 1
            markings.append(Marking(kind="crosswalk", polyline=[wp(J + .6, -J + .2), wp(J + 2.4, -J + .2),
                                                                 wp(J + 2.4, J - .2), wp(J + .6, J - .2)]))
            q = p + d * (J + 3.15) - r * (J / 2)
            nid = b.box(f"stop_{jid}_{ai}", *q, .012, .3, J - .35, .012, "road_marking", yaw=yaw, material="marking")
            markings.append(Marking(kind="stop_line", polyline=[wp(J + 3.15, -J + .2), wp(J + 3.15, -.15)], node_ref=nid))

    # Closed blocks -> sidewalk/curb -> parcel OBB subdivision -> split grammar.
    blocks, parcels, lots, roofs = [], [], [], []
    block_polys, building_forbidden = {}, {}
    for i in range(nx):
        for j in range(ny):
            bid = f"block_{i}_{j}"
            cell = Polygon([centers[(i, j)], centers[(i + 1, j)], centers[(i + 1, j + 1)], centers[(i, j + 1)]])
            poly = cell.buffer(-J, join_style=2)
            block_polys[bid] = poly
            b.prism(f"sidewalk_{bid}", _poly(poly), [], 0, ch, "sidewalk", "concrete", friction=.9)
            inner_curb = poly.buffer(-cw, join_style=2)
            holes = [_poly(inner_curb)] if not inner_curb.is_empty and inner_curb.area > .5 else []
            b.prism(f"curb_{bid}", _poly(poly), holes, 0, ch, "curb_border", "concrete")
            inner = poly.buffer(-sw, join_style=2)
            pieces = [inner] if inner.geom_type == "Polygon" else list(inner.geoms)
            pids = []
            for pi, base in enumerate(pieces):
                for si, part in enumerate(_subdivide(base, int(cfg["parcel_depth"]))):
                    pid = f"parcel_{i}_{j}_{pi}_{si}"
                    land_use = "green" if part.area <= 100 or (i + j + si) % 3 == 2 else "building"
                    parcels.append(UrbanParcel(parcel_id=pid, block_id=bid, polygon=_poly(part), land_use=land_use))
                    pids.append(pid)
                    if land_use == "green":
                        b.prism(f"green_{pid}", _poly(part), [], ch, .03, "grass", "grass")
                    if land_use != "building": continue
                    lot_poly = part.buffer(-1.0, join_style=2)
                    if lot_poly.is_empty or lot_poly.area < 45: continue
                    rect = lot_poly.minimum_rotated_rectangle
                    rect = affinity.scale(rect, xfact=.82, yfact=.82)
                    (x, y), (sx, sy), yaw = _rect_params(rect)
                    podium_h = rng.uniform(3.5, 5.0); tower_h = rng.uniform(7.0, 18.0)
                    podium = b.box(f"building_{pid}_podium", x, y, ch + podium_h, sx, sy, podium_h,
                                   "building", yaw=yaw, material="building")
                    tsx, tsy = sx * .72, sy * .72
                    tower = b.box(f"building_{pid}_tower", x, y, ch + podium_h + tower_h, tsx, tsy, tower_h,
                                  "building", yaw=yaw, material="building")
                    socket_poly = [(-tsx / 2, -tsy / 2), (tsx / 2, -tsy / 2), (tsx / 2, tsy / 2), (-tsx / 2, tsy / 2)]
                    b.nodes[-1].sockets = [Socket(name="top_surface", t=(0, 0, tower_h / 2), kind="support", polygon=socket_poly)]
                    lot_id = f"lot_{pid}"
                    lots.append(BuildingLot(lot_id=lot_id, parcel_id=pid, polygon=_poly(rect), podium_node=podium,
                                            tower_node=tower, height_m=podium_h + tower_h))
                    roof_poly = [tuple(np.array([x, y]) + np.array([[math.cos(yaw), -math.sin(yaw)],
                                                                   [math.sin(yaw), math.cos(yaw)]]) @ np.array(q)) for q in socket_poly]
                    roofs.append(RoofSurface(node_ref=tower, polygon=roof_poly, z=ch + podium_h + tower_h))
                    # Four real parapet segments, kept within the tower footprint.
                    c, s = math.cos(yaw), math.sin(yaw)
                    for k, (lx, ly, dx, dy) in enumerate(((0, -tsy / 2, tsx, .16), (0, tsy / 2, tsx, .16),
                                                          (-tsx / 2, 0, .16, tsy), (tsx / 2, 0, .16, tsy))):
                        b.box(f"parapet_{pid}_{k}", x + c * lx - s * ly, y + s * lx + c * ly,
                              ch + podium_h + tower_h + .55, dx, dy, 1.1, "building", yaw=yaw, material="building")
            blocks.append(CityBlock(block_id=bid, polygon=_poly(poly), parcel_ids=pids))
            building_forbidden[bid] = [lot.polygon for lot in lots
                                       if next(p for p in parcels if p.parcel_id == lot.parcel_id).block_id == bid]

    # Catalog-driven materials, vegetation and obstacles. Explicit low-confidence
    # opt-in is domain-local; license isolation remains mandatory CC0.
    import json
    cat_path = Path("catalog/catalog.json")
    catalog = json.loads(cat_path.read_text("utf8")) if cat_path.is_file() else {"assets": []}
    binder = Binder(catalog, profile="dev", overrides={"min_confidence": "low"})
    refs = {}
    for mat_id, words in (("asphalt", ("asphalt_01", "asphalt")), ("concrete", ("concrete",)),
                          ("building", ("concrete", "plaster", "brick"))):
        a = _choose(catalog, "texture_pbr", words)
        if a: refs[a["asset_id"]] = _ref_for(a)
    hdri = _choose(catalog, "hdri", ("urban", "parking", "courtyard"))
    if hdri: refs[hdri["asset_id"]] = _ref_for(hdri)
    obstacle_refs, sign_refs = [], []
    # Keep junction turn-lane sweeps out of block corner placement zones.
    from ..ir.geometry import lane_polygon
    turn_polys = [lane_polygon(l).buffer(0.25) for l in lanes.values() if l.junction is not None]
    lane_exclusion = unary_union(turn_polys) if turn_polys else Polygon()
    for bid, poly in block_polys.items():
        if not lane_exclusion.is_empty and lane_exclusion.intersects(poly):
            inter = poly.intersection(lane_exclusion)
            for g in getattr(inter, "geoms", [inter]):
                if g.geom_type == "Polygon" and g.area > 0.05 and g.area < poly.area * 0.25:
                    building_forbidden[bid].append(_poly(g))
        reqs, meta = [], []
        for k in range(int(cfg["vegetation_per_block"])):
            slot = SemanticSlot(slot_id=f"{bid}_veg_{k}", semantic_class="vegetation",
                                open_vocab=["shrub", "plant"],
                                size_range_m={"x": (4.0, 6.0), "y": (1.5, 2.5), "z": (1.0, 2.0)})
            bind, ref = binder.bind_ref(slot, rng); refs[ref.asset_id] = ref
            dims = ref.dimensions_m or ref.fallback.size
            sc = bind.scale or (1, 1, 1)
            fp = (max(.3, dims[0] * sc[0]), max(.3, dims[1] * sc[1]))
            rid = f"veg_{bid}_{k}"
            reqs.append(PlaceRequest(rid, fp, margin=.12)); meta.append((rid, "vegetation", bind, ref))
        for k in range(int(cfg["props_per_block"])):
            slot = SemanticSlot(slot_id=f"{bid}_barrier_{k}", semantic_class="barrier",
                                open_vocab=["road", "barrier"], size_range_m={"x": (1.0, 2.0)})
            bind, ref = binder.bind_ref(slot, rng); refs[ref.asset_id] = ref
            dims = ref.dimensions_m or ref.fallback.size; sc = bind.scale or (1, 1, 1)
            rid = f"barrier_{bid}_{k}"
            reqs.append(PlaceRequest(rid, (dims[0] * sc[0], dims[1] * sc[1]),
                                     [{"kind": "against_edge", "parallel": True}], margin=.08))
            meta.append((rid, "barrier", bind, ref))
        try:
            solved = LayoutSolver(SupportSurface(_poly(poly), z=ch, forbidden=building_forbidden[bid]),
                                  random.Random(derived_seed("urban-layout", seed, bid))).solve(reqs)
        except RuntimeError:
            # Keep the world usable with smaller demand, never violate collision constraints.
            solved = []
            for req in reqs[:max(1, len(reqs) // 2)]:
                try:
                    solved += LayoutSolver(SupportSurface(_poly(poly), z=ch, forbidden=building_forbidden[bid]),
                                           random.Random(derived_seed("urban-layout", seed, bid, req.req_id))).solve([req])
                except RuntimeError: pass
        by_req = {m[0]: m for m in meta}
        for pl in solved:
            rid, kind, bind, ref = by_req[pl.req_id]
            dims = ref.dimensions_m or ref.fallback.size; sc = bind.scale or (1, 1, 1)
            if kind == "vegetation":
                vocab = ref.asset_id.lower()
                cls = "bush" if any(t in vocab for t in ("shrub", "grass", "weed", "nettle")) else "tree"
            else: cls = "obstacle"
            geom = AssetGeom(asset_id=ref.asset_id) if bind.kind == "asset" else ref.fallback
            b._inst += 1
            b.nodes.append(Node(id=rid, transform=Transform(t=(pl.x, pl.y, ch + dims[2] * sc[2] / 2),
                                                            r_quat=tuple(quat_from_yaw(pl.yaw)), s=sc),
                                geometry=geom, material="tree" if cls in ("tree", "bush") else "obstacle",
                                semantic=Semantic(cls=cls, instance_id=b._inst,
                                                  open_vocab=[kind] + (["tree"] if cls == "tree" else []))))
            if kind == "barrier": obstacle_refs.append(RoadObject(node_ref=rid))

    # Carve DTM below every paved surface, exactly reusing M1's gate semantics.
    margin = float(cfg["terrain_margin"])
    allp = np.array(list(centers.values()))
    xmin, ymin = allp.min(axis=0) - J - margin; xmax, ymax = allp.max(axis=0) + J + margin
    E = max(xmax - xmin, ymax - ymin); cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    n = 385; xs = np.linspace(cx - E / 2, cx + E / 2, n); ys = np.linspace(cy - E / 2, cy + E / 2, n)
    X, Y = np.meshgrid(xs, ys); amp = float(cfg["terrain_amp"])
    h = amp * (np.sin(X * .08 + .3) * np.cos(Y * .07) + .4 * np.sin((X + Y) * .035))
    carve = rng.uniform(.05, .10); res = E / (n - 1)
    tf = from_origin(cx - E / 2, cy + E / 2, res, res)
    tmp = WorldSpec(meta=Meta(id="tmp", name="tmp", generator=GeneratorInfo(name="argus.urban", version=__version__,
                    seed=seed, params_hash="tmp")), ontology=default_ontology(), nodes=b.nodes)
    for node in list(b.nodes):
        if not node.semantic or node.semantic.cls not in ("road", "sidewalk", "curb_border", "grass"): continue
        fp, zr = node_footprint(tmp, node), node_z_range(tmp, node)
        if fp is None or zr is None or fp.is_empty: continue
        pad_fp = fp.buffer(res * 1.5) if node.semantic.cls == "road" else fp
        mask = rasterize([(pad_fp, 1)], out_shape=(n, n), transform=tf, fill=0, dtype=np.uint8)[::-1].astype(bool)
        h[mask] = np.minimum(h[mask], zr[1] - carve)
    if lanes:
        l_union = unary_union([lane_polygon(l).buffer(res * 1.5) for l in lanes.values()])
        lmask = rasterize([(l_union, 1)], out_shape=(n, n), transform=tf, fill=0, dtype=np.uint8)[::-1].astype(bool)
        h[lmask] = np.minimum(h[lmask], -carve)
    b.add("terrain", HeightfieldGeom(file="attachments/terrain.f32.npy", size=(E, E), rows=n, cols=n),
          "grass", material="grass", friction=.9)
    b.nodes[-1].transform.t = (cx, cy, 0)

    # Ego route on the bottom eastbound road; standard M2 observers consume it.
    route = next((l for l in lanes.values() if l.junction is None and abs(l.centerline[0][1] - l.centerline[-1][1]) < .1), None)
    pts = np.array(route.centerline, float); dist = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    wps = [Waypoint(t_s=float(dist[k] / speed), t=tuple(p), r_quat=tuple(quat_from_yaw(
           math.atan2((pts[min(k + 1, len(pts) - 1)] - pts[max(k - 1, 0)])[1],
                      (pts[min(k + 1, len(pts) - 1)] - pts[max(k - 1, 0)])[0]))), speed_mps=speed) for k, p in enumerate(pts)]
    b.box("ego", *pts[0][:2], 1.5, 4.2, 1.8, 1.5, "vehicle", material="vehicle")
    sensors = [Sensor(id="cam_front", intrinsics=CameraIntrinsics(width=1920, height=1080, fx=960, fy=960, cx=960, cy=540),
                      mount_node="ego", mount_t=(1.5, 0, 1.2))]
    g = PRESETS[cfg["georef"]] if isinstance(cfg["georef"], str) else None
    georef = Georef(origin_wgs84=WGS84Point(lat=g["lat"], lon=g["lon"], alt_m=g["alt_m"]), utm_zone=g["utm_zone"],
                    utm_north=g["utm_north"], epsg=g["epsg"]) if g else Georef.model_validate(cfg["georef"])
    def mat(mid, color, rough=.9, words=()):
        a = _choose(catalog, "texture_pbr", words)
        return Material(id=mid, base_color=color, roughness=rough, pbr_asset_id=a["asset_id"] if a else None,
                        uv_scale_m=tuple(a.get("tile_size_m_xy") or (1, 1)) if a else (1, 1))
    materials = [mat("asphalt", (.22, .22, .24), words=("asphalt_01", "asphalt")),
                 mat("concrete", (.62, .62, .60), words=("concrete",)),
                 mat("building", (.55, .50, .45), words=("concrete", "brick")),
                 Material(id="marking", base_color=(.92, .92, .90)), Material(id="grass", base_color=(.35, .55, .30)),
                 Material(id="tree", base_color=(.18, .38, .18)), Material(id="obstacle", base_color=(.8, .4, .1)),
                 Material(id="vehicle", base_color=(.1, .2, .55))]
    rn = RoadNetwork(lanes=list(lanes.values()), junctions=junctions, curbs=[n.id for n in b.nodes if n.id.startswith("curb_")],
                     sidewalks=[n.id for n in b.nodes if n.id.startswith("sidewalk_")], markings=markings,
                     signs_lights=sign_refs, obstacles=obstacle_refs, lanelet2=Lanelet2Info(projector=georef.projector))
    urban = UrbanBlock(blocks=blocks, parcels=parcels, building_lots=lots, roof_surfaces=roofs)
    world = WorldSpec(meta=Meta(id=world_id, name=f"urban_{nx}x{ny}_{seed}",
                      generator=GeneratorInfo(name="argus.urban", version=__version__, seed=seed, params_hash=fingerprint(cfg))),
                      georef=georef, ontology=default_ontology(), assets=list(refs.values()), materials=materials,
                      nodes=b.nodes, sensors=sensors, trajectories=[Trajectory(id="route_a", waypoints=wps)],
                      environment=Environment(hdri_asset_id=hdri["asset_id"] if hdri else None, ambient=.45),
                      extensions={"road_network": rn.model_dump(mode="json"), "urban_block": urban.model_dump(mode="json")})
    return world, {"attachments/terrain.f32.npy": h.astype(np.float32)}, {
        "config": cfg, "carve_depth_m": carve, "bindings": binder.provenance(),
        "asset_counts": {"references": len(refs), "real_assets": sum(x.kind == "asset" for x in binder.decisions)}}
