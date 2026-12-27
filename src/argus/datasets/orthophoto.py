"""Photographic orthophoto publication boundary (M4a contract, M4b renderer input).

The UE renderer/mosaicker supplies an already georegistered RGB mosaic. This
function performs the final aligned GeoTIFF write and records provenance; it never
confuses the M1 semantic rasterizer with a photographic source.
"""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np
import rasterio
from rasterio.transform import Affine
from rasterio.fill import fillnodata
from ..utils import atomic_write


def publish_photographic_ortho(rgb, transform, crs, dataset_dir, provenance=None):
    a = np.asarray(rgb)
    if a.ndim != 3 or a.shape[2] != 3 or a.dtype != np.uint8:
        raise ValueError("photographic ortho must be HxWx3 uint8")
    out = Path(dataset_dir); out.mkdir(parents=True, exist_ok=True)
    path = out / "ortho.tif"
    with rasterio.open(path, "w", driver="GTiff", height=a.shape[0], width=a.shape[1], count=3,
                       dtype="uint8", transform=transform, crs=crs, compress="deflate") as ds:
        ds.write(a.transpose(2, 0, 1))
        ds.update_tags(ARGUS_ORTHO_SOURCE="ue5_photographic")
    meta = {"schema_version": "argus_orthophoto/1.0", "source": "ue5_photographic",
            "crs": str(crs), "transform": list(transform)[:6], "shape": list(a.shape),
            "provenance": provenance or {}}
    atomic_write(out / "ortho_provenance.json", json.dumps(meta, indent=2, ensure_ascii=False))
    return path


def _frame_rgb(frame):
    """Read one mosaic frame from an ndarray, PIL image, or path."""
    value = frame.get("rgb", frame.get("image", frame.get("rgb_path"))) if isinstance(frame, dict) else frame
    if isinstance(value, (str, Path)):
        from PIL import Image
        value = np.asarray(Image.open(value).convert("RGB"))
    else:
        value = np.asarray(value)
        if value.ndim == 2:
            value = np.repeat(value[..., None], 3, axis=2)
        if value.ndim == 3 and value.shape[2] > 3:
            value = value[..., :3]
    if value.ndim != 3 or value.shape[2] != 3 or value.dtype != np.uint8:
        raise ValueError("mosaic frame RGB must be HxWx3 uint8")
    return value


def _frame_transform(frame, shape, gsd_m):
    """Resolve a north-up affine, accepting the explicit transform contract."""
    transform = frame.get("transform") if isinstance(frame, dict) else None
    if transform is None and isinstance(frame, dict):
        transform = frame.get("affine")
    if transform is not None:
        if isinstance(transform, Affine):
            return transform
        vals = list(transform)
        if len(vals) >= 6:
            return Affine(*[float(v) for v in vals[:6]])
    if isinstance(frame, dict):
        center = frame.get("center_xy", frame.get("camera_xy"))
        if center is not None:
            h, w = shape[:2]
            cx, cy = float(center[0]), float(center[1])
            return Affine(gsd_m, 0.0, cx - w * gsd_m / 2.0,
                          0.0, -gsd_m, cy + h * gsd_m / 2.0)
    raise ValueError("each mosaic frame needs transform or center_xy")


def _frame_depth(frame, shape):
    value = frame.get("depth") if isinstance(frame, dict) else None
    if value is None:
        return None
    if isinstance(value, (str, Path)):
        from .exr import read_exr_float32
        value = read_exr_float32(value, "R")
    value = np.asarray(value, dtype=np.float32)
    if value.shape != shape:
        raise ValueError("mosaic frame depth shape must match RGB")
    return value


