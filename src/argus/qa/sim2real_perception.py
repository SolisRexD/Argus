"""Offline perception metrics on the trusted FlowEpisode pixel grid.

The segmenter supplies Cityscapes *train IDs*. The depth model supplies relative
inverse depth (larger means closer). Neither judge supplies the evaluation mask.
"""

from __future__ import annotations

import numpy as np

# In the outdoor UE captures the sky has no stencil and is exported as 0.
# Include painted pavement and manholes in road, and facade details in
# building. All other GT labels are outside the common taxonomy.
ARGUS_IDS = {
    "road": (2, 12, 24, 25),
    "sidewalk": (3, 4),
    "building": (5, 37, 38, 39),
    "vehicle": (6,),
    "vegetation": (15, 16, 17, 18, 19),
    "sky": (0, 7),
}
CITY_IDS = {
    "road": (0,),
    "sidewalk": (1,),
    "building": (2,),
    "vehicle": (13, 14, 15, 16, 17, 18),
    "vegetation": (8, 9),
    "sky": (10,),
}
CLASSES = tuple(ARGUS_IDS)
IGNORE = len(CLASSES)
VEHICLE_CONFIDENCE = 0.8
RESIDUAL_THRESHOLD = 0.30
EXCESS_THRESHOLD = 0.10


def _lookup(mapping: dict, size: int) -> np.ndarray:
    table = np.full(size, IGNORE, dtype=np.uint8)
    for i, name in enumerate(CLASSES):
        table[list(mapping[name])] = i
    return table


_ARGUS = _lookup(ARGUS_IDS, 256)
_CITY = _lookup(CITY_IDS, 19)


def pooled_semantics(confusion) -> dict:
    """Compute IoUs from summed pixel counts, excluding only empty unions."""
    counts = np.asarray(confusion, dtype=np.int64)
    if counts.shape != (IGNORE, IGNORE + 1) or np.any(counts < 0):
        raise ValueError("Expected a non-negative 6 x 7 confusion matrix")
    tp = np.diag(counts)
    union = counts.sum(axis=1) + counts[:, :IGNORE].sum(axis=0) - tp
    iou = {name: float(t / n) if n else None for name, t, n in zip(CLASSES, tp, union)}
    present = [value for value in iou.values() if value is not None]
    return {"per_class_iou": iou, "miou": sum(present) / len(present) if present else None}


def semantic_metrics(semantic, city_ids, confidence, *, maps: dict | None = None) -> dict:
    """Rows correspond to Argus GT. Unmapped predictions count as misses."""
    semantic, city_ids, confidence = map(np.asarray, (semantic, city_ids, confidence))
    if semantic.ndim != 2 or not semantic.size or semantic.shape != city_ids.shape or (
        confidence.shape != semantic.shape
    ):
        raise ValueError("Expected matching nonempty H x W label and confidence maps")
    for ids, table in ((semantic, _ARGUS), (city_ids, _CITY)):
        if ids.dtype.kind not in "iu" or ids.min() < 0 or ids.max() >= len(table):
            raise ValueError("Invalid Argus or Cityscapes train IDs")
    if not np.isfinite(confidence).all() or confidence.min() < 0 or confidence.max() > 1:
        raise ValueError("Expected finite probabilities in [0, 1]")
    gt, pred = _ARGUS[semantic], _CITY[city_ids]
    side = IGNORE + 1
    counts = np.bincount((gt * side + pred).ravel(), minlength=side * side)
    confusion = counts.reshape(side, side)[:IGNORE]
    road = gt == CLASSES.index("road")
    fp = road & (pred == CLASSES.index("vehicle")) & (confidence >= VEHICLE_CONFIDENCE)
    n_road, n_fp = int(road.sum()), int(fp.sum())
    if maps is not None:
        maps.update(gt_coarse=gt, pred_coarse=pred, vehicle_fp=fp)
    return {
        **pooled_semantics(confusion),
        "confusion": confusion.tolist(),
        "road_pixels": n_road,
        "road_vehicle_fp_pixels": n_fp,
        "road_vehicle_fp_rate": n_fp / n_road if n_road else 0.0,
    }


def _ranks(x: np.ndarray) -> np.ndarray:
    """Average equal ranks. Ranking is over all valid pixels, without binning."""
    order = x.argsort()
    ordered = x[order]
    starts = np.r_[0, np.flatnonzero(ordered[1:] != ordered[:-1]) + 1, x.size]
    ranks = np.empty(x.size, dtype=np.float64)
    # Mid-ranks centered about their common mean for the Pearson product.
    ranks[order] = np.repeat(0.5 * (starts[:-1] + starts[1:] - x.size), np.diff(starts))
    return ranks


