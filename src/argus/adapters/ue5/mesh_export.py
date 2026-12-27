"""Pure-Python OBJ mesh exporter for UE5 procedural geometry (heightfield & prism).

Wavefront OBJ is right-handed; UE5 Interchange (InterchangeOBJTranslator) automatically
converts RH OBJ vertices (x, y, z) -> UE5 LH (x, -y, z) and converts CCW winding to UE5
front-facing triangles. Therefore vertices and outward normals are emitted in RH Z-up
centimetres (100 * p_ir) so imported StaticMeshes align 1:1 with ir.transforms.position("ue5").
"""
from __future__ import annotations

import re
import hashlib
from pathlib import Path

import numpy as np
from shapely.geometry import Polygon
from shapely.ops import triangulate

from ...utils import atomic_write, quat_to_matrix


def safe_name(node_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", node_id)


def normalized_obj_sha256(path: Path) -> str:
    """Hash an OBJ after normalizing line endings and insignificant whitespace."""
    data = Path(path).read_text("utf-8").splitlines()
    normalized = "\n".join(" ".join(line.split()) for line in data if line.strip()) + "\n"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _merge_obj_text(paths: list[Path], out_path: Path) -> dict:
    """Merge baked OBJ files while preserving planar UVs and normals.

    This is deliberately a small OBJ parser for the exporter-owned format. Each
    source is already RH Z-up centimetres and contains v/vt/vn plus triangular
    faces, so offsets are sufficient and no geometry transform is introduced.
    """
    vertices: list[str] = []
    texcoords: list[str] = []
    normals: list[str] = []
    faces: list[str] = []
    v_off = t_off = n_off = 0
    members = 0
    for path in paths:
        members += 1
        local_v = local_t = local_n = 0
        for raw in Path(path).read_text("utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            kind, *rest = line.split()
            if kind == "v":
                vertices.append("v " + " ".join(rest)); local_v += 1
            elif kind == "vt":
                texcoords.append("vt " + " ".join(rest)); local_t += 1
            elif kind == "vn":
                normals.append("vn " + " ".join(rest)); local_n += 1
            elif kind == "f":
                remapped = []
                for token in rest:
                    idx = token.split("/")
                    vi = int(idx[0]) + v_off
                    ti = (int(idx[1]) + t_off) if len(idx) > 1 and idx[1] else None
                    ni = (int(idx[2]) + n_off) if len(idx) > 2 and idx[2] else None
                    remapped.append(f"{vi}/{ti or ''}/{ni or ''}")
                faces.append("f " + " ".join(remapped))
        v_off += local_v
        t_off += local_t
        n_off += local_n
    text = "# Argus UE5 infrastructure batch (RH Z-up cm; planar vt)\n"
    text += "\n".join(vertices + texcoords + normals + faces) + "\n"
    atomic_write(out_path, text)
    return {"vertices": len(vertices), "triangles": len(faces), "members": members}


def _write_obj(verts_cm: np.ndarray, faces: np.ndarray, normals: np.ndarray | None = None) -> str:
    """Emit standard Wavefront OBJ with v (RH Z-up cm), vt (metric planar UVs), vn, and f v/vt/vn."""
    lines = ["# Argus 2.0 UE5 procedural mesh (RH Z-up cm; Interchange OBJ -> UE5 LH cm)"]
    for v in verts_cm:
        lines.append(f"v {v[0]:.4f} {v[1]:.4f} {v[2]:.4f}")
    for v in verts_cm:
        lines.append(f"vt {v[0] * 0.01:.5f} {v[1] * 0.01:.5f}")
    if normals is None:
        acc = np.zeros_like(verts_cm, dtype=float)
        v0 = verts_cm[faces[:, 0]]
        fn = np.cross(verts_cm[faces[:, 1]] - v0, verts_cm[faces[:, 2]] - v0)
        for k in range(3):
            np.add.at(acc, faces[:, k], fn)
        norm = np.linalg.norm(acc, axis=1, keepdims=True)
        normals = np.where(norm > 1e-12, acc / np.maximum(norm, 1e-12), np.array([0.0, 0.0, 1.0]))
    for n in normals:
        lines.append(f"vn {n[0]:.6f} {n[1]:.6f} {n[2]:.6f}")
    for a, b, c in faces + 1:
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
    return "\n".join(lines) + "\n"


def write_obj_flat_normals(verts: np.ndarray, faces: np.ndarray,
                           header: str = "# Argus UE5 flat-normal mesh (RH Z-up cm)") -> str:
    """Serialize an OBJ with independent vertices and one planar normal per face.

    Roof facets must not share smoothed vertex normals. Duplicating each triangle
    vertex makes the hard-normal contract explicit to Interchange and preserves
    the input AABB and winding exactly.
    """
    vertices = np.asarray(verts, dtype=np.float64)
    triangles = np.asarray(faces, dtype=np.int32)
    if triangles.ndim != 2 or triangles.shape[1] != 3:
        raise ValueError("flat-normal OBJ requires triangular faces")
    if len(triangles) == 0:
        return header + "\n"
    flat = vertices[triangles].reshape(-1, 3)
    a, b, c = flat[0::3], flat[1::3], flat[2::3]
    fn = np.cross(b - a, c - a)
    lengths = np.linalg.norm(fn, axis=1, keepdims=True)
    normals = fn / np.maximum(lengths, 1e-12)
    flat_normals = np.repeat(normals, 3, axis=0)
    flat_faces = np.arange(len(flat), dtype=np.int32).reshape(-1, 3)
    return _write_obj(flat, flat_faces, flat_normals).replace(
        "# Argus UE5 procedural mesh (RH Z-up cm; Interchange OBJ -> UE5 LH cm)", header, 1
    )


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
    """Tessellate heightfield into a RH Z-up cm OBJ mesh (UE Interchange negates Y -> LH cm)."""
    hs = h[::step, ::step]
    ny, nx = hs.shape
    xs = xmin + np.arange(nx) * dx * step
    ys = ymin + np.arange(ny) * dy * step
    X, Y = np.meshgrid(xs, ys)
    verts_cm = np.stack([X.ravel(), Y.ravel(), hs.ravel()], axis=1) * 100.0
    idx = np.arange(nx * ny).reshape(ny, nx)
    a = idx[:-1, :-1].ravel()
    b = idx[:-1, 1:].ravel()
    c = idx[1:, 1:].ravel()
    e = idx[1:, :-1].ravel()
    # Standard RH CCW winding -> +Z normals; Interchange converts RH CCW -> UE LH front-face.
    faces = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, e], 1)])
    gy, gx = np.gradient(hs, dy * step, dx * step)
    n_rh = np.stack([-gx.ravel(), -gy.ravel(), np.ones(nx * ny)], axis=1)
    n_rh /= np.linalg.norm(n_rh, axis=1, keepdims=True)
    atomic_write(out_path, _write_obj(verts_cm, faces, n_rh))
    return {"vertices": int(len(verts_cm)), "triangles": int(len(faces))}


