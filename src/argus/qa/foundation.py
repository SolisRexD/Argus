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
from shapely.geometry import Point, Polygon
from shapely.strtree import STRtree
from shapely.ops import unary_union

from ..ir.geometry import (chain_scale, heightfield_grid, mesh_world_vertices,
                           node_footprint, node_z_range, sample_heightfield)
from ..validators import Finding


def _triangle_z_at_xy(verts, faces, x: float, y: float):
    """Return the highest triangle-interpolated Z covering an XY point."""
    best = None
    for face in faces:
        a, b, c = (verts[int(i)] for i in face)
        den = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(float(den)) < 1e-10:
            continue
        u = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / den
        v = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / den
        w = 1.0 - u - v
        if u >= -1e-7 and v >= -1e-7 and w >= -1e-7:
            z = float(u * a[2] + v * b[2] + w * c[2])
            best = z if best is None else max(best, z)
    return best


def _support_context(world, world_dir):
    surface_classes = {"road", "sidewalk", "curb_border", "plaza", "crosswalk", "road_marking"}
    records = []
    for surface in world.nodes:
        is_water = "water" in set(surface.tags or []) or (
            surface.semantic is not None and surface.semantic.cls == "water")
        if surface.semantic is None or (surface.semantic.cls not in surface_classes and not is_water):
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
        for idx in tree.query(point, predicate="intersects"):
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
                if grid is None or not (base <= cap <= top + .001):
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
    return findings, metrics
