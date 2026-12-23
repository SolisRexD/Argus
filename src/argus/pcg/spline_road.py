"""Universal terrain-coupled 3D spline road & cut-and-fill PCG kernel.

Domain- and engine-agnostic building blocks (RFC-0002 / Stage 1):
- TopographyField: composable macro terrain (multi-octave hills + gaussian hills/basins/ridges).
- SplineRoadGraph: arbitrary planar/curved road graph with Catmull-Rom splines, variable
  lane widths (pinch points / passing bays), superelevation banking, and smooth 3D micro-relief
  (cosine speed humps, asymmetric bowl potholes, washboard ripples).
- drape_and_smooth_vertical(): drapes any spline road onto TopographyField with grade limits
  and C1 continuity at junctions.
- sweep_road_ribbon() / sweep_flank_curb(): derives continuous 3D triangle meshes (MeshGeom)
  plus matching 2D footprints directly from the parametric spline (Single Generative Truth).
- apply_cut_and_fill_dtm(): smoothstep embankment/cut-slope shoulder blending + Gate-1 carve.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
from typing import Callable

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union


@dataclass
class TerrainFeature:
    kind: str  # "hill" | "basin" | "ridge"
    x: float
    y: float
    amplitude: float   # + for hill/ridge, - for basin
    radius_x: float
    radius_y: float | None = None
    yaw_rad: float = 0.0


class TopographyField:
    """Composable continuous 2D elevation field z(x, y) (RH Z-up metres)."""

    def __init__(self, seed: int, base_amp: float = 3.5, wavelength_m: float = 110.0,
                 features: list[TerrainFeature] | None = None, slope_xy: tuple[float, float] = (0.0, 0.0)):
        rng = random.Random(seed)
        self.base_amp = float(base_amp)
        self.slope_xy = (float(slope_xy[0]), float(slope_xy[1]))
        self.features = list(features or [])
        self._waves: list[tuple[float, float, float, float]] = []
        # 4 multi-octave directional waves (organic rolling hills without grid alignment)
        for oct_i, weight in enumerate((0.55, 0.27, 0.12, 0.06)):
            wl = wavelength_m / (1.85 ** oct_i)
            k = 2.0 * math.pi / max(wl, 8.0)
            ang = rng.uniform(0.0, 2.0 * math.pi)
            phase = rng.uniform(0.0, 2.0 * math.pi)
            self._waves.append((k * math.cos(ang), k * math.sin(ang), phase, self.base_amp * weight))

    def eval(self, x, y):
        xa = np.asarray(x, dtype=np.float64)
        ya = np.asarray(y, dtype=np.float64)
        z = self.slope_xy[0] * xa + self.slope_xy[1] * ya
        for kx, ky, ph, amp in self._waves:
            z = z + amp * np.sin(kx * xa + ky * ya + ph)
        for feat in self.features:
            dx = xa - feat.x
            dy = ya - feat.y
            c, s = math.cos(-feat.yaw_rad), math.sin(-feat.yaw_rad)
            lx = c * dx - s * dy
            ly = s * dx + c * dy
            rx = max(feat.radius_x, 1.0)
            ry = max(feat.radius_y if feat.radius_y is not None else feat.radius_x, 1.0)
            r2 = (lx / rx) ** 2 + (ly / ry) ** 2
            z = z + feat.amplitude * np.exp(-0.5 * r2)
        return z

    def eval_scalar(self, x: float, y: float) -> float:
        return float(self.eval(np.array([x]), np.array([y]))[0])


@dataclass
class SurfaceModifier:
    """Micro-relief modifier along a spline road edge (s_frac in [0, 1])."""
    kind: str               # "speed_hump" | "pothole" | "washboard"
    s_frac: float           # normalized arc position along edge
    length_m: float         # longitudinal span
    amplitude_m: float      # + for hump, - for pothole, peak for washboard
    lat_offset_m: float = 0.0  # lateral offset from centerline (for asymmetric potholes)
    lat_radius_m: float = 0.85  # lateral half-width (for potholes)


@dataclass
class PinchModifier:
    """Smooth lane-width narrowing / widening along arc position s_frac."""
    s_frac: float
    length_m: float
    delta_lane_width_m: float  # negative narrows, positive widens


@dataclass
class RoadEdgeSpec:
    edge_id: str
    u: str
    v: str
    control_pts: list[tuple[float, float]]  # 2D waypoints from u to v (inclusive)
    lane_width_m: float = 3.5
    speed_limit_mps: float = 8.33
    road_class: str = "arterial"            # arterial | branch | narrow | serpentine
    max_banking_deg: float = 3.5
    sidewalk_width_m: float = 2.4
    curb_width_m: float = 0.25
    curb_height_m: float = 0.14
    surface_mods: list[SurfaceModifier] = field(default_factory=list)
    pinch_mods: list[PinchModifier] = field(default_factory=list)


def catmull_rom_chain(ctrl_pts: list[tuple[float, float]], step_m: float = 1.5) -> np.ndarray:
    """Sample a C1 centripetal Catmull-Rom spline through 2D control points at ~step_m spacing."""
    pts = np.asarray(ctrl_pts, dtype=np.float64)
    if len(pts) < 2:
        return pts.copy()
    if len(pts) == 2:
        dist = float(np.linalg.norm(pts[1] - pts[0]))
        n = max(2, int(math.ceil(dist / step_m)))
        t = np.linspace(0.0, 1.0, n + 1)[:, None]
        return (1.0 - t) * pts[0] + t * pts[1]
    # Duplicate phantom endpoints by linear reflection for clean endpoint tangents.
    ext = np.vstack([2 * pts[0] - pts[1], pts, 2 * pts[-1] - pts[-2]])
    dense = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        seg_len = float(np.linalg.norm(p2 - p1))
        n = max(4, int(math.ceil(seg_len / (step_m * 0.5))))
        ts = np.linspace(0.0, 1.0, n, endpoint=(i == len(ext) - 3))
        for t in ts:
            t2, t3 = t * t, t * t * t
            q = 0.5 * (
                (2.0 * p1)
                + (-p0 + p2) * t
                + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
            )
            dense.append(q)
    arr = np.asarray(dense, dtype=np.float64)
    # Uniform arc-length resample
    seg = np.linalg.norm(np.diff(arr, axis=0), axis=1)
    total = float(seg.sum())
    if total < 1e-6:
        return arr[:2]
    n_out = max(4, int(math.ceil(total / step_m)))
    s_new = np.linspace(0.0, total, n_out + 1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    out = np.empty((len(s_new), 2), dtype=np.float64)
    out[:, 0] = np.interp(s_new, cum, arr[:, 0])
    out[:, 1] = np.interp(s_new, cum, arr[:, 1])
    return out


def trim_polyline_ends(pts: np.ndarray, trim_start: float, trim_end: float) -> np.ndarray:
    """Trim arc length off both ends of a 2D polyline (for junction mouths)."""
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    s0 = min(trim_start, total * 0.35)
    s1 = max(s0 + 2.0, total - min(trim_end, total * 0.35))
    n = max(3, int(math.ceil((s1 - s0) / 1.5)))
    s_new = np.linspace(s0, s1, n + 1)
    out = np.empty((len(s_new), 2), dtype=np.float64)
    out[:, 0] = np.interp(s_new, cum, pts[:, 0])
    out[:, 1] = np.interp(s_new, cum, pts[:, 1])
    return out


def drape_and_smooth_z(pts_2d: np.ndarray, topo: TopographyField, z_start: float, z_end: float,
                       max_grade: float = 0.085, flat_end_m: float = 4.0) -> np.ndarray:
    """Drape a 2D polyline onto TopographyField with smooth vertical curves & grade limits."""
    seg = np.linalg.norm(np.diff(pts_2d, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    z = topo.eval(pts_2d[:, 0], pts_2d[:, 1]).astype(np.float64)
    # Blend smoothly into pinned junction elevations over end aprons
    w_s = np.clip(cum / max(flat_end_m * 2.5, 1.0), 0.0, 1.0)
    w_e = np.clip((total - cum) / max(flat_end_m * 2.5, 1.0), 0.0, 1.0)
    w_s = w_s * w_s * (3.0 - 2.0 * w_s)
    w_e = w_e * w_e * (3.0 - 2.0 * w_e)
    z_lin = z_start + (z_end - z_start) * (cum / max(total, 1e-6))
    blend = w_s * w_e
    z = z_lin * (1.0 - blend) + z * blend
    z[0], z[-1] = z_start, z_end
    # Iterative Laplacian smoothing + grade clamping with pinned endpoints (C1 smooth vertical profile)
    for _ in range(40):
        z_new = z.copy()
        z_new[1:-1] = 0.25 * z[:-2] + 0.5 * z[1:-1] + 0.25 * z[2:]
        # Keep short flat apron right at junction mouths so turns meet horizontally cleanly
        for i in range(1, len(z) - 1):
            if cum[i] < flat_end_m * 0.5:
                z_new[i] = z_start
            elif total - cum[i] < flat_end_m * 0.5:
                z_new[i] = z_end
        # Forward/backward grade clamp
        for i in range(1, len(z) - 1):
            lim = max_grade * max(seg[i - 1], 1e-6)
            z_new[i] = float(np.clip(z_new[i], z_new[i - 1] - lim, z_new[i - 1] + lim))
        for i in range(len(z) - 2, 0, -1):
            lim = max_grade * max(seg[i], 1e-6)
            z_new[i] = float(np.clip(z_new[i], z_new[i + 1] - lim, z_new[i + 1] + lim))
        z_new[0], z_new[-1] = z_start, z_end
        z = z_new
    return z


def _frame_and_curvature(pts_2d: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return (arc_s, tangent_2d, left_normal_2d, signed_curvature) along a 2D polyline."""
    seg = np.linalg.norm(np.diff(pts_2d, axis=0), axis=1)
    arc = np.concatenate([[0.0], np.cumsum(seg)])
    order = 2 if len(pts_2d) >= 3 else 1
    d1 = np.gradient(pts_2d, axis=0, edge_order=order)
    d1_len = np.maximum(np.linalg.norm(d1, axis=1, keepdims=True), 1e-9)
    tan = d1 / d1_len
    nor = np.column_stack([-tan[:, 1], tan[:, 0]])  # left normal (+90 deg)
    dtan = np.gradient(tan, axis=0, edge_order=order)
    ds = np.maximum(np.gradient(arc, edge_order=order), 1e-6)
    kappa = (tan[:, 0] * dtan[:, 1] - tan[:, 1] * dtan[:, 0]) / ds
    return arc, tan, nor, kappa


