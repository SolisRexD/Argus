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
from shapely.ops import unary_union

from ..ir.geometry import effective_geometry, heightfield_grid, node_footprint, node_z_range
from ..ir.io import load_attachment
from ..validators import Finding


def _height_or_none(world, world_dir, x: float, y: float):
    hfs = [n for n in world.nodes if n.geometry is not None and n.geometry.kind == "heightfield"]
    if not hfs:
        return None
    h, xmin, ymin, dx, dy = heightfield_grid(world, hfs[0], world_dir)
    if not (xmin <= x <= xmin + dx * (h.shape[1] - 1)
            and ymin <= y <= ymin + dy * (h.shape[0] - 1)):
        return None
    from ..ir.geometry import sample_heightfield
    return float(sample_heightfield(h, xmin, ymin, dx, dy, np.asarray([x]), np.asarray([y]))[0])


def gate_grounding(world, world_dir) -> tuple[list[Finding], dict]:
    findings: list[Finding] = []
    worst = 0.0
    checked = 0
    ignored = {"heightfield", "road", "sidewalk", "curb_border", "crosswalk", "road_marking", "water"}
    for n in world.nodes:
        if n.geometry is None or n.semantic is None or n.semantic.cls in ignored:
            continue
        attrs = n.semantic.attributes or {}
        # Only nodes carrying an explicit grounding contract are checked here.
        # Procedural roofs, lamp heads, bridge rails and facade pieces are
        # intentionally elevated above the terrain and do not represent a
        # ground-contact pivot.
        if attrs.get("support_z") is None and attrs.get("grounding_mode") is None:
            continue
        zr = node_z_range(world, n)
        if zr is None:
            continue
        t, _ = world.world_pose(n)
        support = attrs.get("support_z")
        if support is None:
            support = _height_or_none(world, world_dir, float(t[0]), float(t[1]))
        if support is None:
            continue
        bottom = float(attrs.get("bottom_z", zr[0]))
        err = bottom - float(support)
        checked += 1
        worst = max(worst, err)
        if err > 0.06:
            findings.append(Finding("gate_grounding", "error",
                                   f"{n.id}: bottom floats {err:.3f} m above support",
                                   {"node": n.id, "bottom_z": bottom, "support_z": float(support)}))
    findings.append(Finding("gate_grounding", "info",
                            f"grounded entities {checked}, worst positive error {worst:.4f} m",
                            {"checked": checked, "worst_positive_error_m": worst}))
    return findings, {"checked": checked, "worst_positive_error_m": worst}


def gate_road_continuity(world, world_dir) -> tuple[list[Finding], dict]:
    findings: list[Finding] = []
    if "road_network" not in world.extensions:
        return [Finding("gate_road_continuity", "error", "road network extension missing")], {"junctions": 0}
    rn = world.road_network()
    junctions = 0
    for j in rn.junctions:
        junctions += 1
        p = Polygon(j.polygon)
        if not p.is_valid or p.area <= 0 or not p.exterior.is_ring:
            findings.append(Finding("gate_road_continuity", "error", f"junction {j.id} is not a closed polygon"))
    markings = 0
    for mark in rn.markings:
        if mark.kind != "crosswalk":
            continue
        markings += 1
        line = Polygon(mark.polyline)
        if line.is_empty or not line.is_valid:
            findings.append(Finding("gate_road_continuity", "error", "crosswalk marking is invalid"))
            continue
        # Build one robust union.  Chaining ``Polygon.union`` over thousands
        # of overlapping road tiles can leave a numerically invalid MultiPolygon
        # and falsely reject a crosswalk that is on the paved surface.
        road_parts = [node_footprint(world, n) for n in world.nodes
                      if n.semantic is not None and n.semantic.cls == "road"]
        road_union = unary_union(road_parts).buffer(0) if road_parts else None
        if road_union is not None and not road_union.buffer(0.02).covers(line):
            findings.append(Finding("gate_road_continuity", "error", "crosswalk extends outside paved road"))
    bridge_edges = {str(n.semantic.attributes.get("edge_id")) for n in world.nodes
                    if n.semantic is not None and "bridge" in n.tags
                    and n.semantic.attributes.get("edge_id")}
    bridge_struct = {"abutment": 0, "wing_wall": 0, "pier": 0}
    for n in world.nodes:
        if n.semantic is None:
            continue
        tags = set(n.tags)
        for key in bridge_struct:
            if key in tags:
                bridge_struct[key] += 1
    if bridge_edges and (bridge_struct["abutment"] == 0 or bridge_struct["pier"] == 0):
        findings.append(Finding("gate_road_continuity", "error",
                               "bridge edge lacks abutments or river-bed piers", bridge_struct))
    findings.append(Finding("gate_road_continuity", "info",
                            f"closed junctions {junctions}, crosswalks {markings}, bridge structures {bridge_struct}"))
    return findings, {"junctions": junctions, "crosswalks": markings, "bridge_structures": bridge_struct}


