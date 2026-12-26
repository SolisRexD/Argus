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
    if g.kind == "mesh":
        if g.footprint and len(g.footprint) >= 3:
            poly = Polygon(to_world([(x, y, 0.0) for x, y in g.footprint]))
            return poly if poly.is_valid else poly.buffer(0)
        if g.bounds_min is not None and g.bounds_max is not None:
            x0, y0, _ = g.bounds_min
            x1, y1, _ = g.bounds_max
            return Polygon(to_world([(x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0)]))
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
    if g.kind == "mesh" and g.bounds_min is not None and g.bounds_max is not None:
        return float(t[2] + g.bounds_min[2] * s[2]), float(t[2] + g.bounds_max[2] * s[2])
    if g.kind == "heightfield":
        return None
    return None


def load_obj_mesh(path) -> tuple[np.ndarray, np.ndarray]:
    """Parse a Wavefront OBJ file into (verts [V,3] float64, faces [F,3] int32)."""
    verts, faces = [], []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("v "):
                parts = line.split()
                verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif line.startswith("f "):
                idx = [int(tok.split("/")[0]) - 1 for tok in line.split()[1:]]
                for k in range(1, len(idx) - 1):
                    faces.append((idx[0], idx[k], idx[k + 1]))
    v = np.asarray(verts, dtype=np.float64) if verts else np.zeros((0, 3), dtype=np.float64)
    fc = np.asarray(faces, dtype=np.int32) if faces else np.zeros((0, 3), dtype=np.int32)
    return v, fc


def write_obj_mesh(verts: np.ndarray, faces: np.ndarray, normals: np.ndarray | None = None,
                   header: str = "# Argus 2.0 MeshGeom (RH Z-up metres)") -> str:
    """Serialize (verts [V,3], faces [F,3]) to Wavefront OBJ with planar vt UVs and smooth vn."""
    verts = np.asarray(verts, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int32)
    if normals is None:
        acc = np.zeros_like(verts)
        if len(faces):
            v0 = verts[faces[:, 0]]
            fn = np.cross(verts[faces[:, 1]] - v0, verts[faces[:, 2]] - v0)
            for k in range(3):
                np.add.at(acc, faces[:, k], fn)
        nrm = np.linalg.norm(acc, axis=1, keepdims=True)
        normals = np.where(nrm > 1e-12, acc / np.maximum(nrm, 1e-12), np.array([0.0, 0.0, 1.0]))
    lines = [header]
    lines.extend(f"v {x:.5f} {y:.5f} {z:.5f}" for x, y, z in verts)
    lines.extend(f"vt {x:.4f} {y:.4f}" for x, y, _ in verts)
    lines.extend(f"vn {x:.6f} {y:.6f} {z:.6f}" for x, y, z in normals)
    lines.extend(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}" for a, b, c in (faces + 1))
    return "\n".join(lines) + "\n"


def mesh_world_vertices(world: WorldSpec, node: Node, world_dir) -> tuple[np.ndarray, np.ndarray]:
    """Load MeshGeom OBJ and transform vertices to IR world ENU coordinates."""
    from pathlib import Path
    from ..utils import quat_to_matrix
    verts, faces = load_obj_mesh(Path(world_dir) / node.geometry.file)
    t, q = world.world_pose(node)
    s = chain_scale(world, node)
    R = quat_to_matrix(q)
    return (R @ (verts * s).T).T + t, faces


