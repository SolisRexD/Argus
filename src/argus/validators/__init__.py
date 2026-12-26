"""Stage 3a: zero-engine IR validation, including the 4 locked engineering gates.

Gates (RFC-0001 review 2026-12-22):
  G1 DTM zero-penetration: terrain strictly below every paved surface (carve margin).
  G2 lane surface + 0-3.5 m clearance free of non-road obstacles.
  G3 centerline elevation sampled every 1 m is smooth (no steps/faults).
  G4 closed double-side curbs + lane topology successor connectivity.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union


from ..ir.core import WorldSpec
from ..ir.geometry import (heightfield_grid, lane_boundaries, lane_polygon, node_footprint,
                           node_z_range, resample_polyline)
from ..ir.georef import GeoRef

CLEARANCE_CLASSES = {"building", "tree", "obstacle", "traffic_sign", "prop", "bench", "fence", "pedestrian"}
PAVED_CLASSES = {"road", "sidewalk", "curb_border", "grass"}
CLEARANCE_Z = (0.0, 3.5)


@dataclass
class Finding:
    code: str
    severity: str  # error | warning | info
    message: str
    context: dict = field(default_factory=dict)


def validate_world(world: WorldSpec, world_dir) -> list[Finding]:
    world_dir = Path(world_dir)
    out: list[Finding] = []
    rn = world.road_network() if "road_network" in world.extensions else None

    # ---- basic geometry sanity ---------------------------------------------
    for n in world.nodes:
        g = n.geometry
        if g is None:
            continue
        if g.kind == "primitive" and g.shape == "prism":
            poly = Polygon(g.polygon, g.holes)
            if not poly.is_valid or poly.area <= 0:
                out.append(Finding("geom.prism", "error", f"{n.id}: invalid prism polygon"))
        if g.kind == "heightfield":
            if not (world_dir / g.file).is_file():
                out.append(Finding("geom.heightfield", "error", f"{n.id}: missing {g.file}"))
        if g.kind == "mesh":
            if not (world_dir / g.file).is_file():
                out.append(Finding("geom.mesh", "error", f"{n.id}: missing {g.file}"))
    hf_nodes = [n for n in world.nodes if n.geometry is not None and n.geometry.kind == "heightfield"]
    if hf_nodes:
        h, xmin, ymin, dx, dy = heightfield_grid(world, hf_nodes[0], world_dir)
        if not np.isfinite(h).all():
            out.append(Finding("geom.heightfield", "error", "heightfield contains NaN/Inf"))
        gx, gy = np.gradient(h, dx, dy)
        slope = float(np.max(np.hypot(gx, gy)))
        if slope > 1.5:
            out.append(Finding("terrain.slope", "error", f"terrain slope {slope:.2f} exceeds 150%"))
        else:
            out.append(Finding("terrain.slope", "info", f"max terrain slope {slope:.3f}"))

    if rn is None:
        return out

    footprints = {n.id: node_footprint(world, n) for n in world.nodes}
    zranges = {n.id: node_z_range(world, n) for n in world.nodes}

    # ---- G1: DTM zero penetration under paved surfaces ------------------------
    if hf_nodes:
        from rasterio.features import rasterize
        from rasterio.transform import from_origin
        from ..ir.geometry import mesh_world_vertices, rasterize_mesh_top_z
        hh, xmin, ymin, dx, dy = heightfield_grid(world, hf_nodes[0], world_dir)
        rows, cols = hh.shape
        xs_hf = xmin + np.arange(cols) * dx
        ys_hf = ymin + np.arange(rows) * dy
        tf = from_origin(xmin, ymin + (rows - 1) * dy, dx, dy)
        worst = 0.0
        for n in world.nodes:
            if n.semantic is None or n.semantic.cls not in PAVED_CLASSES or n.id == hf_nodes[0].id:
                continue
            if n.geometry is not None and n.geometry.kind == "mesh":
                verts, faces = mesh_world_vertices(world, n, world_dir)
                z_top = rasterize_mesh_top_z(verts, faces, xs_hf, ys_hf)
                mask = np.isfinite(z_top)
                if not mask.any():
                    continue
                margin = float(np.min(z_top[mask] - hh[mask]))
            else:
                fp, zr = footprints[n.id], zranges[n.id]
                if fp is None or zr is None or fp.is_empty:
                    continue
                mask = rasterize([(fp, 1)], out_shape=(rows, cols), transform=tf, fill=0, dtype=np.uint8)[::-1].astype(bool)
                if not mask.any():
                    continue
                margin = float(np.min(zr[1] - hh[mask]))
            worst = max(worst, -margin)
            if margin < 0.04:
                out.append(Finding("gate1.dtm", "error",
                                   f"{n.id}: terrain penetrates paved surface (margin {margin:.3f} m < 0.04 m)",
                                   {"node": n.id, "margin_m": margin}))
        # Interpolated surface check along all lane boundaries & centerlines so coarse/angled
        # terrain triangles bridging from sidewalks or hillsides cannot poke through the asphalt!
        from ..ir.geometry import sample_heightfield
        for l in rn.lanes:
            L_pts, R_pts = lane_boundaries(l)
            C_pts = np.asarray(l.centerline, float)
            for tag, poly_pts in (("L", L_pts), ("C", C_pts), ("R", R_pts)):
                s_pts = resample_polyline(poly_pts, 1.5)
                zt = sample_heightfield(hh, xmin, ymin, dx, dy, s_pts[:, 0], s_pts[:, 1])
                m_lane = float(np.min(s_pts[:, 2] - zt))
                worst = max(worst, -m_lane)
                if m_lane < 0.02:
                    out.append(Finding("gate1.dtm", "error",
                                       f"lane {l.id} ({tag}): interpolated terrain penetrates road (margin {m_lane:.3f} m < 0.02 m)",
                                       {"lane": l.id, "edge": tag, "margin_m": m_lane}))
                    break
        out.append(Finding("gate1.dtm", "info", f"DTM carve check done (worst intrusion {worst:.3f} m)"))

    # ---- G2: lane surface + 0-3.5 m clearance (3D lane-relative elevation!) ----
    from shapely.strtree import STRtree
    lane_ids = [l.id for l in rn.lanes]
    lane_poly_list = [lane_polygon(l) for l in rn.lanes]
    lane_z_ranges = [(min(p[2] for p in l.centerline), max(p[2] for p in l.centerline)) for l in rn.lanes]
    lane_polys = dict(zip(lane_ids, lane_poly_list))
    lane_tree = STRtree(lane_poly_list) if lane_poly_list else None
    for n in world.nodes:
        if n.semantic is None:
            continue
        if (n.semantic.cls not in CLEARANCE_CLASSES and
                not ({"municipal", "parked", "ecology", "roadwork", "vegetation", "bridge_rail"} & set(n.tags))):
            continue
        fp, zr = footprints[n.id], zranges[n.id]
        if fp is None or zr is None or lane_tree is None:
            continue
        for idx in lane_tree.query(fp):
            lz0, lz1 = lane_z_ranges[idx]
            if zr[1] < lz0 + CLEARANCE_Z[0] or zr[0] > lz1 + CLEARANCE_Z[1]:
                continue
            lp = lane_poly_list[idx]
            inter = fp.intersection(lp).area
            if inter > 1e-6:
                out.append(Finding("gate2.clearance", "error",
                                   f"{n.id} ({n.semantic.cls}) intrudes lane {lane_ids[idx]} by {inter:.3f} m^2 within 0-3.5 m",
                                   {"node": n.id, "lane": lane_ids[idx]}))
    out.append(Finding("gate2.clearance", "info", f"clearance checked for {len(lane_ids)} lanes"))

    # ---- G3: centerline elevation smoothness @ 1 m -----------------------------
    for l in rn.lanes:
        pts = resample_polyline(np.asarray(l.centerline, float), 1.0)
        if not np.isfinite(pts).all():
            out.append(Finding("gate3.centerline", "error", f"lane {l.id}: non-finite centerline"))
            continue
        dz = np.abs(np.diff(pts[:, 2]))
        if len(dz) and float(dz.max()) > 0.30:
            out.append(Finding("gate3.centerline", "error",
                               f"lane {l.id}: elevation fault {dz.max():.3f} m per 1 m sample",
                               {"lane": l.id}))
    out.append(Finding("gate3.centerline", "info", "centerline elevation sampled at 1 m on all lanes"))

    # ---- G4: curb closure + topology ------------------------------------------
    for cid in rn.curbs:
        n = world.node(cid)
        g = n.geometry
        if g.kind == "mesh":
            continue
        if g.kind != "primitive" or g.shape != "prism":
            out.append(Finding("gate4.curb", "error", f"curb {cid}: expected prism or mesh geometry"))
            continue
        outer = LineString(list(g.polygon) + [g.polygon[0]])
        if not outer.is_ring:
            out.append(Finding("gate4.curb", "error", f"curb {cid}: outer ring not closed"))
        for hole in g.holes:
            hp = Polygon(hole)
            if not Polygon(g.polygon).contains(hp):
                out.append(Finding("gate4.curb", "error", f"curb {cid}: hole outside outer ring"))
    paved_union = unary_union([footprints[i] for i in rn.curbs + rn.sidewalks if footprints.get(i) is not None])
    
    junc_polys = [Polygon(j.polygon).buffer(0.3) for j in rn.junctions]
    all_lane_union = unary_union(list(lane_polys.values()))
    for l in rn.lanes:
        if l.junction is not None:
            if not l.successors or not l.predecessors:
                out.append(Finding("gate4.topology", "error", f"junction lane {l.id} lacks successor/predecessor"))
            continue
        left, right = lane_boundaries(l)
        for side, bpts in (("left", left), ("right", right)):
            for p in resample_polyline(bpts, 2.0):
                pt = Point(p[0], p[1])
                if paved_union.distance(pt) <= 0.45:
                    continue
                if any(jp.contains(pt) for jp in junc_polys):
                    continue
                if all_lane_union.distance(pt) <= 0.30:
                    continue
                out.append(Finding("gate4.curb", "error",
                                   f"lane {l.id} {side} edge uncovered at ({p[0]:.1f}, {p[1]:.1f}): no curb/sidewalk/junction/adjacent lane",
                                   {"lane": l.id, "side": side}))
    # successor/predecessor symmetry + weak connectivity
    byid = {l.id: l for l in rn.lanes}
    for l in rn.lanes:
        for s in l.successors:
            if l.id not in byid[s].predecessors:
                out.append(Finding("gate4.topology", "error", f"{l.id}->{s} missing reverse predecessor"))
        for p in l.predecessors:
            if l.id not in byid[p].successors:
                out.append(Finding("gate4.topology", "error", f"{p}->{l.id} missing reverse successor"))
    comps: list[set] = []
    unseen = set(byid)
    while unseen:
        seed_id = next(iter(unseen))
        seen = {seed_id}
        stack = [seed_id]
        while stack:
            cur = stack.pop()
            for nxt in byid[cur].successors + byid[cur].predecessors:
                if nxt not in seen:
                    seen.add(nxt); stack.append(nxt)
        comps.append(seen)
        unseen -= seen
    straight = any(j.kind == "straight" for j in rn.junctions)
    ok = len(comps) == 1 or (straight and len(comps) == 2 and all(len(c) >= 2 for c in comps))
    if not ok:
        out.append(Finding("gate4.topology", "error",
                           f"lane graph not connected: {len(comps)} components {[len(c) for c in comps]}"))
    else:
        out.append(Finding("gate4.topology", "info",
                           f"lane graph ok ({len(rn.lanes)} lanes, {len(comps)} component(s))"))

    # ---- georef round trip -----------------------------------------------------
    if world.georef is not None:
        gr = GeoRef(world.georef)
        err = 0.0
        for e, n_ in ((0, 0), (50, -30), (-80, 60), (100, 100), (-100, -100)):
            lat, lon, _ = gr.enu_to_wgs84(e, n_, 0)
            e2, n2, _ = gr.wgs84_to_enu(lat, lon, 0)
            err = max(err, abs(e2 - e), abs(n2 - n_))
        if err > 1e-3:
            out.append(Finding("georef.roundtrip", "error", f"ENU<->WGS84 round trip error {err:.6f} m"))
        else:
            out.append(Finding("georef.roundtrip", "info", f"georef round trip max error {err:.2e} m"))
    return out


def has_errors(findings: list[Finding]) -> bool:
    return any(f.severity == "error" for f in findings)