def eval_width_profile(arc: np.ndarray, base_lane_width: float,
                       pinch_mods: list[PinchModifier]) -> np.ndarray:
    """Evaluate smooth per-station lane width w(s) with optional pinch/widening zones."""
    total = float(arc[-1]) if len(arc) else 1.0
    w = np.full(len(arc), float(base_lane_width), dtype=np.float64)
    for pm in pinch_mods:
        sc = pm.s_frac * total
        half = max(pm.length_m * 0.5, 2.0)
        u = np.clip((arc - sc) / half, -1.0, 1.0)
        bump = 0.5 * (1.0 + np.cos(math.pi * u))
        w += pm.delta_lane_width_m * bump
    return np.clip(w, 2.15, 6.0)


def _micro_relief_dz(s_val: float, d_val: float, total: float,
                     mods: list[SurfaceModifier]) -> float:
    """Evaluate smooth 3D micro-relief delta-Z (humps, bowl potholes, washboard) at (s, d)."""
    dz = 0.0
    for m in mods:
        sc = m.s_frac * total
        half = max(m.length_m * 0.5, 0.25)
        ds = s_val - sc
        if abs(ds) >= half:
            continue
        u_s = 0.5 * (1.0 + math.cos(math.pi * ds / half))
        if m.kind == "speed_hump":
            dz += m.amplitude_m * u_s
        elif m.kind == "pothole":
            dd = d_val - m.lat_offset_m
            r_lat = max(m.lat_radius_m, 0.2)
            if abs(dd) < r_lat:
                u_d = 0.5 * (1.0 + math.cos(math.pi * dd / r_lat))
                dz += m.amplitude_m * u_s * u_d
        elif m.kind == "washboard":
            dz += m.amplitude_m * u_s * math.sin(2.0 * math.pi * ds / 1.4)
    return dz


