"""Independent image and camera measurements against trusted FlowEpisode controls."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter

from ..datasets.controls import geometric_edges
from ..utils import quat_to_matrix


def common_edges(depth, instance):
    """Use only depth and ID discontinuities for cross-generation comparisons."""
    # Zero normals disable the angle test for *both* M11 and M12-A.
    return geometric_edges(depth, np.zeros((*depth.shape, 3), np.float32), instance)


def _check_rgb(rgb, shape):
    if rgb.shape != (*shape, 3) or rgb.dtype != np.uint8:
        raise ValueError("expected aligned HxWx3 uint8 RGB")


def _rgb_edges(rgb):
    """Fixed-contrast edge detector, with one-pixel non-maximum suppression."""
    # A fixed threshold preserves evidence of lost contrast under blur. Max
    # channel contrast also picks up transitions of similar luminance.
    blurred = Image.fromarray(rgb).filter(ImageFilter.GaussianBlur(.85))
    a = np.asarray(blurred, dtype=np.int16)
    gx = np.abs(a[1:-1, 2:] - a[1:-1, :-2]).max(axis=2)
    gy = np.abs(a[2:, 1:-1] - a[:-2, 1:-1]).max(axis=2)
    strength = np.pad(np.maximum(gx, gy), 1)
    m = strength[1:-1, 1:-1]
    horizontal = (m > strength[1:-1, :-2]) & (m >= strength[1:-1, 2:])
    vertical = (m > strength[:-2, 1:-1]) & (m >= strength[2:, 1:-1])
    return np.pad((m >= 16) & np.where(gx >= gy, horizontal, vertical), 1)


def _band(edges):
    """Euclidean radius 2. No diagonal square corners or wrap at the border."""
    h, w = edges.shape
    a = np.pad(edges, 2)
    band = edges.copy()
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            if 0 < dy*dy + dx*dx <= 4:
                band |= a[2+dy:2+dy+h, 2+dx:2+dx+w]
    return band


def edge_metrics(rgb, edge, *, mask=None, diagnostics=None):
    """Measure recall and precision symmetrically within two pixels.

    A mask selects pixels to score after extraction. Cropping or replacing
    pixels outside the mask would create an artificial edge at its boundary.
    High frequency is the mean absolute four-neighbour luminance residual
    in 8-bit levels. All diagnostic arrays stay at the input resolution.
    """
    if edge.ndim != 2 or min(edge.shape) < 3:
        raise ValueError("expected a two-dimensional edge map of at least 3x3")
    _check_rgb(rgb, edge.shape)
    truth, detected = edge != 0, _rgb_edges(rgb)
    missed, extra = truth & ~_band(detected), detected & ~_band(truth)
    y = np.asarray(Image.fromarray(rgb).convert("L"), np.float32)
    detail = np.pad(np.abs(y[1:-1, 1:-1] - .25 * (
        y[1:-1, :-2] + y[1:-1, 2:] + y[:-2, 1:-1] + y[2:, 1:-1])), 1)
    if mask is not None:
        if mask.shape != edge.shape or not mask.any():
            raise ValueError("expected a nonempty aligned region")
        mask = mask.astype(bool, copy=False)
        for image in (truth, detected, missed, extra):
            image &= mask
    n, m = int(truth.sum()), int(detected.sum())
    recall = 1. - int(missed.sum()) / n if n else 1.
    precision = 1. - int(extra.sum()) / m if m else float(n == 0)
    if diagnostics is not None:
        diagnostics.update(rgb_edges=detected, missed_edges=missed,
                           false_edges=extra, detail=detail)
    return dict(edge_pixels=n, rgb_edge_pixels=m, edge_recall=recall, edge_precision=precision,
                boundary_f1=2*recall*precision/(recall+precision) if recall+precision else 0.,
                high_frequency=float((detail if mask is None else detail[mask]).mean()))


def local_edge_recall(rgb, edge, mask):
    """Measure edge survival in one trusted vehicle or object footprint."""
    result = edge_metrics(rgb, edge, mask=mask)
    if not result["edge_pixels"]:
        raise ValueError("no reference edges in region")
    return result["edge_recall"]


def _sum_tiles(values, size):
    h, w = values.shape
    rows = np.add.reduceat(values, np.arange(0, h, size), axis=0, dtype=np.float64)
    return np.add.reduceat(rows, np.arange(0, w, size), axis=1)


def _ssim(a, b, valid):
    """Mean local luminance SSIM on 8x8 tiles weighted by visible support."""
    n = _sum_tiles(valid, 8)
    count = np.maximum(n, 1.)
    # Keep the second moments in double precision, including flat patches.
    a, b = a.astype(np.float64) * valid, b.astype(np.float64) * valid
    x, y = _sum_tiles(a, 8) / count, _sum_tiles(b, 8) / count
    vx = np.maximum(_sum_tiles(a*a, 8) / count - x*x, 0.)
    vy = np.maximum(_sum_tiles(b*b, 8) / count - y*y, 0.)
    cov = _sum_tiles(a*b, 8) / count - x*y
    c1, c2 = (.01*255)**2, (.03*255)**2
    score = (2*x*y+c1)*(2*cov+c2) / ((x*x+y*y+c1)*(vx+vy+c2))
    return float(np.average(np.clip(score, -1., 1.), weights=n))


def _reproject(rgb1, depth0, depth1, pose0, pose1, intrinsics):
    """Project source pixel centres to the next frame, sampling visible RGB."""
    h, w = depth0.shape
    fx, fy, cx, cy = (float(intrinsics[k]) for k in ("fx", "fy", "cx", "cy"))
    if (intrinsics.get("model", "pinhole") != "pinhole" or
            (intrinsics.get("height", h), intrinsics.get("width", w)) != (h, w) or
            min(fx, fy) <= 0 or not np.isfinite([fx, fy, cx, cy]).all()):
        raise ValueError("invalid pinhole calibration")
    # IR axes in the camera frame: +X forward, +Y left, +Z up. EXR
    # records forward depth in metres, not Euclidean range along a ray.
    r1 = quat_to_matrix(pose1["r_quat"])
    rot = r1.T @ quat_to_matrix(pose0["r_quat"])
    offset = r1.T @ np.subtract(pose0["t"], pose1["t"])
    if offset.shape != (3,) or not np.isfinite(rot).all() or not np.isfinite(offset).all():
        raise ValueError("invalid camera pose")
    left = (cx - .5 - np.arange(w)) / fx
    up = ((cy - .5 - np.arange(h)) / fy)[:, None]
    valid = np.isfinite(depth0) & (depth0 > 0)
    warped = np.zeros(rgb1.shape, np.float32)
    # Work in strips to bound the memory used by four-tap interpolation.
    for y in range(0, h, 96):
        rows = slice(y, y+96)
        keep = valid[rows]
        z = np.where(keep, depth0[rows], 0.)

        def coord(k):
            return offset[k] + z * (rot[k, 0] + rot[k, 1]*left + rot[k, 2]*up[rows])

        forward = coord(0)
        keep &= forward > 0
        denom = np.where(keep, forward, 1.)
        u = cx - .5 - fx*coord(1)/denom
        v = cy - .5 - fy*coord(2)/denom
        keep &= (u >= -1e-7) & (v >= -1e-7) & (u <= w-1+1e-7) & (v <= h-1+1e-7)
        u, v = np.clip(u, 0, w-1), np.clip(v, 0, h-1)
        i, j = u.astype(np.int32), v.astype(np.int32)
        du, dv = u-i, v-j
        # Reject occlusions and mixed foreground/background footprints.
        # Never let a sky or nearer occluder contribute to the comparison.
        tolerance = np.maximum(.08, .02*forward)
        for yy, wy in ((j, 1-dv), (np.minimum(j+1, h-1), dv)):
            for xx, wx in ((i, 1-du), (np.minimum(i+1, w-1), du)):
                weight = (wx*wy).astype(np.float32)
                target = depth1[yy, xx]
                keep &= (weight < 1e-7) | ((target > 0) & (np.abs(target-forward) <= tolerance))
                warped[rows] += rgb1[yy, xx] * weight[..., None]
    return warped, valid


def warp_metrics(rgb0, rgb1, depth0, depth1, pose0, pose1, intrinsics, *, diagnostics=None):
    """Measure adjacent-frame RGB L1 in [0,1] and masked local SSIM in [-1,1]."""
    if depth0.ndim != 2 or depth1.shape != depth0.shape:
        raise ValueError("expected aligned 2D depth rasters")
    for rgb in (rgb0, rgb1):
        _check_rgb(rgb, depth0.shape)
    warped, valid = _reproject(rgb1, depth0, depth1, pose0, pose1, intrinsics)
    pixels = int(valid.sum())
    if not pixels:
        raise ValueError("no visible correspondence between frames")
    err = np.abs(warped-rgb0).mean(axis=2)/255.
    err[~valid] = 0.
    if diagnostics is not None:
        diagnostics.update(warp_valid=valid, warp_error=err)
    weights = np.array([.299, .587, .114], np.float32)
    ssim = _ssim(rgb0 @ weights, warped @ weights, valid)
    l1 = float(err.sum(dtype=np.float64) / pixels)
    # Also expose local flicker diluted by a large stable background.
    count = _sum_tiles(valid, 32)
    supported = count >= 256
    local = _sum_tiles(err, 32)[supported] / count[supported]
    return dict(warp_l1=l1, warp_ssim=ssim, valid_ratio=pixels / valid.size,
                valid_pixels=pixels, warp_worst_tile_l1=float(local.max(initial=l1)))