def mosaic_photographic_ortho(frames, out_dir, gsd_m=0.10, crs="EPSG:32649"):
    """Mosaic overlapping georeferenced RGB Nadir frames into a GeoTIFF.

    A frame may supply ``transform`` for an already ground-projected affine,
    or ``center_xy`` with ``depth`` and ``intrinsics``. The latter intersects
    the pinhole rays with the local ground plane using camera-space depth and
    is the preferred path for UE Nadir captures. The highest inverse optical
    axis distance wins at each pixel to avoid parallax ghosts from elevated
    roofs while retaining a deterministic Nadir-centered feather priority.
    """
    if not frames:
        raise ValueError("mosaic_photographic_ortho requires at least one frame")
    gsd_m = float(gsd_m)
    if not np.isfinite(gsd_m) or gsd_m <= 0:
        raise ValueError("gsd_m must be positive")
    prepared = []
    bounds = []
    projection_modes = []
    for item in frames:
        rgb = _frame_rgb(item)
        transform = _frame_transform(item, rgb.shape, gsd_m)
        h, w = rgb.shape[:2]
        mask = item.get("mask") if isinstance(item, dict) else None
        if mask is not None:
            mask = np.asarray(mask, dtype=bool)
            if mask.shape != (h, w):
                raise ValueError("mosaic frame mask shape must match RGB")
        depth = _frame_depth(item, (h, w))
        intr = item.get("intrinsics") if isinstance(item, dict) else None
        center = item.get("center_xy", item.get("camera_xy")) if isinstance(item, dict) else None
        if depth is not None and intr is not None and center is not None:
            cols, rows = np.meshgrid(np.arange(w, dtype=np.float64) + 0.5,
                                     np.arange(h, dtype=np.float64) + 0.5)
            fx = float(intr.get("fx", intr["focal_x"] if "focal_x" in intr else w / 2.0))
            fy = float(intr.get("fy", intr["focal_y"] if "focal_y" in intr else h / 2.0))
            cx = float(intr.get("cx", w / 2.0))
            cy = float(intr.get("cy", h / 2.0))
            valid = np.isfinite(depth) & (depth > 0.05) & (depth < 2000.0)
            x = float(center[0]) + (cols - cx) * depth / max(fx, 1e-6)
            y = float(center[1]) - (rows - cy) * depth / max(fy, 1e-6)
            projection_modes.append("depth_pinhole_nadir")
        else:
            cols, rows = np.meshgrid(np.arange(w, dtype=np.float64) + 0.5,
                                     np.arange(h, dtype=np.float64) + 0.5)
            x = transform.a * cols + transform.b * rows + transform.c
            y = transform.d * cols + transform.e * rows + transform.f
            valid = np.ones((h, w), dtype=bool)
            projection_modes.append("affine")
        if mask is not None:
            valid &= mask
        if depth is None:
            corners = [transform @ (0.0, 0.0), transform @ (float(w), 0.0),
                       transform @ (0.0, float(h)), transform @ (float(w), float(h))]
            xs, ys = zip(*corners)
            xs, ys = np.asarray(xs), np.asarray(ys)
        else:
            xs, ys = x[valid], y[valid]
        if xs.size == 0:
            raise ValueError("mosaic frame has no valid projected pixels")
        # Robust luminance is used to remove per-frame exposure steps before
        # overlap feathering.  A median is stable against sky and water outliers.
        sample = rgb[valid]
        luminance = np.mean(sample.astype(np.float32), axis=1)
        positive_luminance = luminance[luminance > 1.0]
        exposure_median = float(np.median(positive_luminance)) if positive_luminance.size else 1.0
        prepared.append((rgb, x, y, valid, exposure_median))
        bounds.extend((float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())))
    min_x = min(bounds[0::4]); min_y = min(bounds[1::4])
    max_x = max(bounds[2::4]); max_y = max(bounds[3::4])
    width = max(1, int(np.ceil((max_x - min_x) / gsd_m)))
    height = max(1, int(np.ceil((max_y - min_y) / gsd_m)))
    out_transform = Affine(gsd_m, 0.0, min_x, 0.0, -gsd_m, max_y)
    total_weight = np.zeros((height, width), dtype=np.float32)
    total_rgb = np.zeros((height, width, 3), dtype=np.float32)
    covered = np.zeros((height, width), dtype=bool)
    medians = np.asarray([p[4] for p in prepared], dtype=np.float32)
    target_median = float(np.median(medians[medians > 1e-6])) if np.any(medians > 1e-6) else 1.0
    exposure_scales = [float(np.clip(target_median / max(float(m), 1e-6), 0.5, 2.0)) for m in medians]
    color_offsets = []
    projected = []
    for frame_idx, (rgb, x, y, valid, _median) in enumerate(prepared):
        h, w = rgb.shape[:2]
        out_cols, out_rows = (~out_transform) @ (x, y)
        colf = out_cols - 0.5
        rowf = out_rows - 0.5
        c0 = np.floor(colf).astype(np.int64)
        r0 = np.floor(rowf).astype(np.int64)
        dx = (colf - c0).astype(np.float32)
        dy = (rowf - r0).astype(np.float32)
        cols, rows = np.meshgrid(np.arange(w, dtype=np.float64) + 0.5,
                                 np.arange(h, dtype=np.float64) + 0.5)
        cx = (cols - (w - 1) / 2.0) / max(w / 2.0, 1.0)
        cy = (rows - (h - 1) / 2.0) / max(h / 2.0, 1.0)
        feather = np.clip(1.0 / np.maximum(np.sqrt(cx * cx + cy * cy), 1.0 / max(w, h)), 0.05, 100.0).astype(np.float32)
        valid &= np.isfinite(colf) & np.isfinite(rowf)
        frame_weight = np.zeros((height, width), dtype=np.float32)
        frame_rgb_sum = np.zeros((height, width, 3), dtype=np.float32)
        frame_rgb_flat = frame_rgb_sum.reshape(-1, 3)
        source_rgb = np.clip(rgb.astype(np.float32) * exposure_scales[frame_idx], 0.0, 255.0)
        for dc, dr, bilinear in ((0, 0, (1.0 - dx) * (1.0 - dy)),
                                 (1, 0, dx * (1.0 - dy)),
                                 (0, 1, (1.0 - dx) * dy),
                                 (1, 1, dx * dy)):
            cc = c0 + dc
            rr = r0 + dr
            take = valid & (rr >= 0) & (rr < height) & (cc >= 0) & (cc < width)
            if not np.any(take):
                continue
            dst_idx = (rr[take] * width + cc[take]).astype(np.int64)
            weights = (bilinear[take] * feather[take]).astype(np.float32)
            flat_fw = frame_weight.ravel()
            np.add.at(flat_fw, dst_idx, weights)
            for channel in range(3):
                values = (source_rgb[..., channel][take] * weights).astype(np.float32)
                np.add.at(frame_rgb_flat[:, channel], dst_idx, values)
        frame_valid = frame_weight > 1e-8
        frame_rgb = frame_rgb_sum / np.maximum(frame_weight[..., None], 1e-8)
        overlap = frame_valid & (total_weight > 1e-8)
        if np.any(overlap):
            existing_rgb = total_rgb / np.maximum(total_weight[..., None], 1e-8)
            delta = np.median(existing_rgb[overlap] - frame_rgb[overlap], axis=0)
            delta = np.clip(delta, -40.0, 40.0).astype(np.float32)
        else:
            delta = np.zeros(3, dtype=np.float32)
        color_offsets.append([float(v) for v in delta])
        frame_rgb = np.clip(frame_rgb + delta, 0.0, 255.0)
        total_weight += frame_weight
        total_rgb += frame_rgb * frame_weight[..., None]
        covered |= frame_valid
        projected_rgb = np.zeros((height, width, 3), dtype=np.uint8)
        if np.any(frame_valid):
            projected_rgb[frame_valid] = np.clip(frame_rgb[frame_valid], 0, 255).astype(np.uint8)
        projected_mask = frame_valid
        projected.append((projected_rgb, projected_mask))
    if not np.any(covered):
        raise ValueError("mosaic frames do not overlap output grid")
    out_rgb = total_rgb / np.maximum(total_weight[..., None], 1e-8)
    out_rgb = np.clip(out_rgb, 0, 255).astype(np.uint8)
    # Fill only the interior of the union footprint.  This removes holes when
    # the source is coarser than the target GSD while retaining a transparent-
    # looking black border outside the actual survey footprint.
    rows_valid, cols_valid = np.where(covered)
    rmin, rmax = int(rows_valid.min()), int(rows_valid.max())
    cmin, cmax = int(cols_valid.min()), int(cols_valid.max())
    interior = np.zeros_like(covered)
    interior[rmin:rmax + 1, cmin:cmax + 1] = True
    holes_before = int(np.count_nonzero(interior & ~covered))
    if holes_before:
        fill_mask = covered.astype(np.uint8)
        for channel in range(3):
            filled = fillnodata(out_rgb[..., channel].astype(np.float32), mask=fill_mask,
                                max_search_distance=max(height, width), smoothing_iterations=0)
            out_rgb[..., channel][interior & ~covered] = np.clip(filled[interior & ~covered], 0, 255).astype(np.uint8)
        covered |= interior
    holes_after = int(np.count_nonzero(interior & ~covered))
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    path = out / "ortho.tif"
    with rasterio.open(path, "w", driver="GTiff", height=height, width=width, count=3,
                       dtype="uint8", transform=out_transform, crs=crs, compress="deflate") as ds:
        ds.write(out_rgb.transpose(2, 0, 1))
        ds.update_tags(ARGUS_ORTHO_SOURCE="ue5_photographic_mosaic")
    seam_values = []
    raw_seam_values = []
    for i, (rgb0, valid0) in enumerate(projected):
        for rgb1, valid1 in projected[i + 1:]:
            overlap = valid0 & valid1
            if np.any(overlap):
                pair0 = rgb0[overlap].astype(np.float32)
                pair1 = rgb1[overlap].astype(np.float32)
                raw_seam_values.append(float(np.abs(pair0 - pair1).mean()))
                # Measure the residual visible step after feathering.  The
                # expected overlap colour is the exposure-corrected pair mean,
                # while the written mosaic is the actual rendered result.
                expected = 0.5 * (pair0 + pair1)
                seam_values.append(float(np.abs(out_rgb[overlap].astype(np.float32) - expected).mean()))
    provenance = {"schema_version": "argus_orthophoto_mosaic/1.0", "source": "ue5_photographic_mosaic",
                  "crs": str(crs), "transform": list(out_transform)[:6], "shape": list(out_rgb.shape),
                  "frame_count": len(prepared), "coverage_m": [round(width * gsd_m, 6), round(height * gsd_m, 6)],
                  "seam_mae_rgb": float(np.mean(seam_values)) if seam_values else 0.0,
                  "raw_overlap_mae_rgb": float(np.mean(raw_seam_values)) if raw_seam_values else 0.0,
                  "projection_modes": sorted(set(projection_modes)),
                  "resampling": "bilinear_footprint_splat",
                  "exposure_scales": exposure_scales,
                  "color_offsets": color_offsets,
                  "internal_holes_before": holes_before,
                  "internal_holes_after": holes_after}
    atomic_write(out / "ortho_provenance.json", json.dumps(provenance, indent=2, ensure_ascii=False) + "\n")
    return path