def sweep_road_ribbon(pts_3d: np.ndarray, lane_widths: np.ndarray,
                      max_banking_deg: float = 3.5,
                      surface_mods: list[SurfaceModifier] | None = None,
                      slab_thickness: float = 0.12) -> tuple[np.ndarray, np.ndarray, list[tuple[float, float]], list[dict]]:
    """Sweep a continuous 3D road asphalt ribbon (top + closed side skirts) from a 3D spline.

    Returns (verts [V,3], faces [F,3], footprint_2d_polygon, hazard_anchors).
    """
    mods = surface_mods or []
    arc, tan, nor, kappa = _frame_and_curvature(pts_3d[:, :2])
    total = float(arc[-1])
    # Smooth superelevation banking proportional to curvature, tapering to 0 at junction ends.
    end_taper = np.minimum(np.clip(arc / 6.0, 0.0, 1.0), np.clip((total - arc) / 6.0, 0.0, 1.0))
    bank_rad = np.clip(kappa * 18.0, -1.0, 1.0) * math.radians(max_banking_deg) * end_taper

    # 9 lateral columns across full road width [-w, +w] so potholes/crown/banking resolve smoothly.
    lat_fracs = np.array([-1.0, -0.78, -0.52, -0.26, 0.0, 0.26, 0.52, 0.78, 1.0], dtype=np.float64)
    n_s, n_c = len(pts_3d), len(lat_fracs)
    top_grid = np.empty((n_s, n_c, 3), dtype=np.float64)
    for i in range(n_s):
        hw = float(lane_widths[i])  # 1 lane each direction -> full road half-width == lane_width
        cx, cy, cz = pts_3d[i]
        nx, ny = nor[i]
        tb = math.tan(float(bank_rad[i]))
        for j, lf in enumerate(lat_fracs):
            d = lf * hw
            # Subtle 1.5% drainage crown + curvature banking + micro-relief
            crown = -0.015 * (abs(d) / max(hw, 1.0)) * hw * 0.25
            bank_z = -d * tb  # outside of left turn (+kappa) rises
            micro = _micro_relief_dz(float(arc[i]), d, total, mods)
            top_grid[i, j, 0] = cx + nx * d
            top_grid[i, j, 1] = cy + ny * d
            top_grid[i, j, 2] = cz + crown + bank_z + micro

    # Build top surface + bottom edge skirt (so road slab has solid thickness for LiDAR/DART)
    top_verts = top_grid.reshape(-1, 3)
    left_bot = top_grid[:, 0, :].copy(); left_bot[:, 2] -= slab_thickness
    right_bot = top_grid[:, -1, :].copy(); right_bot[:, 2] -= slab_thickness
    verts = np.vstack([top_verts, left_bot, right_bot])
    faces = []
    # Top surface: normal +Z (CCW when viewed from +Z: i increases forward, j increases left (+nor))
    for i in range(n_s - 1):
        for j in range(n_c - 1):
            a = i * n_c + j
            b = (i + 1) * n_c + j
            c = (i + 1) * n_c + (j + 1)
            d_i = i * n_c + (j + 1)
            faces.append((a, b, c))
            faces.append((a, c, d_i))
    # Side skirts (left edge j=0, right edge j=n_c-1)
    lb0 = n_s * n_c
    rb0 = lb0 + n_s
    for i in range(n_s - 1):
        # Right edge skirt (j=0 is -nor = right side)
        a, b = i * n_c, (i + 1) * n_c
        al, bl = lb0 + i, lb0 + i + 1
        faces.append((a, al, bl))
        faces.append((a, bl, b))
        # Left edge skirt (j=n_c-1 is +nor = left side)
        a2, b2 = i * n_c + (n_c - 1), (i + 1) * n_c + (n_c - 1)
        ar, br = rb0 + i, rb0 + i + 1
        faces.append((a2, b2, br))
        faces.append((a2, br, ar))

    # 2D footprint polygon (right edge forward, left edge backward)
    fp_pts = [(float(p[0]), float(p[1])) for p in top_grid[:, 0, :]] + \
             [(float(p[0]), float(p[1])) for p in top_grid[::-1, -1, :]]

    hazards = []
    for m in mods:
        s_t = m.s_frac * total
        idx = int(np.clip(np.searchsorted(arc, s_t), 0, n_s - 1))
        cx, cy, cz = pts_3d[idx]
        nx, ny = nor[idx]
        hazards.append({
            "kind": "speed_bump" if m.kind == "speed_hump" else m.kind,
            "t_enu": [float(cx + nx * m.lat_offset_m), float(cy + ny * m.lat_offset_m), float(cz + m.amplitude_m)],
            "amplitude_m": float(m.amplitude_m),
            "length_m": float(m.length_m),
        })
    return verts, np.asarray(faces, dtype=np.int32), fp_pts, hazards