def rasterize_mesh_top_z(verts_xy_z: np.ndarray, faces: np.ndarray,
                         xs_1d: np.ndarray, ys_1d: np.ndarray) -> np.ndarray:
    """Rasterize top-facing (+Z) triangles of a 3D mesh onto a regular 2D grid.

    Returns float32 array of shape (len(ys_1d), len(xs_1d)) with NaN outside mesh.
    Supports ascending or descending ys_1d (e.g. GeoTIFF north-up or heightfield south-up).
    """
    H, W = len(ys_1d), len(xs_1d)
    out = np.full((H, W), np.nan, dtype=np.float32)
    if len(faces) == 0 or H == 0 or W == 0:
        return out
    dx = float(xs_1d[1] - xs_1d[0]) if W > 1 else 1.0
    dy = float(ys_1d[1] - ys_1d[0]) if H > 1 else 1.0
    x0_g, y0_g = float(xs_1d[0]), float(ys_1d[0])
    v0 = verts_xy_z[faces[:, 0]]
    v1 = verts_xy_z[faces[:, 1]]
    v2 = verts_xy_z[faces[:, 2]]
    e1 = v1 - v0
    e2 = v2 - v0
    # Signed 2D area (twice); keep top-facing triangles (nz > 0) or non-vertical triangles
    det = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
    # Compute all face normals together; per-triangle np.cross dominates dense ribbons.
    lengths = np.linalg.norm(np.cross(e1, e2), axis=1)
    valid = (np.abs(det) > 1e-8) & (lengths >= 1e-9) & (np.abs(det) >= .25 * lengths)
    for i in np.nonzero(valid)[0]:
        a, b, c = v0[i], v1[i], v2[i]
        minx, maxx = min(a[0], b[0], c[0]), max(a[0], b[0], c[0])
        miny, maxy = min(a[1], b[1], c[1]), max(a[1], b[1], c[1])
        c0 = max(0, int(np.floor((minx - x0_g) / dx)))
        c1 = min(W - 1, int(np.ceil((maxx - x0_g) / dx)))
        if dy > 0:
            r0 = max(0, int(np.floor((miny - y0_g) / dy)))
            r1 = min(H - 1, int(np.ceil((maxy - y0_g) / dy)))
        else:
            r0 = max(0, int(np.floor((maxy - y0_g) / dy)))
            r1 = min(H - 1, int(np.ceil((miny - y0_g) / dy)))
        if c0 > c1 or r0 > r1:
            continue
        gx = xs_1d[c0:c1 + 1][None, :]
        gy = ys_1d[r0:r1 + 1][:, None]
        inv_d = 1.0 / det[i]
        u = ((b[1] - c[1]) * (gx - c[0]) + (c[0] - b[0]) * (gy - c[1])) * inv_d
        v = ((c[1] - a[1]) * (gx - c[0]) + (a[0] - c[0]) * (gy - c[1])) * inv_d
        w = 1.0 - u - v
        hit = (u >= -1e-4) & (v >= -1e-4) & (w >= -1e-4)
        if not hit.any():
            continue
        z_tri = (u * a[2] + v * b[2] + w * c[2]).astype(np.float32)
        sub = out[r0:r1 + 1, c0:c1 + 1]
        upd = hit & (np.isnan(sub) | (z_tri > sub))
        sub[upd] = z_tri[upd]
    return out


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


def paved_heightfield_mask(world: WorldSpec, hf_node: Node, world_dir) -> np.ndarray:
    """Boolean [rows, cols] mask of heightfield cells covered by paved roads/curbs/sidewalks."""
    h, xmin, ymin, dx, dy = heightfield_grid(world, hf_node, world_dir)
    rows, cols = h.shape
    mask = np.zeros((rows, cols), dtype=bool)
    xs = xmin + np.arange(cols) * dx
    ys = ymin + np.arange(rows) * dy
    for n in world.nodes:
        if n.semantic is None or n.semantic.cls not in ("road", "sidewalk", "curb_border") or n.id == hf_node.id:
            continue
        if n.geometry is not None and n.geometry.kind == "mesh":
            verts, faces = mesh_world_vertices(world, n, world_dir)
            zt = rasterize_mesh_top_z(verts, faces, xs, ys)
            mask |= np.isfinite(zt)
        else:
            fp = node_footprint(world, n)
            if fp is None or fp.is_empty:
                continue
            b0, b1, b2, b3 = fp.bounds
            c0 = max(0, int(np.floor((b0 - xmin) / dx)))
            c1 = min(cols - 1, int(np.ceil((b2 - xmin) / dx)))
            r0 = max(0, int(np.floor((b1 - ymin) / dy)))
            r1 = min(rows - 1, int(np.ceil((b3 - ymin) / dy)))
            if r0 <= r1 and c0 <= c1:
                mask[r0:r1 + 1, c0:c1 + 1] = True
    return mask


