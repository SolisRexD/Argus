"""Deterministic spatial and distribution samplers used by M13 PCG.

The routines in this module deliberately depend on NumPy only.  A caller may
pass a :class:`~argus.pcg.seeds.SeedTree`, a ``SeedStream`` or an integer seed.
Every sampler creates its own generator, so adding a draw to one stream cannot
shift the results of another stream.
"""
from __future__ import annotations

import math
from typing import Callable, Iterable, Sequence

import numpy as np

from .seeds import SeedTree, SeedStream

Array = np.ndarray


def _seed_value(seed) -> int:
    if isinstance(seed, SeedTree):
        return int(seed.stream("randomization").seed)
    if isinstance(seed, SeedStream):
        return int(seed.seed)
    if seed is None:
        return 0
    return int(seed)


def rng(seed=None, *, stream: str | None = None) -> np.random.Generator:
    """Return an independent NumPy generator for a seed or SeedTree stream."""
    if isinstance(seed, SeedTree) and stream is not None:
        return np.random.default_rng(seed.stream(stream).seed)
    return np.random.default_rng(_seed_value(seed))


def _bounds(bounds: Sequence[float]) -> tuple[float, float, float, float]:
    if len(bounds) != 4:
        raise ValueError("bounds must be (xmin, xmax, ymin, ymax)")
    x0, x1, y0, y1 = map(float, bounds)
    if not x1 > x0 or not y1 > y0:
        raise ValueError("bounds must have positive area")
    return x0, x1, y0, y1


def inhomogeneous_poisson(
    intensity: Callable[[float, float], float] | Callable[[Array, Array], Array],
    bounds: Sequence[float],
    seed=None,
    *,
    max_intensity: float | None = None,
    max_rate: float | None = None,
    rng_: np.random.Generator | None = None,
    grid_size: int = 32,
) -> Array:
    """Sample a 2-D inhomogeneous Poisson process by Lewis--Shedler thinning.

    ``intensity`` is evaluated in points per square metre.  The return value
    has shape ``(N, 2)`` and is ordered by the generator's deterministic draw
    order.  ``max_rate`` is accepted as a readable alias for ``max_intensity``.
    """
    x0, x1, y0, y1 = _bounds(bounds)
    upper = max_intensity if max_intensity is not None else max_rate
    if rng_ is None:
        rng_ = rng(seed)

    def evaluate(x, y):
        try:
            out = np.asarray(intensity(x, y), dtype=float)
            if out.shape == ():
                out = np.full(np.asarray(x).shape, float(out))
        except (TypeError, ValueError):
            out = np.asarray([intensity(float(a), float(b)) for a, b in zip(np.ravel(x), np.ravel(y))], dtype=float).reshape(np.shape(x))
        return out

    if upper is None:
        gx = np.linspace(x0, x1, max(4, int(grid_size)))
        gy = np.linspace(y0, y1, max(4, int(grid_size)))
        xx, yy = np.meshgrid(gx, gy, indexing="xy")
        upper = float(np.nanmax(evaluate(xx, yy))) * 1.25
    upper = float(upper)
    if not math.isfinite(upper) or upper < 0:
        raise ValueError("max_intensity must be finite and non-negative")
    area = (x1 - x0) * (y1 - y0)
    n = int(rng_.poisson(upper * area))
    if n == 0 or upper == 0:
        return np.empty((0, 2), dtype=float)
    xs = rng_.uniform(x0, x1, n)
    ys = rng_.uniform(y0, y1, n)
    values = np.clip(evaluate(xs, ys), 0.0, None)
    keep = rng_.random(n) < np.minimum(values / upper, 1.0)
    return np.column_stack((xs[keep], ys[keep])).astype(float, copy=False)