def sweep_flank_strip(pts_3d: np.ndarray, inner_off: np.ndarray, outer_off: np.ndarray,
                      side: int, height_m: float, skirt_m: float = 0.25) -> tuple[np.ndarray, np.ndarray, list[tuple[float, float]]]:
    """Sweep a 3D curb or sidewalk strip along one side (+1=left, -1=right) of a 3D road spline."""
    _, _, nor, _ = _frame_and_curvature(pts_3d[:, :2])
    n_s = len(pts_3d)
    inner_top = np.empty((n_s, 3), dtype=np.float64)
    outer_top = np.empty((n_s, 3), dtype=np.float64)
    for i in range(n_s):
        cx, cy, cz = pts_3d[i]
        nx, ny = nor[i] * side
        d0, d1 = float(inner_off[i]), float(outer_off[i])
        inner_top[i] = (cx + nx * d0, cy + ny * d0, cz + height_m)
        outer_top[i] = (cx + nx * d1, cy + ny * d1, cz + height_m)
    inner_bot = inner_top.copy(); inner_bot[:, 2] -= (height_m + skirt_m)
    outer_bot = outer_top.copy(); outer_bot[:, 2] -= (height_m + skirt_m)
    verts = np.vstack([inner_top, outer_top, inner_bot, outer_bot])
    faces = []
    for i in range(n_s - 1):
        it0, it1 = i, i + 1
        ot0, ot1 = n_s + i, n_s + i + 1
        ib0, ib1 = 2 * n_s + i, 2 * n_s + i + 1
        ob0, ob1 = 3 * n_s + i, 3 * n_s + i + 1
        if side > 0:
            # inner -> outer goes +left, so (it0, it1, ot1) has +Z normal
            faces += [(it0, it1, ot1), (it0, ot1, ot0)]
            faces += [(it0, ib0, ib1), (it0, ib1, it1)]
            faces += [(ot0, ot1, ob1), (ot0, ob1, ob0)]
        else:
            faces += [(it0, ot1, it1), (it0, ot0, ot1)]
            faces += [(it0, it1, ib1), (it0, ib1, ib0)]
            faces += [(ot0, ob0, ob1), (ot0, ob1, ot1)]
    fp = [(float(p[0]), float(p[1])) for p in inner_top] + [(float(p[0]), float(p[1])) for p in outer_top[::-1]]
    return verts, np.asarray(faces, dtype=np.int32), fp