def export_prism_obj(polygon: list[tuple[float, float]], holes: list[list[tuple[float, float]]],
                     height: float, t_world: np.ndarray, q_world: np.ndarray,
                     scale_ir: np.ndarray, out_path: Path) -> dict:
    """Tessellate a vertical prism (with optional holes) into a RH Z-up cm OBJ mesh."""
    poly = Polygon(polygon, holes or None)
    if not poly.is_valid:
        poly = poly.buffer(0)
    rot = quat_to_matrix(q_world)

    def to_rh_cm(pt_local: np.ndarray) -> np.ndarray:
        return (rot @ (pt_local * scale_ir) + t_world) * 100.0

    # Cap triangulation via Shapely Delaunay filtered to interior of polygon (handles holes).
    raw_tris = triangulate(poly)
    cap_tris_2d = []
    for tri in raw_tris:
        if tri.area > 1e-10 and poly.covers(tri.representative_point()):
            coords = list(tri.exterior.coords)[:3]
            cap_tris_2d.append(coords)
    if not cap_tris_2d:
        ext = list(poly.exterior.coords)[:-1]
        for i in range(1, len(ext) - 1):
            cap_tris_2d.append([ext[0], ext[i], ext[i + 1]])

    verts: list[np.ndarray] = []
    faces: list[tuple[int, int, int]] = []
    exp_n: list[np.ndarray] = []

    def add_tri(p0_l, p1_l, p2_l, n_local):
        base = len(verts)
        verts.extend([to_rh_cm(p0_l), to_rh_cm(p1_l), to_rh_cm(p2_l)])
        faces.append((base, base + 1, base + 2))
        nw = rot @ n_local
        ln = float(np.linalg.norm(nw))
        exp_n.append(nw / ln if ln > 1e-12 else np.array([0.0, 0.0, 1.0]))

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
    n_arr = np.repeat(np.asarray(exp_n, dtype=float), 3, axis=0)
    atomic_write(out_path, _write_obj(v_arr, f_arr, n_arr))
    return {"vertices": int(len(v_arr)), "triangles": int(len(f_arr))}
