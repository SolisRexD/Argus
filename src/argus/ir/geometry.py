"""Shared geometry helpers over the IR (shapely/numpy only, no engine deps)."""
from __future__ import annotations

import numpy as np
from shapely.geometry import LineString, Point, Polygon

from .core import Node, WorldSpec


def effective_geometry(world: WorldSpec, node: Node):
    """AssetGeom resolves to its AssetRef.fallback bbox primitive (M3a)."""
    g = node.geometry
    if g is not None and g.kind == "asset":
        ref = next((a for a in world.assets if a.asset_id == g.asset_id), None)
        if ref is not None and ref.fallback is not None:
            return ref.fallback
        from .core import PrimitiveGeom
        return PrimitiveGeom(shape="box", size=(1.0, 1.0, 1.0))
    return g


def chain_scale(world: WorldSpec, node: Node) -> np.ndarray:
    s = np.array(node.transform.s, float)
    cur = node
    while cur.parent != "root":
        cur = world.node(cur.parent)
        s = s * np.array(cur.transform.s, float)
    return s


def node_footprint(world: WorldSpec, node: Node) -> Polygon | None:
    """World-XY footprint polygon of a node's geometry (None for heightfield)."""
    g = effective_geometry(world, node)
    if g is None:
        return None
    t, q = world.world_pose(node)
    from ..utils import quat_to_matrix
    rot = quat_to_matrix(q)
    s = chain_scale(world, node)

    def to_world(pts):
        pts = np.asarray(pts, float)
        return (rot @ (pts * s).T).T[:, :2] + t[:2]

    if g.kind == "primitive":
        if g.shape == "box":
            hx, hy = g.size[0] / 2, g.size[1] / 2   # to_world applies scale once
            local = [(-hx, -hy, 0), (hx, -hy, 0), (hx, hy, 0), (-hx, hy, 0)]
            return Polygon(to_world(local))
        if g.shape == "cylinder":
            return Point(t[:2]).buffer(g.radius * max(s[0], s[1]), quad_segs=16)
        outer = to_world([(x, y, 0.0) for x, y in g.polygon])
        holes = [to_world([(x, y, 0.0) for x, y in h]) for h in g.holes]
        return Polygon(outer, holes)
    if g.kind == "heightfield":
        sx, sy = g.size
        local = [(-sx / 2, -sy / 2, 0), (sx / 2, -sy / 2, 0), (sx / 2, sy / 2, 0), (-sx / 2, sy / 2, 0)]
        return Polygon(to_world(local))
    return None


def node_z_range(world: WorldSpec, node: Node) -> tuple[float, float] | None:
    g = effective_geometry(world, node)
    if g is None:
        return None
    t, _ = world.world_pose(node)
    s = chain_scale(world, node)
    if g.kind == "primitive":
        if g.shape == "box":
            hz = g.size[2] / 2 * s[2]
            return t[2] - hz, t[2] + hz
        if g.shape == "cylinder":
            hz = g.height / 2 * s[2]
            return t[2] - hz, t[2] + hz
        return t[2], t[2] + g.height * s[2]  # prism: base at local z=0
    if g.kind == "heightfield":
        return None
    return None


def heightfield_grid(world: WorldSpec, node: Node, world_dir=None):
    """Return (heights[rows, cols], xmin, ymin, dx, dy) in world coords."""
    g = node.geometry
    assert g.kind == "heightfield"
    if world_dir is None:
        raise ValueError("world_dir required to read heightfield attachment")
    from .io import load_attachment
    h = load_attachment(world_dir, g.file)
    t, _ = world.world_pose(node)
    sx, sy = g.size
    xmin, ymin = t[0] - sx / 2, t[1] - sy / 2
    return h, xmin, ymin, sx / (g.cols - 1), sy / (g.rows - 1)


def sample_heightfield(h, xmin, ymin, dx, dy, xs, ys):
    """Bilinear sample; clamped at borders. xs/ys are 1-D arrays."""
    rows, cols = h.shape
    fx = np.clip((np.asarray(xs) - xmin) / dx, 0, cols - 1 - 1e-9)
    fy = np.clip((np.asarray(ys) - ymin) / dy, 0, rows - 1 - 1e-9)
    x0 = fx.astype(int); y0 = fy.astype(int)
    tx = fx - x0; ty = fy - y0
    return (h[y0, x0] * (1 - tx) * (1 - ty) + h[y0, x0 + 1] * tx * (1 - ty)
            + h[y0 + 1, x0] * (1 - tx) * ty + h[y0 + 1, x0 + 1] * tx * ty)


def resample_polyline(pts, step: float) -> np.ndarray:
    """Resample a 2D/3D polyline at fixed arc-length step (keeps endpoints)."""
    pts = np.asarray(pts, float)
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    total = float(seg.sum())
    if total == 0:
        return pts[:1]
    n = max(int(np.ceil(total / step)), 1)
    s = np.linspace(0.0, total, n + 1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    out = np.empty((len(s), pts.shape[1]))
    for d in range(pts.shape[1]):
        out[:, d] = np.interp(s, cum, pts[:, d])
    return out


def lane_polygon(lane) -> Polygon:
    return LineString([(p[0], p[1]) for p in lane.centerline]).buffer(
        lane.width_m / 2, cap_style="flat", join_style="round")


def lane_boundaries(lane) -> tuple[np.ndarray, np.ndarray]:
    """Left/right boundary polylines offset from the centerline (world XY, z kept)."""
    pts = np.asarray(lane.centerline, float)
    # 2nd-order endpoint differences recover exact analytical tangents on quadratic Bezier turns
    # so junction boundary corners meet adjacent straight lanes to <1 mm.
    order = 2 if len(pts) >= 3 else 1
    tan = np.gradient(pts[:, :2], axis=0, edge_order=order)
    tan /= np.linalg.norm(tan, axis=1, keepdims=True)
    nor = np.column_stack([-tan[:, 1], tan[:, 0]])  # left normal (rot +90)
    left = pts.copy(); right = pts.copy()
    left[:, :2] += nor * (lane.width_m / 2)
    right[:, :2] -= nor * (lane.width_m / 2)
    return left, right
