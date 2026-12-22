"""Pure-Python OBJ mesh exporter for UE5 procedural geometry (heightfield & prism).

Vertices are transformed through argus.ir.transforms.position("ue5", ...) so every
vertex is already in UE5 left-handed centimetres (convert_scene=False on import),
with explicit outward normals and consistent triangle winding.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
from shapely.geometry import Polygon
from shapely.ops import triangulate

from ...ir.transforms import position
from ...utils import atomic_write, quat_to_matrix


def safe_name(node_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", node_id)


def _write_obj(verts_ue: np.ndarray, faces: np.ndarray, normals_ue: np.ndarray | None = None) -> str:
    """Emit standard Wavefront OBJ with v, vn, and 1-indexed f v//vn."""
    lines = ["# Argus 2.0 UE5 LH-cm procedural mesh (convert_scene=False)"]
    for v in verts_ue:
        lines.append(f"v {v[0]:.4f} {v[1]:.4f} {v[2]:.4f}")
    if normals_ue is None:
        acc = np.zeros_like(verts_ue, dtype=float)
        v0 = verts_ue[faces[:, 0]]
        fn = np.cross(verts_ue[faces[:, 1]] - v0, verts_ue[faces[:, 2]] - v0)
        for k in range(3):
            np.add.at(acc, faces[:, k], fn)
        norm = np.linalg.norm(acc, axis=1, keepdims=True)
        normals_ue = np.where(norm > 1e-12, acc / np.maximum(norm, 1e-12), np.array([0.0, 0.0, 1.0]))
    for n in normals_ue:
        lines.append(f"vn {n[0]:.6f} {n[1]:.6f} {n[2]:.6f}")
    for a, b, c in faces + 1:
        lines.append(f"f {a}//{a} {b}//{b} {c}//{c}")
    return "\n".join(lines) + "\n"