def build_flat_polygon_mesh(poly_2d: list[tuple[float, float]], z_top: float,
                            thickness: float = 0.14) -> tuple[np.ndarray, np.ndarray]:
    """Triangulate a 2D polygon into a solid 3D slab mesh (for junction aprons / roundabout rings)."""
    from shapely.ops import triangulate
    poly = Polygon(poly_2d)
    if not poly.is_valid:
        poly = poly.buffer(0)
    tris = [t for t in triangulate(poly) if t.area > 1e-6 and poly.covers(t.representative_point())]
    verts, faces = [], []
    for tri in tris:
        coords = list(tri.exterior.coords)[:3]
        # Ensure CCW for +Z normal
        x0, y0 = coords[0]; x1, y1 = coords[1]; x2, y2 = coords[2]
        if (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0) < 0:
            coords = [coords[0], coords[2], coords[1]]
        b = len(verts)
        for x, y in coords:
            verts.append((float(x), float(y), float(z_top)))
        faces.append((b, b + 1, b + 2))
    # Add perimeter skirt
    ext = list(poly.exterior.coords)[:-1]
    area2 = sum(ext[i][0] * ext[(i + 1) % len(ext)][1] - ext[(i + 1) % len(ext)][0] * ext[i][1]
                for i in range(len(ext)))
    if area2 < 0:
        ext = list(reversed(ext))
    m = len(ext)
    for i in range(m):
        x0, y0 = ext[i]; x1, y1 = ext[(i + 1) % m]
        b = len(verts)
        verts.extend([
            (x0, y0, z_top), (x1, y1, z_top),
            (x1, y1, z_top - thickness), (x0, y0, z_top - thickness),
        ])
        faces.extend([(b, b + 3, b + 2), (b, b + 2, b + 1)])
    return np.asarray(verts, dtype=np.float64), np.asarray(faces, dtype=np.int32)