def neyman_scott(
    parent_intensity: float,
    mean_offspring: float,
    cluster_scale: float,
    bounds: Sequence[float],
    seed=None,
    *,
    hard_core: float = 0.0,
    rng_: np.random.Generator | None = None,
) -> Array:
    """Sample a Neyman--Scott (Matérn-style) parent/offspring cluster process."""
    x0, x1, y0, y1 = _bounds(bounds)
    scale = float(cluster_scale)
    if parent_intensity < 0 or mean_offspring < 0 or scale < 0 or hard_core < 0:
        raise ValueError("cluster parameters must be non-negative")
    if rng_ is None:
        rng_ = rng(seed)
    # Pad parent domain so clusters crossing the observation window are kept.
    pad = 4.0 * scale
    parents = inhomogeneous_poisson(lambda x, y: parent_intensity,
                                    (x0 - pad, x1 + pad, y0 - pad, y1 + pad),
                                    rng_=rng_, max_intensity=parent_intensity)
    points: list[tuple[float, float]] = []
    for px, py in parents:
        count = int(rng_.poisson(mean_offspring))
        if count == 0:
            continue
        radius = rng_.rayleigh(scale, count) if scale else np.zeros(count)
        angle = rng_.uniform(0.0, 2.0 * math.pi, count)
        xs = px + radius * np.cos(angle)
        ys = py + radius * np.sin(angle)
        for x, y in zip(xs, ys):
            if x0 <= x <= x1 and y0 <= y <= y1:
                if hard_core and any((x - qx) ** 2 + (y - qy) ** 2 < hard_core ** 2 for qx, qy in points):
                    continue
                points.append((float(x), float(y)))
    return np.asarray(points, dtype=float).reshape((-1, 2))


matern_cluster_process = neyman_scott


def truncated_normal(mean: float, std: float, low: float, high: float, size=None, seed=None, *, rng_: np.random.Generator | None = None) -> Array:
    if std <= 0 or high < low:
        raise ValueError("invalid truncated normal parameters")
    if rng_ is None:
        rng_ = rng(seed)
    shape = () if size is None else tuple(np.atleast_1d(size).tolist()) if isinstance(size, (tuple, list)) else (int(size),)
    total = int(np.prod(shape, dtype=int)) if shape else 1
    values: list[float] = []
    while len(values) < total:
        draw = rng_.normal(mean, std, max(32, (total - len(values)) * 2))
        values.extend(draw[(draw >= low) & (draw <= high)].tolist())
    out = np.asarray(values[:total], dtype=float)
    return out.reshape(shape) if shape else out[0]


def lognormal(mean: float = 0.0, sigma: float = 1.0, size=None, seed=None, *, rng_: np.random.Generator | None = None) -> Array:
    if sigma < 0:
        raise ValueError("sigma must be non-negative")
    return (rng_ or rng(seed)).lognormal(mean, sigma, size)


def beta(alpha: float, beta_: float, size=None, seed=None, *, rng_: np.random.Generator | None = None) -> Array:
    if alpha <= 0 or beta_ <= 0:
        raise ValueError("beta parameters must be positive")
    return (rng_ or rng(seed)).beta(alpha, beta_, size)


def dirichlet_multinomial(alpha: Sequence[float], n: int, size=None, seed=None, *, rng_: np.random.Generator | None = None) -> Array:
    alpha = np.asarray(alpha, dtype=float)
    if alpha.ndim != 1 or alpha.size == 0 or np.any(alpha <= 0) or n < 0:
        raise ValueError("invalid Dirichlet-multinomial parameters")
    gen = rng_ or rng(seed)
    shape = () if size is None else tuple(np.atleast_1d(size).tolist()) if isinstance(size, (tuple, list)) else (int(size),)
    rows = int(np.prod(shape, dtype=int)) if shape else 1
    probs = gen.dirichlet(alpha, rows)
    counts = np.vstack([gen.multinomial(int(n), p) for p in probs])
    return counts[0] if not shape else counts.reshape(shape + (alpha.size,))


def zipf_choice(items: Sequence, exponent: float = 1.2, size=None, seed=None, *, rng_: np.random.Generator | None = None):
    if exponent <= 0 or not items:
        raise ValueError("items and exponent must be valid")
    gen = rng_ or rng(seed)
    weights = 1.0 / np.arange(1, len(items) + 1, dtype=float) ** exponent
    weights /= weights.sum()
    out = gen.choice(np.asarray(items, dtype=object), size=size, p=weights)
    # NumPy returns a Python scalar for object arrays on some versions and a
    # zero-dimensional ndarray on others.  Normalize both without assuming
    # ``item`` exists on the scalar.
    return out.item() if size is None and hasattr(out, "item") else out


__all__ = ["SeedTree", "SeedStream", "rng", "inhomogeneous_poisson", "neyman_scott", "matern_cluster_process", "truncated_normal", "lognormal", "beta", "dirichlet_multinomial", "zipf_choice"]