def _orient_faces(verts: np.ndarray, faces: np.ndarray, expected_normals: np.ndarray) -> np.ndarray:
    """Ensure every triangle's RH cross product agrees with expected_normals."""
    out = faces.copy()
    v0, v1, v2 = verts[out[:, 0]], verts[out[:, 1]], verts[out[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    dots = np.einsum("ij,ij->i", fn, expected_normals)
    flip = dots < 0
    if np.any(flip):
        out[flip, 1], out[flip, 2] = out[flip, 2].copy(), out[flip, 1].copy()
    return out


def export_heightfield_obj(h: np.ndarray, xmin: float, ymin: float, dx: float, dy: float,
                           out_path: Path, step: int = 1) -> dict:
    """Tessellate heightfield into a UE5 LH-cm OBJ mesh (world-origin baked)."""
    hs = h[::step, ::step]
    ny, nx = hs.shape
    xs = xmin + np.arange(nx) * dx * step
    ys = ymin + np.arange(ny) * dy * step
    X, Y = np.meshgrid(xs, ys)
    pts_ir = np.stack([X.ravel(), Y.ravel(), hs.ravel()], axis=1)
    verts_ue = np.array([position("ue5", p) for p in pts_ir], dtype=float)
    idx = np.arange(nx * ny).reshape(ny, nx)
    a = idx[:-1, :-1].ravel()
    b = idx[:-1, 1:].ravel()
    c = idx[1:, 1:].ravel()
    e = idx[1:, :-1].ravel()
    # Mirror Y flips RH cross sign -> (a, c, b) and (a, e, c) keep +Z normals.
    faces = np.concatenate([np.stack([a, c, b], 1), np.stack([a, e, c], 1)])
    gy, gx = np.gradient(hs, dy * step, dx * step)
    # IR normal = (-gx, -gy, 1); under UE Y-mirror -> (-gx, +gy, 1).
    n_ue = np.stack([-gx.ravel(), gy.ravel(), np.ones(nx * ny)], axis=1)
    n_ue /= np.linalg.norm(n_ue, axis=1, keepdims=True)
    atomic_write(out_path, _write_obj(verts_ue, faces, n_ue))
    return {"vertices": int(len(verts_ue)), "triangles": int(len(faces))}


def export_prism_obj(polygon: list[tuple[float, float]], holes: list[list[tuple[float, float]]],
                     height: float, t_world: np.ndarray, q_world: np.ndarray,
                     scale_ir: np.ndarray, out_path: Path) -> dict:
    """Tessellate a vertical prism (with optional holes) into a UE5 LH-cm OBJ mesh."""
    poly = Polygon(polygon, holes or None)
    if not poly.is_valid:
        poly = poly.buffer(0)
    rot = quat_to_matrix(q_world)

    def to_ue(pt_local: np.ndarray) -> np.ndarray:
        w = rot @ (pt_local * scale_ir) + t_world
        return position("ue5", w)

    # Cap triangulation via Shapely Delaunay filtered to interior of polygon (handles holes).
    raw_tris = triangulate(poly)
    cap_tris_2d = []
    for tri in raw_tris:
        if tri.area > 1e-10 and poly.covers(tri.representative_point()):
            coords = list(tri.exterior.coords)[:3]
            cap_tris_2d.append(coords)
    if not cap_tris_2d:
        # Fallback fan for tiny degenerate polygons
        ext = list(poly.exterior.coords)[:-1]
        for i in range(1, len(ext) - 1):
            cap_tris_2d.append([ext[0], ext[i], ext[i + 1]])

    verts: list[np.ndarray] = []
    faces: list[tuple[int, int, int]] = []
    exp_n: list[np.ndarray] = []

    def add_tri(p0_l, p1_l, p2_l, n_local):
        base = len(verts)
        verts.extend([to_ue(p0_l), to_ue(p1_l), to_ue(p2_l)])
        faces.append((base, base + 1, base + 2))
        nw = rot @ n_local
        n_ue = np.array([nw[0], -nw[1], nw[2]], dtype=float)
        ln = float(np.linalg.norm(n_ue))
        exp_n.append(n_ue / ln if ln > 1e-12 else np.array([0.0, 0.0, 1.0]))

    # Top (z = height) and bottom (z = 0) caps
    for c0, c1, c2 in cap_tris_2d:
        add_tri(np.array([c0[0], c0[1], height]),
                np.array([c1[0], c1[1], height]),
                np.array([c2[0], c2[1], height]),
                np.array([0.0, 0.0, 1.0]))
        add_tri(np.array([c0[0], c0[1], 0.0]),
                np.array([c2[0], c2[1], 0.0]),
                np.array([c1[0], c1[1], 0.0]),
                np.array([0.0, 0.0, -1.0]))

    # Side walls (exterior + interior hole rings)
    rings = [(list(poly.exterior.coords)[:-1], False)] + [
        (list(r.coords)[:-1], True) for r in poly.interiors
    ]
    for ring, is_hole in rings:
        # Ensure CCW for exterior, CW for hole so outward wall normal is (ey, -ex, 0).
        area2 = sum(ring[i][0] * ring[(i + 1) % len(ring)][1]
                    - ring[(i + 1) % len(ring)][0] * ring[i][1]
                    for i in range(len(ring)))
        if (not is_hole and area2 < 0) or (is_hole and area2 > 0):
            ring = list(reversed(ring))
        m = len(ring)
        for i in range(m):
            x0, y0 = ring[i]
            x1, y1 = ring[(i + 1) % m]
            ex, ey = x1 - x0, y1 - y0
            ln = float(np.hypot(ex, ey))
            if ln < 1e-9:
                continue
            n_loc = np.array([ey / ln, -ex / ln, 0.0])
            b0 = np.array([x0, y0, 0.0])
            b1 = np.array([x1, y1, 0.0])
            t0 = np.array([x0, y0, height])
            t1 = np.array([x1, y1, height])
            add_tri(b0, b1, t1, n_loc)
            add_tri(b0, t1, t0, n_loc)

    v_arr = np.asarray(verts, dtype=float)
    f_arr = _orient_faces(v_arr, np.asarray(faces, dtype=np.int32), np.asarray(exp_n, dtype=float))
    # Per-vertex normals match per-triangle flat normals (vertices are unshared per face).
    n_arr = np.repeat(np.asarray(exp_n, dtype=float), 3, axis=0)
    atomic_write(out_path, _write_obj(v_arr, f_arr, n_arr))
    return {"vertices": int(len(v_arr)), "triangles": int(len(f_arr))}
