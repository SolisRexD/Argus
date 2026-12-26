"""Physical channel continuity and bridge clearance from serialized triangles."""
from __future__ import annotations

import numpy as np
import shapely

from ..ir.geometry import (heightfield_grid, mesh_world_vertices, node_footprint, resample_polyline,
                           sample_heightfield)


def _surfaces(world, node, world_dir):
    vertices, faces = mesh_world_vertices(world, node, world_dir)
    xyz = vertices[faces]
    normal = np.cross(xyz[:, 1]-xyz[:, 0], xyz[:, 2]-xyz[:, 0])
    # Ignore vertical skirts. Each remaining triangle has a single affine height.
    valid = abs(normal[:, 2]) > 1e-8
    xyz, normal = xyz[valid], normal[valid]
    slopes = -normal[:, :2] / normal[:, 2, None]
    intercept = xyz[:, 0, 2] - (slopes * xyz[:, 0, :2]).sum(axis=1)
    return shapely.polygons(xyz[:, :, :2]), np.column_stack([slopes, intercept])


def _z(planes, xy):
    return (planes[:, :2] * xy).sum(axis=1) + planes[:, 2]


def measure_water(world, world_dir) -> dict:
    """Minimum asphalt-to-water separation, including bank margins and camber.

    On the intersection of two triangles the difference is affine, so testing
    every vertex of the clipped polygon suffices. This measures the entire wet
    deck, not just its centre or the height declared by the bridge planner.
    """
    site = world.extensions["palimpsest"]
    hydro = site["hydrology"]
    wet = [_surfaces(world, n, world_dir) for n in world.nodes if "water" in n.tags]
    if not wet:
        raise ValueError("missing water geometry")
    triangles, planes = (np.concatenate(items) for items in zip(*wet))
    index = shapely.STRtree(triangles)
    channels = np.vstack([resample_polyline(line, .5) for line in [hydro["main"], *hydro["tributaries"]]])
    xy = channels[:, :2]
    i, j = index.query(shapely.points(xy), predicate="intersects")
    stage = np.full(len(xy), -np.inf)
    np.maximum.at(stage, i, _z(planes[j], xy[i]))
    if not np.isfinite(stage).all():
        raise ValueError(f"water OBJ missing at {np.count_nonzero(~np.isfinite(stage))} channel samples")
    hf = next(n for n in world.nodes if n.geometry and n.geometry.kind == "heightfield")
    bed = sample_heightfield(*heightfield_grid(world, hf, world_dir), *xy.T)
    depth = stage - bed

    gaps = {}
    for n in world.nodes:
        if not (n.geometry and n.geometry.kind == "mesh" and n.semantic and n.semantic.cls == "road"):
            continue
        if not len(index.query(node_footprint(world, n))):
            continue
        deck, deck_planes = _surfaces(world, n, world_dir)
        a, b = index.query(deck, predicate="intersects")
        if not len(a):
            continue
        patches = shapely.intersection(deck[a], triangles[b])
        coords, idx = shapely.get_coordinates(patches, return_index=True)
        clearance = _z(deck_planes[a[idx]], coords) - _z(planes[b[idx]], coords)
        gaps[n.id] = float(clearance.min())
    marked = {"road_" + e["edge_id"] for e in site["graph"]["edges"] if e["is_bridge"]}
    spans = {"road_" + b["edge_id"] for b in site["graph"]["bridges"]}
    return dict(channel_samples=len(xy), dry_samples=int((depth <= 0).sum()),
                min_depth_m=float(depth.min()), max_stage_error_m=float(abs(stage-channels[:, 2]).max()),
                deck_clearance_m=gaps, min_clearance_m=min(gaps.values(), default=0.),
                spans_match=bool(gaps) and set(gaps) == marked == spans)
