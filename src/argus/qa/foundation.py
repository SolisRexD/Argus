"""M10 visual-semantic foundation gates.

These checks deliberately operate on the engine-independent WorldSpec.  They
are kept separate from the historical four validator gates so old worlds keep
their exact validation contract while M10 worlds opt into the stricter checks.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image
from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree
from shapely.ops import unary_union

from ..ir.geometry import (chain_scale, heightfield_grid, mesh_world_vertices,
                           node_footprint, node_z_range, sample_heightfield)
from ..validators import Finding


def _triangle_z_at_xy(verts, faces, x: float, y: float):
    """Return the highest triangle-interpolated Z covering an XY point."""
    best = None
    # IR footprints use full precision. write_obj_mesh rounds each axis
    # to 5 decimals, so a lane mouth can move by half an OBJ cell per axis.
    radius = np.sqrt(2.) * 5e-6
    xy = np.array([x, y])
    tri = np.asarray(verts)[np.asarray(faces, dtype=int).reshape(-1, 3)]
    close = ((tri[:, :, :2].min(axis=1) <= xy+radius) &
             (tri[:, :, :2].max(axis=1) >= xy-radius)).all(axis=1)
    boundary = None
    for a, b, c in tri[close]:
        den = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(float(den)) < 1e-10:
            continue
        u = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / den
        v = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / den
        w = 1.0 - u - v
        if u >= -1e-7 and v >= -1e-7 and w >= -1e-7:
            z = float(u * a[2] + v * b[2] + w * c[2])
            best = z if best is None else max(best, z)
        elif best is None:
            # Project onto a real edge only when there is no covering
            # triangle. Never extrapolate a plane over a gap.
            for p, q in ((a, b), (b, c), (c, a)):
                d = q[:2] - p[:2]
                t = np.clip((xy - p[:2]) @ d / (d @ d), 0., 1.)
                hit = p + t * (q - p)
                if np.linalg.norm(hit[:2] - xy) <= radius:
                    boundary = float(hit[2]) if boundary is None else max(boundary, float(hit[2]))
    return best if best is not None else boundary


def _support_context(world, world_dir):
    surface_classes = {"road", "sidewalk", "curb_border", "plaza", "crosswalk", "road_marking"}
    records = []
    for surface in world.nodes:
        is_water = "water" in set(surface.tags or []) or (
            surface.semantic is not None and surface.semantic.cls == "water")
        if ("decal" in surface.tags or surface.semantic is None or
                (surface.semantic.cls not in surface_classes and not is_water and "parking" not in surface.tags)):
            continue
        fp = node_footprint(world, surface)
        if fp is None or fp.is_empty:
            continue
        verts = faces = None
        if surface.geometry is not None and surface.geometry.kind == "mesh":
            verts, faces = mesh_world_vertices(world, surface, world_dir)
        records.append((fp, verts, faces, node_z_range(world, surface), is_water))
    tree = STRtree([r[0] for r in records]) if records else None
    terrain = None
    hfs = [n for n in world.nodes if n.geometry is not None and n.geometry.kind == "heightfield"]
    if hfs:
        h, xmin, ymin, dx, dy = heightfield_grid(world, hfs[0], world_dir)
        terrain = (h, xmin, ymin, dx, dy)
    return tree, records, terrain


def _independent_support_z(context, x: float, y: float, medium="surface"):
    """Recompute exact support from indexed surfaces and triangle interpolation."""
    tree, records, terrain = context
    point = Point(float(x), float(y))
    candidates = []
    if tree is not None and medium != "soil":
        # At a lane mouth the IR centre may miss the polygon by an ulp.
        # The exact triangle test below remains authoritative for meshes.
        for idx in tree.query(point, predicate="dwithin", distance=1e-8):
            _, verts, faces, zr, is_water = records[idx]
            if medium == "water" and not is_water:
                continue
            if verts is not None and faces is not None:
                z = _triangle_z_at_xy(verts, faces, float(x), float(y))
                if z is not None:
                    candidates.append(z)
            elif zr is not None:
                candidates.append(float(zr[1]))
    if terrain is not None and medium != "water":
        h, xmin, ymin, dx, dy = terrain
        if xmin <= x <= xmin + dx * (h.shape[1] - 1) and ymin <= y <= ymin + dy * (h.shape[0] - 1):
            candidates.append(float(sample_heightfield(h, xmin, ymin, dx, dy,
                                                       np.asarray([x]), np.asarray([y]))[0]))
    return max(candidates) if candidates else None


def _independent_asset_bottom(world, node) -> float | None:
    """Compute an AssetGeom bottom from catalog dimensions and world pose.

    This mirrors the UE adapter's AABB-centre placement.  Catalog pivot hints
    are intentionally ignored because UE does not apply them to the imported
    mesh component.
    """
    if node.geometry is None or node.geometry.kind != "asset":
        return None
    ref = next((a for a in world.assets if a.asset_id == node.geometry.asset_id), None)
    if ref is None or ref.dimensions_m is None:
        return None
    dims = ref.dimensions_m
    scale = chain_scale(world, node)
    t, _ = world.world_pose(node)
    return float(t[2] - 0.5 * dims[2] * float(scale[2]))


def gate_grounding(world, world_dir) -> tuple[list[Finding], dict]:
    findings: list[Finding] = []
    worst = 0.0
    checked = 0
    context = _support_context(world, world_dir)
    lowest = 0.0
    ignored = {"heightfield", "road", "sidewalk", "curb_border", "crosswalk", "road_marking", "water"}
    for n in world.nodes:
        if n.geometry is None or n.semantic is None or n.semantic.cls in ignored:
            continue
        if "facade_attachment" in n.tags or "decal" in n.tags:
            continue  # Wall fixtures and projected textures have no floor contact.
        attrs = n.semantic.attributes or {}
        # Every catalog AssetGeom is checked independently.  Historical
        # grounding claims are evidence only and never drive this gate.
        # Non-asset nodes are checked only when they explicitly
        # opt into the grounding contract for backwards compatibility.
        if n.geometry.kind != "asset" and attrs.get("grounding_mode") is None and attrs.get("support_z") is None:
            continue
        t, _ = world.world_pose(n)
        # Tree roots meet the soil. A floating dock meets the water even
        # under a bridge, where the highest Z would measure the deck.
        medium = "water" if "waterfront" in n.tags else "surface"
        if n.semantic.cls in {"tree", "bush"} and context[2] is not None:
            medium = "soil"
        support = _independent_support_z(context, float(t[0]), float(t[1]), medium)
        # Legacy synthetic worlds without a heightfield use the IR z=0 plane
        # as the only available support.  This fallback never consults the
        # node's claimed support_z value and therefore cannot be forged.
        if support is None and n.geometry.kind != "asset":
            support = 0.0
        bottom = _independent_asset_bottom(world, n)
        if n.geometry.kind != "asset":
            zr = node_z_range(world, n)
            bottom = None if zr is None else float(zr[0])
        if support is None or bottom is None:
            findings.append(Finding("gate_grounding", "error", f"{n.id}: missing support or asset bounds"))
            continue
        err = bottom - float(support)
        checked += 1
        worst = max(worst, err)
        lowest = min(lowest, err)
        if err < -0.30:
            findings.append(Finding("gate_grounding", "error", f"{n.id}: buried {-err:.3f} m"))
        if err > 0.06:
            findings.append(Finding("gate_grounding", "error",
                                   f"{n.id}: bottom floats {err:.3f} m above support",
                                   {"node": n.id, "bottom_z": bottom, "support_z": float(support)}))
    findings.append(Finding("gate_grounding", "info",
                            f"grounded entities {checked}, worst positive error {worst:.4f} m",
                            {"checked": checked, "worst_positive_error_m": worst}))
    return findings, {"min_error_m": lowest, "checked": checked, "worst_positive_error_m": worst}


def gate_road_continuity(world, world_dir) -> tuple[list[Finding], dict]:
    code = "gate_road_continuity"
    findings = []

    def fail(message):
        findings.append(Finding(code, "error", message))

    if "road_network" not in world.extensions:
        return [Finding(code, "error", "road network extension missing")], {"junctions": 0}
    rn = world.road_network()
    parts = {key: [] for key in ("road", "sidewalk", "curb_border", "crosswalk", "water")}
    structures = {key: [] for key in ("deck", "abutment", "wing_wall", "pier")}
    bridge_roads = []
    for n in world.nodes:
        if not n.semantic:
            continue
        cls = "water" if "water" in n.tags else n.semantic.cls
        if cls in parts and n.geometry is not None:
            fp = node_footprint(world, n)
            if fp is None or fp.is_empty:
                fail(f"{n.id}: missing footprint")
            else:
                parts[cls].append(fp)
                if cls == "road" and "bridge" in n.tags:
                    bridge_roads.append(fp)
        for kind in structures:
            if kind in n.tags and n.semantic.cls == "bridge":
                structures[kind].append(n)

    asphalt = unary_union(parts["road"])
    if asphalt.is_empty:
        fail("no asphalt")
    metrics = {"junctions": len(rn.junctions), "crosswalks": 0,
               "bridge_structures": {k: len(v) for k, v in structures.items()}}
    for cls in ("sidewalk", "curb_border"):
        concrete = unary_union(parts[cls])
        area = concrete.intersection(asphalt).area
        ratio = area / concrete.area if concrete.area else 0.
        metrics[cls] = {"area_m2": concrete.area, "overlap_m2": area, "overlap_ratio": ratio}
        if area > 1e-8 or ratio > 1e-10:
            fail(f"{cls} covers {area:.8f} m² of asphalt")
    for j in rn.junctions:
        p = Polygon(j.polygon)
        if not p.is_valid or p.area <= 0 or p.difference(asphalt).area > 1e-8:
            fail(f"{j.id}: invalid or unpaved junction")
    crossings = [Polygon(m.polyline) for m in rn.markings if m.kind == "crosswalk"]
    metrics["crosswalks"] = len(crossings)
    for fp in crossings + parts["crosswalk"]:
        if fp.is_empty or not fp.is_valid or fp.difference(asphalt).area > 1e-8:
            fail("crosswalk extends outside paved road")

    water = unary_union(parts["water"])
    decks = [(node_footprint(world, n), n) for n in structures["deck"]]
    clearances = []
    if "m11" in world.extensions:
        for _, deck in decks:
            attrs = deck.semantic.attributes
            road = world.node("road_" + attrs["edge_id"])
            vertices, _ = mesh_world_vertices(world, road, world_dir)
            for leg in structures["abutment"] + structures["wing_wall"]:
                if any(leg.semantic.attributes[k] != attrs[k] for k in ("edge_id", "span_index")):
                    continue
                cap = node_z_range(world, leg)[1]
                if cap > node_z_range(world, deck)[0] + 1e-5:
                    fail(f"{leg.id}: cap above deck underside")
                if "abutment" in leg.tags:
                    # Check both road skirts at the cap and adjacent samples.
                    from shapely import contains_xy
                    region = node_footprint(world, leg).buffer(1.51)
                    near = vertices[contains_xy(region, vertices[:, 0], vertices[:, 1])]
                    if not len(near):
                        fail(f"{leg.id}: missing approach geometry")
                        continue
                    clearance = float(near[:, 2].min() - cap)
                    clearances.append(clearance)
                    if clearance < .01:
                        fail(f"{leg.id}: insufficient bearing clearance {clearance:.4f} m")
    metrics["abutment_clearance_m"] = {"min": min(clearances, default=None), "count": len(clearances)}
    for road in bridge_roads:
        if not any(road.intersects(fp) for fp, _ in decks):
            fail("bridge road lacks a deck")
    hf = next((n for n in world.nodes if n.geometry and n.geometry.kind == "heightfield"), None)
    grid = heightfield_grid(world, hf, world_dir) if hf else None
    contacts = []
    for deck, n in decks:
        base, top = node_z_range(world, n)
        banks, piers = [], 0
        for kind in ("abutment", "pier"):
            for leg in structures[kind]:
                foot = node_footprint(world, leg)
                if not foot.intersects(deck):
                    continue
                p = foot.centroid
                bottom, cap = node_z_range(world, leg)
                if grid is None or not (base - 1e-5 <= cap <= top + .001):
                    fail(f"{leg.id}: no terrain or disconnected from deck")
                    continue
                bed = float(sample_heightfield(*grid, p.x, p.y))
                embedded = bed - bottom
                if embedded < 0 or water.covers(p) != (kind == "pier"):
                    fail(f"{leg.id}: no contact with {'bed' if kind == 'pier' else 'bank'}")
                    continue
                contacts.append(embedded)
                if kind == "pier":
                    piers += 1
                else:
                    banks.append(np.array([p.x - deck.centroid.x, p.y - deck.centroid.y]))
        if len(banks) != 2 or banks[0] @ banks[1] >= 0 or not piers:
            fail(f"{n.id}: missing supports on opposite banks or river bed")
    metrics["support_contacts"] = len(contacts)
    metrics["min_embed_m"] = min(contacts, default=None)
    findings.append(Finding(code, "info", f"{len(rn.junctions)} junctions, {len(contacts)} support contacts", metrics))
    return findings, metrics


def gate_junction_gapless(world, world_dir) -> tuple[list[Finding], dict]:
    """Inspect the full cross sections of the actual OBJ road mouths.

    Each swept ribbon stores rows of top vertices followed by two skirts.
    Topology tells us *which* junction each end meets. Its surface comes
    from the triangles, independently of the cached footprint and lanes.
    """
    code = "gate_junction_gapless"
    tolerance = 2e-5  # vertices rounded to 5 decimal places in metres
    findings = []
    edges = world.extensions.get("palimpsest", {}).get("graph", {}).get("edges", [])
    if not edges or "road_network" not in world.extensions:
        return [Finding(code, "error", "missing road topology")], {"failures": 1}
    nodes = {n.id: n for n in world.nodes if n.semantic and n.semantic.cls == "road"
             and n.geometry and n.geometry.kind == "mesh"}
    aprons = {}
    stats = {"junctions": 0, "arms": 0, "endpoint_checks": 0, "max_gap_m": 0.,
             "max_z_step_m": 0., "max_uncovered_width_m": 0., "max_unpaved_area_m2": 0.}
    for j in world.road_network().junctions:
        key = j.id.removeprefix("J_")
        node = nodes.get("road_junc_" + key)
        if node is None:
            findings.append(Finding(code, "error", f"{j.id}: missing asphalt apron"))
            continue
        vertices, faces = mesh_world_vertices(world, node, world_dir)
        tris = vertices[faces]
        z = float(vertices[:, 2].max())
        top = tris[np.all(tris[:, :, 2] >= z - tolerance, axis=1)]
        surface = unary_union([Polygon(t[:, :2]) for t in top])
        paved = surface.buffer(tolerance)
        missing = float(Polygon(j.polygon).difference(paved).area)
        stats["max_unpaved_area_m2"] = max(stats["max_unpaved_area_m2"], missing)
        if surface.is_empty or missing > 1e-8:
            findings.append(Finding(code, "error", f"{j.id}: unpaved apron {missing:.7f} m²"))
            continue
        aprons[key] = surface, paved, z
    stats["junctions"] = len(aprons)
    for edge in edges:
        arm = nodes.get("road_" + edge["edge_id"])
        if arm is None:
            findings.append(Finding(code, "error", f"{edge['edge_id']}: missing asphalt arm"))
            continue
        verts, faces = mesh_world_vertices(world, arm, world_dir)
        rows = len(arm.geometry.footprint or []) // 2
        if rows < 2 or len(verts) % rows or len(verts) // rows < 5:
            findings.append(Finding(code, "error", f"{arm.id}: invalid ribbon topology"))
            continue
        cols = len(verts) // rows - 2
        for key, start in [(edge["u"], 0), (edge["v"], (rows-1)*cols)]:
            if key not in aprons:
                findings.append(Finding(code, "error", f"{arm.id}: no valid apron at {key}"))
                continue
            surface, paved, z = aprons[key]
            mouth = verts[start:start+cols]
            # Check left, middle, right and all intervening samples. A slit
            # between samples is caught by the continuous line difference.
            gap = max(Point(p[:2]).distance(surface) for p in mouth)
            uncovered = LineString(mouth[:, :2]).difference(paved).length
            step = float(np.max(np.abs(mouth[:, 2] - z)))
            stats["arms"] += 1
            stats["endpoint_checks"] += cols
            stats["max_gap_m"] = max(stats["max_gap_m"], gap)
            stats["max_z_step_m"] = max(stats["max_z_step_m"], step)
            stats["max_uncovered_width_m"] = max(stats["max_uncovered_width_m"], uncovered)
            # A vertex may survive an accidentally deleted surface face.
            base = max(0, start - cols)
            end_faces = faces[(faces.min(axis=1) >= base) & (faces.max(axis=1) < base + 2*cols)]
            strip = Polygon(np.vstack([verts[base:base+cols], verts[base+cols:base+2*cols][::-1]])[:, :2])
            arm_surface = unary_union([Polygon(t[:, :2]) for t in verts[end_faces]])
            connected = strip.is_valid and strip.difference(arm_surface).area <= 1e-8
            if gap > tolerance or step > tolerance or uncovered > tolerance or not connected:
                findings.append(Finding(code, "error", f"{arm.id}/{key}: open asphalt seam",
                                        {"gap_m": gap, "uncovered_m": uncovered,
                                         "step_m": step, "connected": connected}))
    stats["failures"] = len(findings)
    findings.append(Finding(code, "info", f"{stats['arms']} asphalt mouths inspected", stats))
    return findings, stats


def gate_vegetation_building_clearance(world, world_dir) -> tuple[list[Finding], dict]:
    """Test real world poses and scaled crowns against all hard footprints."""
    from ..ir.geometry import lane_polygon

    code = "gate_vegetation_building_clearance"
    obstacles, plants, findings = [], [], []
    for node in world.nodes:
        if node.geometry is None or node.semantic is None:
            continue
        if node.semantic.cls in {"tree", "bush"} or "vegetation" in node.tags:
            plants.append(node)
        elif node.semantic.cls in {"building", "fence", "road"} or set(node.tags).intersection(
                {"garden_wall", "front_yard_wall", "facade", "awning", "canopy",
                 "porch", "plaza", "forecourt", "farmyard", "wall_attachment"}):
            obstacles.append((node.id, node_footprint(world, node)))
    if "road_network" in world.extensions:
        obstacles.extend((l.id, lane_polygon(l)) for l in world.road_network().lanes)
    index = STRtree([fp for _, fp in obstacles])
    trunk_gaps, canopy_gaps = [], []
    for n in plants:
        crown = node_footprint(world, n)
        if crown is None or crown.is_empty:
            findings.append(Finding(code, "error", f"{n.id}: missing canopy footprint"))
            continue
        if not obstacles:
            continue
        anchor = crown.centroid
        nearest = index.nearest(crown)
        canopy_gap = crown.distance(obstacles[nearest][1])
        trunk_idx = index.nearest(anchor)
        trunk_gap = anchor.distance(obstacles[trunk_idx][1])
        canopy_gaps.append(canopy_gap)
        trunk_gaps.append(trunk_gap)
        if trunk_gap < .30 or canopy_gap == 0.:
            other = obstacles[trunk_idx if trunk_gap < .30 else nearest][0]
            findings.append(Finding(code, "error", f"{n.id}: vegetation intersects {other}",
                                    {"anchor_clearance_m": trunk_gap, "canopy_clearance_m": canopy_gap}))
    stats = {"vegetation_count": len(plants), "obstacle_count": len(obstacles),
             "violations": len(findings), "min_anchor_clearance_m": min(trunk_gaps, default=None),
             "min_canopy_clearance_m": min(canopy_gaps, default=None)}
    findings.append(Finding(code, "info", f"{len(plants)} vegetation footprints inspected", stats))
    return findings, stats


def gate_asset_sanity(world, world_dir) -> tuple[list[Finding], dict]:
    findings: list[Finding] = []
    forbidden = ("boat", "ship", "sail", "buoy", "beacon", "lamp_indoor", "ceiling", "potted", "houseplant",
                 "dead_tree", "deadwood", "tree_stump", "pine_roots", "root_cluster", "dry_branches",
                 "dandelion", "celandine", "fern", "tree_small_02", "cactus", "succulent", "aloe",
                 "agave", "euphorbia", "yucca", "desert", "stylized_lowpoly", "lowpoly")
    forbidden_hits = []
    heights = []
    malformed_tree_heights = []
    refs = {a.asset_id: a for a in world.assets}
    for n in world.nodes:
        if n.geometry is None or n.geometry.kind != "asset":
            continue
        ref = refs.get(n.geometry.asset_id)
        words = " ".join(str(x).lower() for x in (
            n.geometry.asset_id, n.tags, n.semantic.open_vocab if n.semantic else [],
            getattr(ref, "pcg", None) or getattr(ref, "semantic_hint", "")))
        if any(x in words for x in forbidden):
            forbidden_hits.append((n.id, n.geometry.asset_id))
        if n.semantic is not None and n.semantic.cls == "tree":
            zr = node_z_range(world, n)
            if zr is not None:
                height = float(zr[1] - zr[0])
                heights.append(height)
                form = str((getattr(ref, "pcg", {}) or {}).get("vegetation_form", "")).lower()
                is_shrub = form in ("shrub", "shrub_or_grass") or "shrub" in words
                # Catalog shrubs include legitimate low ground-cover forms
                # (roughly 0.3--0.7 m after uniform placement).  Keep the
                # band strict enough to reject zero-height/degenerate assets
                # while accepting those living green crowns.  Full trees
                # retain a 4 m minimum, admitting authored medium/sapling
                # conifers while rejecting low ground-cover forms.
                if (is_shrub and not (0.25 <= height <= 2.6)) or (not is_shrub and height < 4.0):
                    malformed_tree_heights.append((n.id, n.geometry.asset_id, height, form))
    if forbidden_hits:
        findings.append(Finding("gate_asset_sanity", "error",
                               f"forbidden cross-domain assets {len(forbidden_hits)}", {"hits": forbidden_hits[:8]}))
    if heights and max(heights) < 2.5:
        findings.append(Finding("gate_asset_sanity", "error", "all tree instances are implausibly short",
                               {"max_tree_height_m": max(heights)}))
    if malformed_tree_heights:
        findings.append(Finding("gate_asset_sanity", "error",
                               f"tree height outside live-tree/shrub bands {len(malformed_tree_heights)}",
                               {"hits": malformed_tree_heights[:8]}))
    findings.append(Finding("gate_asset_sanity", "info",
                            f"assets checked {sum(1 for n in world.nodes if n.geometry is not None and n.geometry.kind == 'asset')}, "
                            f"forbidden hits {len(forbidden_hits)}, tree height range "
                            f"{(min(heights), max(heights)) if heights else None}"))
    return findings, {"forbidden_hits": len(forbidden_hits),
                      "tree_height_range_m": [min(heights), max(heights)] if heights else None,
                      "tree_height_band_errors": len(malformed_tree_heights)}


def gate_facade_openings(world, world_dir=None) -> tuple[list[Finding], dict]:
    """Measure opening depths and window area in each rotated street elevation."""
    from ..utils import quat_to_matrix

    code = "gate_facade_openings"
    findings = []
    bodies = {n.id: n for n in world.nodes if "building_body" in n.tags}
    mounts = {n.id: n for n in world.nodes if "facade_attachment" in n.tags}
    catalog = world.extensions.get("palimpsest", {}).get("asset_mode") == "catalog"
    assets = {a.asset_id: a for a in world.assets}
    contacts = []
    details = {bid: [] for bid in bodies}
    for n in world.nodes:
        bid = n.semantic.attributes.get("building_id") if n.semantic else None
        if bid in details and ("facade_detail" in n.tags or "court" in n.tags):
            details[bid].append(n)
    glazing = next((m for m in world.materials if m.id == "window_glass"), None)
    passed = 0
    window_depths, door_depths, ratios = [], [], []
    for bid, body in bodies.items():
        if getattr(body.geometry, "shape", None) != "box":
            findings.append(Finding(code, "error", f"{bid}: missing body volume"))
            continue
        t, q = world.world_pose(body)
        inv = quat_to_matrix(q).T
        w, d, h = chain_scale(world, body) * body.geometry.size
        # Use actual transformed faces. No stored opening count, depth or grade
        # claims participate in these measurements.
        parts = []
        errors = []
        for part in details[bid]:
            if getattr(part.geometry, "shape", None) != "box":
                errors.append(f"{part.id}: missing 3-D geometry")
                continue
            pt, pq = world.world_pose(part)
            center = inv @ (pt-t)
            half = np.abs(inv @ quat_to_matrix(pq)) @ (chain_scale(world, part)*part.geometry.size)/2
            parts.append((part, center-half, center+half))

        def tagged(tag):
            return [(n, lo, hi) for n, lo, hi in parts if tag in n.tags]

        piers = tagged("facade_pier")
        glass = tagged("window_glass")
        doors = tagged("facade_door")
        courts = tagged("court")
        if not glass or not glazing or glazing.roughness > .25:
            errors.append("missing reflective window_glass geometry or material")
        if not doors or not piers or not courts:
            errors.append("missing entrance, masonry piers or grade reference")
        if piers and courts:
            front = float(np.median([lo[1] for _, lo, _ in piers]))
            grade = courts[0][2][2]
            area = w*(h/2-grade)
            ratio = sum((hi[0]-lo[0])*(hi[2]-lo[2]) for _, lo, hi in glass)/area if area > 0 else 0.
            ratios.append(float(ratio))
            if not .06 <= ratio <= .68:
                errors.append(f"window/facade area {ratio:.4f} outside [0.06, 0.68]")
            jambs = tagged("jamb")
            for n, lo, hi in glass + doors:
                window = "window_glass" in n.tags
                depth = float(lo[1] - front)
                (window_depths if window else door_depths).append(depth)
                if (depth < .14-1e-6 or abs(hi[1]+d/2) > .001 or hi[1]-lo[1] < .01
                        or lo[0] < -w/2 or hi[0] > w/2 or lo[2] < grade or hi[2] > h/2):
                    errors.append(f"{n.id}: invalid inset or support, recess {depth:.4f} m")
                if window and n.material != "window_glass":
                    errors.append(f"{n.id}: wrong glass material")
                if not window and lo[2]-grade > .3:
                    errors.append(f"{n.id}: inaccessible door")
                # Both jambs must meet the opening, and solid masonry must
                # stop at its edges. A glass box buried in a wall is invalid.
                mid = (lo[2]+hi[2])/2
                sides = [(a, b) for _, a, b in jambs if a[2] <= mid <= b[2] and a[1] < lo[1]]
                if not (any(abs(b[0]-lo[0]) < .001 for a, b in sides)
                        and any(abs(a[0]-hi[0]) < .001 for a, b in sides)):
                    errors.append(f"{n.id}: missing physical jambs")
                if any(a[1] < lo[1] and a[0] < hi[0]-.001 and b[0] > lo[0]+.001
                       and a[2] < hi[2]-.001 and b[2] > lo[2]+.001
                       for _, a, b in piers + tagged("spandrel") + tagged("facade_plinth")):
                    errors.append(f"{n.id}: blocked by solid wall")
            valid_socket = False
            for sock in body.sockets:
                if sock.kind != "attach" or not sock.polygon:
                    continue
                x, y, z = sock.t
                if abs(y-front) > .001 or quat_to_matrix(sock.r_quat)[1, 0] > -.999:
                    continue
                # Socket polygon uses wall tangent / height coordinates.
                if not any(all(a[0] <= x+u <= b[0] and a[2] <= z+v <= b[2]
                               for u, v in sock.polygon) for _, a, b in piers):
                    continue
                valid_socket = True
                if not catalog:
                    continue
                mount = mounts.pop(sock.name, None)
                ref = assets.get(getattr(mount.geometry, "asset_id", None)) if mount else None
                if (not ref or not ref.dimensions_m or ref.pcg.get("role") != "wall_attachment"
                        or not ref.pcg.get("environment", {}).get("domain", "").startswith("outdoor")):
                    errors.append(f"{sock.name}: missing outdoor attachment")
                    continue
                mt, mq = world.world_pose(mount)
                axes = inv @ quat_to_matrix(mq)
                half = np.abs(axes) @ (chain_scale(world, mount)*ref.dimensions_m)/2
                delta = inv @ (mt-t) - sock.t
                contacts.append(abs(float(delta[1]+half[1])))
                if (contacts[-1] > .001 or axes[1, 1] < .999 or
                        np.any(np.abs(delta[[0, 2]]) + half[[0, 2]] >
                               np.ptp(sock.polygon, axis=0)/2 + .001)):
                    errors.append(f"{sock.name}: detached, reversed or outside socket")
            if not valid_socket:
                errors.append("missing outward attachment socket on blank masonry")
        if errors:
            findings.append(Finding(code, "error", f"{bid}: " + ", ".join(errors[:3])))
        else:
            passed += 1
    if not bodies:
        findings.append(Finding(code, "error", "no building_body nodes to inspect"))
    if catalog and mounts:
        findings.append(Finding(code, "error", f"{len(mounts)} orphan wall attachments"))
    metrics = {"checked_buildings": len(bodies), "passed_buildings": passed,
               "mounted_assets": len(contacts), "max_wall_contact_error_m": max(contacts, default=None),
               "windows": len(window_depths), "doors": len(door_depths),
               "min_window_recess_m": min(window_depths, default=None),
               "min_door_recess_m": min(door_depths, default=None),
               "opening_area_ratio_range": [min(ratios), max(ratios)] if ratios else None}
    findings.append(Finding(code, "info", f"{passed}/{len(bodies)} facades passed", metrics))
    return findings, metrics


def gate_vehicle_real_assets(world, world_dir=None) -> tuple[list[Finding], dict]:
    """Require M11 parked vehicles to be photoreal CC0 AssetGeom instances."""
    code = "gate_vehicle_real_assets"
    findings: list[Finding] = []
    refs = {a.asset_id: a for a in world.assets}
    vehicles = [n for n in world.nodes if n.semantic is not None
                and n.semantic.cls == "vehicle"]
    failures = []
    photoreal = 0
    grounded = 0
    context = _support_context(world, world_dir)
    offsets = []
    footprints = []
    for node in vehicles:
        geom = node.geometry
        ref = refs.get(getattr(geom, "asset_id", None)) if geom is not None else None
        pcg = getattr(ref, "pcg", {}) or {}
        style = str(pcg.get("visual_style") or "").lower() if isinstance(pcg, dict) else ""
        if geom is None or geom.kind != "asset" or "photoreal_vehicle" not in (node.tags or []):
            failures.append((node.id, "vehicle is not a photoreal AssetGeom"))
        elif style != "photoreal" or pcg.get("role") != "vehicle" or not ref.mesh_rel_path:
            failures.append((node.id, f"vehicle style={style!r}"))
        else:
            photoreal += 1
        if geom is None or geom.kind != "asset":
            continue
        t, _ = world.world_pose(node)
        bottom = _independent_asset_bottom(world, node)
        ground = _independent_support_z(context, *t[:2])
        if ground is None or bottom is None or abs(bottom-ground) > .025:
            failures.append((node.id, f"wheel bottom {bottom} vs pavement {ground}"))
        else:
            grounded += 1
            offsets.append(abs(bottom-ground))
        fp = node_footprint(world, node)
        if any(fp.intersection(other).area > .001 for other in footprints):
            failures.append((node.id, "overlapping vehicle bodies"))
        footprints.append(fp)
    if failures:
        findings.append(Finding(code, "error", f"real vehicle gate failures {len(failures)}",
                                {"failures": failures[:12]}))
    ok = bool(vehicles) and not failures and photoreal == len(vehicles)
    findings.append(Finding(code, "info" if ok else "error",
                            f"photoreal vehicles {photoreal}/{len(vehicles)}, grounded {grounded}/{len(vehicles)}",
                            {"vehicle_count": len(vehicles), "photoreal_count": photoreal,
                             "grounded_count": grounded, "failures": len(failures)}))
    return findings, {"vehicle_count": len(vehicles), "photoreal_count": photoreal,
                      "grounded_count": grounded, "max_contact_error_m": max(offsets, default=None), "failures": failures}


def gate_visual_fidelity(episode_dir, ontology=None) -> tuple[list[Finding], dict]:
    """Check texture frequency inside each rendered semantic region.

    RGB-only callers retain the lightweight diagnostic. Production episodes
    must supply semantic masks so a textured sky cannot hide a flat ground.
    """
    if episode_dir is None:
        return [Finding("gate_visual_fidelity", "warning", "episode not supplied, texture-frequency gate deferred")], {}
    episode_dir = Path(episode_dir)
    frames_path = episode_dir / "frames.jsonl"
    if not frames_path.is_file():
        return [Finding("gate_visual_fidelity", "error", "episode frames.jsonl missing")], {}
    energies, class_values = [], {}
    for line in frames_path.read_text("utf-8").splitlines():
        if not line.strip():
            continue
        fr = json.loads(line)
        p_rgb = episode_dir / fr.get("files", {}).get("rgb", "")
        if not p_rgb.is_file():
            continue
        rgb = np.asarray(Image.open(p_rgb).convert("L"), dtype=np.float32)
        sem_name = fr.get("files", {}).get("semantic", "")
        p_sem = episode_dir / sem_name if sem_name else None
        if p_sem is not None and p_sem.is_file():
            sem = np.asarray(Image.open(p_sem), dtype=np.int32)
            if sem.ndim == 3:
                sem = sem[..., 0]
            # Interiors exclude object boundaries, where antialiasing supplies
            # artificial gradients. Use ontology classes when available.
            ids = {str(getattr(c, "id", "")): int(getattr(c, "stencil", 0))
                   for c in (getattr(ontology, "classes", []) if ontology is not None else [])}
            if not ids:
                ids = {"grass": 10, "building": 20, "road": 40}
            for cls in ("grass", "building", "road"):
                sid = ids.get(cls)
                if sid is None:
                    continue
                mask = sem == sid
                interior = mask.copy()
                interior[:-1] &= mask[1:]
                interior[1:] &= mask[:-1]
                interior[:, :-1] &= mask[:, 1:]
                interior[:, 1:] &= mask[:, :-1]
                if int(interior.sum()) < 64:
                    continue
                gx = np.zeros_like(rgb); gy = np.zeros_like(rgb)
                gx[:, 1:] = np.abs(rgb[:, 1:] - rgb[:, :-1])
                gy[1:, :] = np.abs(rgb[1:, :] - rgb[:-1, :])
                vals = np.maximum(gx, gy)[interior]
                val = float(np.percentile(vals, 75))
                class_values.setdefault(cls, []).append(val)
                energies.append(val)
        else:
            gx = np.diff(rgb, axis=1); gy = np.diff(rgb, axis=0)
            energies.append(float(np.percentile(np.abs(np.concatenate([gx.ravel(), gy.ravel()])), 75)))
    value = float(np.median(energies)) if energies else 0.0
    # Production regions need a measurable interior signal. A flat constant or
    # a heavily blurred 100x UV regression stays below this floor.
    ok = value >= 1.0 and (not class_values or all(np.median(v) >= 1.0 for v in class_values.values()))
    finding = Finding("gate_visual_fidelity", "info" if ok else "error",
                      f"semantic interior gradient p75 median {value:.3f} (>=1.0)",
                      {"gradient_p75_median": value, "class_gradient_p75": {k: float(np.median(v)) for k,v in class_values.items()}})
    return [finding], {"gradient_p75_median": value, "class_gradient_p75": {k: float(np.median(v)) for k,v in class_values.items()}, "frames": len(energies)}

def run_foundation_gates(world, world_dir, episode_dir=None) -> tuple[list[Finding], dict]:
    findings, metrics = [], {}
    for fn in (gate_grounding, gate_road_continuity, gate_asset_sanity):
        f, m = fn(world, world_dir)
        findings.extend(f)
        metrics[fn.__name__] = m
    f, m = gate_visual_fidelity(episode_dir, world.ontology)
    findings.extend(f)
    metrics["gate_visual_fidelity"] = m
    # M11's facade grammar is opt-in so historical M1-M10 worlds preserve
    # their original foundation contract and proxy hashes.
    if "m11" in world.extensions:
        for fn in (gate_junction_gapless, gate_vegetation_building_clearance,
                   gate_facade_openings, gate_vehicle_real_assets):
            f, m = fn(world, world_dir)
            findings.extend(f)
            metrics[fn.__name__] = m
    if "m12a" in world.extensions:
        from .all_side_facades import gate_all_side_facades
        from .physical_glass import gate_glass_material_physical
        for fn in (gate_all_side_facades, gate_glass_material_physical):
            f, m = fn(world, world_dir)
            findings.extend(f)
            metrics[fn.__name__] = m
    return findings, metrics