def apply_cut_and_fill_dtm(h_base: np.ndarray, xmin: float, ymin: float, dx: float, dy: float,
                           paved_meshes: list[tuple[np.ndarray, np.ndarray]],
                           shoulder_m: float = 6.0, carve_m: float = 0.08) -> np.ndarray:
    """Blend macro terrain smoothly into 3D paved roads/sidewalks (cut-and-fill) and enforce Gate-1 carve."""
    from ..ir.geometry import rasterize_mesh_top_z
    rows, cols = h_base.shape
    xs = xmin + np.arange(cols) * dx
    ys = ymin + np.arange(rows) * dy

    # 1. Rasterize combined top-Z surface of all paved meshes onto the heightfield grid.
    z_paved = np.full((rows, cols), np.nan, dtype=np.float32)
    for verts, faces in paved_meshes:
        zt = rasterize_mesh_top_z(verts, faces, xs, ys)
        hit = np.isfinite(zt)
        # Keep minimum paved Z where overlapping (so pothole pits & lower aprons stay carved!)
        upd = hit & (np.isnan(z_paved) | (zt < z_paved))
        z_paved[upd] = zt[upd]

    paved_mask = np.isfinite(z_paved)
    if not paved_mask.any():
        return h_base.astype(np.float32)

    # 2. Pure-NumPy iterative distance-transform + nearest paved elevation diffusion over shoulder_m
    #    (avoids scipy dependency while producing smooth embankment & cut slopes!).
    h_out = h_base.astype(np.float64).copy()
    step_px = max(1, int(math.ceil(shoulder_m / min(dx, dy))))
    near_z = z_paved.astype(np.float64).copy()
    dist_px = np.where(paved_mask, 0.0, float(step_px + 2))
    cell_m = 0.5 * (dx + dy)
    for _ in range(step_px):
        # 4-neighbor + diagonal propagation
        for dr, dc, cost in ((-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
                             (-1, -1, 1.414), (-1, 1, 1.414), (1, -1, 1.414), (1, 1, 1.414)):
            r0s, r1s = max(0, -dr), rows - max(0, dr)
            c0s, c1s = max(0, -dc), cols - max(0, dc)
            r0d, r1d = max(0, dr), rows - max(0, -dr)
            c0d, c1d = max(0, dc), cols - max(0, -dc)
            cand_d = dist_px[r0s:r1s, c0s:c1s] + cost
            better = cand_d < dist_px[r0d:r1d, c0d:c1d]
            if better.any():
                dist_px[r0d:r1d, c0d:c1d][better] = cand_d[better]
                near_z[r0d:r1d, c0d:c1d][better] = near_z[r0s:r1s, c0s:c1s][better]

    dist_m = dist_px * cell_m
    guard_px = 1.5
    guard = (~paved_mask) & (dist_px <= guard_px) & np.isfinite(near_z)
    shoulder = (~paved_mask) & (~guard) & (dist_m <= shoulder_m) & np.isfinite(near_z)

    # 3. Set continuous subgrade under paved surface + 1-cell guard (both cut AND fill so no
    #    vertical embankment cliff forms at the road edge), then blend smoothly across shoulder_m.
    h_out[paved_mask] = z_paved[paved_mask] - carve_m
    h_out[guard] = near_z[guard] - carve_m

    guard_m = guard_px * cell_m
    span_m = max(shoulder_m - guard_m, cell_m)
    u = np.clip((dist_m[shoulder] - guard_m) / span_m, 0.0, 1.0)
    # Smoothstep: 0 at guard edge -> 1 at outer shoulder edge
    w = u * u * (3.0 - 2.0 * u)
    h_out[shoulder] = (near_z[shoulder] - carve_m) * (1.0 - w) + h_out[shoulder] * w

    # 4. Gentle Laplacian relaxation on free terrain outside the protected subgrade so Voronoi
    #    creases between nearby roads at different elevations stay naturally graded (< 100% slope).
    free = (~paved_mask) & (~guard)
    for _ in range(4):
        nbr = 0.25 * (
            np.roll(h_out, 1, axis=0) + np.roll(h_out, -1, axis=0) +
            np.roll(h_out, 1, axis=1) + np.roll(h_out, -1, axis=1)
        )
        nbr[0, :] = h_out[0, :]; nbr[-1, :] = h_out[-1, :]
        nbr[:, 0] = h_out[:, 0]; nbr[:, -1] = h_out[:, -1]
        h_out[free] = 0.55 * h_out[free] + 0.45 * nbr[free]

    # 5. Final hard Gate-1 guarantee: paved subgrade never rises above z_paved - carve_m.
    h_out[paved_mask] = np.minimum(h_out[paved_mask], z_paved[paved_mask] - carve_m)
    return h_out.astype(np.float32)