def downsample_heightfield_carve_safe(h: np.ndarray, stride: int, paved_mask: np.ndarray | None = None) -> np.ndarray:
    """Stride-downsample a heightfield without bridging coarse triangles over carved road channels.

    Any coarse vertex whose ±(stride+1) fine neighborhood touches a paved cell takes the minimum
    height in that neighborhood (strictly preserving Gate-1 road clearance on the coarser mesh),
    while open hillside terrain away from roads keeps exact sampled elevation.
    """
    if stride <= 1:
        return h
    rows, cols = h.shape
    out = h[::stride, ::stride].copy()
    if paved_mask is None or not paved_mask.any():
        return out
    rad = stride + 1
    cr_idx = np.arange(0, rows, stride)
    cc_idx = np.arange(0, cols, stride)
    for ir, r in enumerate(cr_idx):
        r0, r1 = max(0, r - rad), min(rows, r + rad + 1)
        if not paved_mask[r0:r1].any():
            continue
        for ic, c in enumerate(cc_idx):
            c0, c1 = max(0, c - rad), min(cols, c + rad + 1)
            if paved_mask[r0:r1, c0:c1].any():
                out[ir, ic] = float(np.min(h[r0:r1, c0:c1]))
    return out


def terrain_lod(world: WorldSpec, node: Node, world_dir, h: np.ndarray, stride: int) -> np.ndarray:
    """Coarsen once for preview/physics, preserving roads and narrow watercourses."""
    if stride <= 1:
        return h
    mask = paved_heightfield_mask(world, node, world_dir)
    coarse = downsample_heightfield_carve_safe(h, stride, mask)
    if "palimpsest" in world.extensions:
        hydro = world.extensions["palimpsest"]["hydrology"]
        grid = hydro["grid"]
        _keep_channels_open(coarse, grid["origin"], stride * grid["dx"],
                            [hydro["main"], *hydro["tributaries"]])
    return coarse


def _keep_channels_open(z, origin, step, channels):
    """Prevent a diagonal between two dry banks from damming a sub-cell stream.

    Lower only the incident cells by the missing headroom. Sharing the maximum
    correction across stations avoids summing cuts, even at confluences.
    """
    x, y, stage = np.vstack([resample_polyline(line, .25) for line in channels]).T
    u = np.clip((x-origin[0])/step, 0., z.shape[1]-1-1e-9)
    v = np.clip((y-origin[1])/step, 0., z.shape[0]-1-1e-9)
    i, j = u.astype(int), v.astype(int)
    a, b = u-i, v-j
    sw, se, nw, ne = z[j, i], z[j, i+1], z[j+1, i], z[j+1, i+1]
    diagonal = sw + (ne-sw)*np.minimum(a, b) + (se-sw)*np.maximum(a-b, 0) + (nw-sw)*np.maximum(b-a, 0)
    bilinear = (1-b)*((1-a)*sw+a*se) + b*((1-a)*nw+a*ne)
    cut = np.maximum(diagonal, bilinear) - stage + .12
    delta = np.zeros_like(z)
    for dj, di in ((0, 0), (0, 1), (1, 0), (1, 1)):
        np.maximum.at(delta, (j+dj, i+di), cut)
    z -= delta


def quadratic_bezier(p0, p1, p2, step=0.5):
    p0, p1, p2 = map(lambda p: np.asarray(p, float), (p0, p1, p2))
    approx = np.linalg.norm(p1 - p0) + np.linalg.norm(p2 - p1)
    n = max(int(np.ceil(approx / step)), 2)
    t = np.linspace(0, 1, n + 1)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2