def _spearman(target: np.ndarray, prediction: np.ndarray) -> float:
    a, b = _ranks(target), _ranks(prediction)
    norm = np.sqrt((a * a).sum() * (b * b).sum())
    # A constant response supplies no evidence of preserved depth order.
    return float(np.clip((a * b).sum() / norm, -1, 1)) if norm else 0.0


def _residual(target: np.ndarray, prediction: np.ndarray) -> np.ndarray:
    """Robust positive affine alignment in inverse metres, then relative error.

    Estimate two global parameters using Huber reweighting. A local foreground
    insertion should not change the fit everywhere else. Sample only the fit,
    never the pixelwise error map or the rank statistic.
    """
    step = max(1, (target.size + 65535) // 65536)
    x, y = prediction[::step], target[::step]
    xm, ym = np.median(x), np.median(y)
    dx = np.ptp(np.quantile(x, [0.1, 0.9]))
    dy = np.ptp(np.quantile(y, [0.1, 0.9]))
    # A flat plane still supports relative deviations from its median.
    scale = dy / dx if dx > 0 and dy > 0 else ym / max(abs(xm), 1e-12)
    shift = ym - scale * xm
    if dx > 0 and dy > 0:
        for _ in range(5):
            error = np.abs(scale * x + shift - y)
            cutoff = max(2.0 * np.median(error), 1e-6 * ym)
            weights = cutoff / np.maximum(error, cutoff)
            mx, my = np.average(x, weights=weights), np.average(y, weights=weights)
            slope = (weights * (x - mx) * (y - my)).sum() / (weights * (x - mx) ** 2).sum()
            if slope <= 0:
                break
            scale, shift = slope, my - slope * mx
    # Cap sensitivity to tiny inverse depths on the distant horizon.
    return np.abs(scale * prediction + shift - target) / np.maximum(target, 0.1 * ym)


def _largest_component(mask: np.ndarray) -> int:
    """Area of the largest 8-connected component via row runs and union-find."""
    rows, edges = np.nonzero(np.diff(np.pad(mask, ((0, 0), (1, 1))), axis=1))
    left, right = edges[::2], edges[1::2]  # end-exclusive runs
    parent = list(range(len(left)))
    area = (right - left).tolist()

    def root(i: int) -> int:
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    prev = 0
    rows = rows[::2]
    for i, (row, start, end) in enumerate(zip(rows, left, right)):
        while prev < i and (rows[prev] < row - 1 or (rows[prev] == row - 1 and right[prev] < start)):
            prev += 1
        j = prev
        while j < i and rows[j] == row - 1 and left[j] <= end:
            link = root(j)
            if link != i:
                area[i] += area[link]
                parent[link] = i
            j += 1
    return max(area, default=0)


def depth_metrics(depth, inverse, *, baseline_inverse=None, maps: dict | None = None) -> dict:
    """Score a frame against metric depth and optionally against paired CG.

    A paired anomaly must have both large absolute error and a local increase
    over the independently aligned CG response. Report fractions of the
    trusted foreground, never of a model-selected population.
    """
    depth = np.asarray(depth)
    if depth.ndim != 2:
        raise ValueError("Expected H x W metric depth")
    valid = np.isfinite(depth) & (depth > 0)
    n = int(valid.sum())
    if not n:
        raise ValueError("No valid foreground depth")

    def values(image) -> np.ndarray:
        image = np.asarray(image)
        if image.shape != depth.shape or not np.isfinite(image[valid]).all():
            raise ValueError("Expected finite inverse prediction across the foreground grid")
        return image[valid].astype(np.float64)

    target, pred = 1.0 / values(depth), values(inverse)
    residual = _residual(target, pred)
    excess = np.zeros_like(residual)
    if baseline_inverse is not None:
        baseline = values(baseline_inverse)
        if not np.array_equal(baseline, pred):
            excess = np.maximum(residual - _residual(target, baseline), 0.0)

    def grid(x: np.ndarray) -> np.ndarray:
        out = np.zeros(depth.shape, dtype=x.dtype)
        out[valid] = x
        return out

    blob = grid(residual > RESIDUAL_THRESHOLD)
    change = blob & grid(excess > EXCESS_THRESHOLD)
    if maps is not None:
        maps.update(depth_residual=grid(residual), depth_blob=blob,
                    depth_excess=grid(excess), depth_excess_blob=change)
    return {
        "spearman": _spearman(target, pred),
        "foreground_pixels": n,
        "largest_blob_fraction": _largest_component(blob) / n,
        "excess_blob_fraction": _largest_component(change) / n,
    }