def gate_asset_sanity(world, world_dir) -> tuple[list[Finding], dict]:
    findings: list[Finding] = []
    forbidden = ("boat", "ship", "sail", "buoy", "beacon", "lamp_indoor", "ceiling", "potted", "houseplant")
    forbidden_hits = []
    heights = []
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
                heights.append(float(zr[1] - zr[0]))
    if forbidden_hits:
        findings.append(Finding("gate_asset_sanity", "error",
                               f"forbidden cross-domain assets {len(forbidden_hits)}", {"hits": forbidden_hits[:8]}))
    if heights and max(heights) < 2.5:
        findings.append(Finding("gate_asset_sanity", "error", "all tree instances are implausibly short",
                               {"max_tree_height_m": max(heights)}))
    findings.append(Finding("gate_asset_sanity", "info",
                            f"assets checked {sum(1 for n in world.nodes if n.geometry is not None and n.geometry.kind == 'asset')}, "
                            f"forbidden hits {len(forbidden_hits)}, tree height range "
                            f"{(min(heights), max(heights)) if heights else None}"))
    return findings, {"forbidden_hits": len(forbidden_hits), "tree_height_range_m": [min(heights), max(heights)] if heights else None}


def gate_visual_fidelity(episode_dir) -> tuple[list[Finding], dict]:
    if episode_dir is None:
        return [Finding("gate_visual_fidelity", "warning", "episode not supplied, texture-frequency gate deferred")], {}
    episode_dir = Path(episode_dir)
    frames_path = episode_dir / "frames.jsonl"
    if not frames_path.is_file():
        return [Finding("gate_visual_fidelity", "error", "episode frames.jsonl missing")], {}
    energies = []
    for line in frames_path.read_text("utf-8").splitlines():
        if not line.strip():
            continue
        fr = json.loads(line)
        p = episode_dir / fr.get("files", {}).get("rgb", "")
        if not p.is_file():
            continue
        arr = np.asarray(Image.open(p).convert("L"), dtype=np.float32)
        gx = np.diff(arr, axis=1)
        gy = np.diff(arr, axis=0)
        energies.append(float(np.percentile(np.abs(np.concatenate([gx.ravel(), gy.ravel()])), 75)))
    value = float(np.median(energies)) if energies else 0.0
    # A very low gradient percentile is characteristic of the former 100x UV
    # regression.  Keep the threshold conservative for night/sky dominated views.
    ok = value >= 1.0
    finding = Finding("gate_visual_fidelity", "info" if ok else "error",
                      f"RGB gradient p75 median {value:.3f} (>=1.0)", {"gradient_p75_median": value})
    return [finding], {"gradient_p75_median": value, "frames": len(energies)}


def run_foundation_gates(world, world_dir, episode_dir=None) -> tuple[list[Finding], dict]:
    findings, metrics = [], {}
    for fn in (gate_grounding, gate_road_continuity, gate_asset_sanity):
        f, m = fn(world, world_dir)
        findings.extend(f)
        metrics[fn.__name__] = m
    f, m = gate_visual_fidelity(episode_dir)
    findings.extend(f)
    metrics["gate_visual_fidelity"] = m
    return findings, metrics
