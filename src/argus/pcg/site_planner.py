"""Terrain-driven L1 planning. Grid rows run north, columns east, distances in metres."""
from __future__ import annotations

import heapq
import math

import numpy as np
from rasterio.features import shapes
from shapely import contains_xy
from shapely.geometry import Polygon, box, shape
from shapely.geometry.polygon import orient

from .causal_types import SitePlan, SiteProfile, SiteZone, ZoneType
from .spline_road import TopographyField


def _relative(a):
    return (a - a.min()) / max(float(np.ptp(a)), 1e-9)


def _local_mean(a, radius):
    """Box mean via summed areas, to favour broad flats over isolated extrema."""
    size = 2 * radius + 1
    padded = np.pad(a, radius, mode="edge")
    sums = np.pad(padded, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    return (sums[size:, size:] - sums[:-size, size:]
            - sums[size:, :-size] + sums[:-size, :-size]) / size**2


def _catchment(z):
    """D8 upstream cell counts. Strict descent prevents cycles even on a flat shelf."""
    z = np.asarray(z, dtype=float)
    rows, cols = z.shape
    padded = np.pad(z, 1, constant_values=np.inf)
    downstream = np.arange(z.size).reshape(z.shape)
    best = np.zeros_like(z)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                h = padded[1+dr:1+dr+rows, 1+dc:1+dc+cols]
                fall = (z-h) / math.hypot(dr, dc)
                update = fall > best
                downstream[update] = np.flatnonzero(update) + dr*cols + dc
                best[update] = fall[update]
    flow = np.ones(z.size, dtype=np.int64)
    target = downstream.ravel()
    for i in np.argsort(z, axis=None)[::-1]:
        if i != target[i]:
            flow[target[i]] += flow[i]
    return flow.reshape(z.shape)


def _grow(cost, available, count):
    """Four-connected lowest-cost frontier, with deterministic row/column ties."""
    n = len(cost)
    start = np.unravel_index(np.argmin(np.where(available, cost, np.inf)), cost.shape)
    queued = ~available
    result = np.zeros_like(available)
    frontier = [(0., *map(int, start))]
    queued[start] = True
    while count and frontier:
        _, r, c = heapq.heappop(frontier)
        result[r, c] = True
        count -= 1
        for y, x in ((r-1, c), (r+1, c), (r, c-1), (r, c+1)):
            if 0 <= y < n and 0 <= x < n and not queued[y, x]:
                queued[y, x] = True
                heapq.heappush(frontier, (float(cost[y, x]), y, x))
    return result


def _simple_parts(poly):
    """SiteZone stores a single ring. Split holes on integer grid lines."""
    if poly.is_empty or not poly.area:
        return
    if not isinstance(poly, Polygon):
        for part in poly.geoms:
            yield from _simple_parts(part)
    elif poly.interiors:
        x0, y0, x1, y1 = poly.bounds
        cut = poly.interiors[0].bounds[0]
        for left, right in ((x0, cut), (cut, x1)):
            yield from _simple_parts(poly.intersection(box(left, y0, right, y1)))
    else:
        yield orient(poly)


def _zones(labels, z, slope, profile, yaw):
    # Polygonize in integer pixel space so adjoining zones share exact vertices.
    n = len(labels)
    x, y = (np.linspace(c - profile.extent_m/2, c + profile.extent_m/2, n+1)
            for c in profile.center_xy)
    zones = []
    for geometry, value in shapes(labels, connectivity=4):
        kind = list(ZoneType)[int(value)]
        for part in _simple_parts(shape(geometry).buffer(0)):
            a, b, c, d = map(int, part.bounds)
            rows, cols = np.ogrid[b:d, a:c]
            inside = contains_xy(part, cols + .5, rows + .5)
            ring = [(x[int(i)], y[int(j)]) for i, j in list(part.exterior.coords)[:-1]]
            zones.append(SiteZone(
                zone_id=f"{profile.site_id}:{kind.value}:{len(zones)}", zone_type=kind,
                polygon=ring, area_m2=Polygon(ring).area, axis_yaw=yaw,
                mean_slope=float(slope[b:d, a:c][inside].mean()),
                elevation_m=float(z[b:d, a:c][inside].mean()),
            ))
    return sorted(zones, key=lambda zone: (list(ZoneType).index(zone.zone_type), -zone.area_m2))


def plan_site(topography: TopographyField, profile: SiteProfile, *, seed: int | None = None) -> SitePlan:
    """Select one contiguous plateau and a low basin, then classify remaining slopes."""
    length = profile.extent_m
    n = math.ceil(length / profile.grid_resolution_m)
    step = length / n
    center = np.array(profile.center_xy)
    lo, hi = center - length/2, center + length/2
    offsets = (np.arange(n) + .5) * step
    x, y = np.meshgrid(lo[0] + offsets, lo[1] + offsets)
    z = topography.eval(x, y)
    slope = np.hypot(*np.gradient(z, step, edge_order=2))
    distance = np.hypot(x - center[0], y - center[1]) / length
    relief = _local_mean(z, max(1, n//8)) - z
    flow = _catchment(z)
    water_cost = (_relative(z) - .35 * _relative(np.maximum(relief, 0))
                  - .12 * _relative(np.log(flow)) + np.maximum(slope - profile.waterfront_slope_max, 0) + .02 * distance)
    water = _grow(water_cost, np.ones_like(z, bool), round(z.size * profile.lake_fraction))

    flat = slope + 2 * np.maximum(slope - profile.core_slope_max, 0)
    flat_cost = _relative(_local_mean(flat, max(1, n//14)) + .25 * flat) + .65 * distance
    core = _grow(flat_cost, ~water, max(1, round(z.size * profile.core_fraction)))
    free = ~(water | core)
    ridge_score = (_relative(slope) + .4 * _relative(z) + .3 * distance
                   + np.maximum(slope - profile.terraced_slope_max, 0))
    ridge = _grow(-ridge_score, free, min(round(z.size * .16), max(0, int(free.sum()) - 1)))
    labels = np.select([core, water, ridge], [0, 1, 3], default=2).astype("uint8")

    # A concave plateau's centroid can fall outside it. Snap to the nearest member.
    points = np.column_stack((x[core], y[core]))
    delta = points - points.mean(axis=0)
    origin = points[np.argmin((delta**2).sum(axis=1))]
    axis = np.array([x[water].mean(), y[water].mean()]) - origin if water.any() else np.zeros(2)
    if np.linalg.norm(axis) < step:
        axis = np.linalg.eigh(delta.T @ delta)[1][:, -1]
    yaw = math.atan2(axis[1], axis[0])
    entrances = []
    for i in range(profile.entrance_count):
        angle = yaw + math.tau * i / profile.entrance_count
        direction = np.array([math.cos(angle), math.sin(angle)])
        edge = np.where(direction > 0, hi, lo)
        valid = np.abs(direction) > 1e-10
        t = np.min((edge - origin)[valid] / direction[valid])
        ax, ay = np.clip(origin + t * direction, lo, hi)
        entrances.append((ax, ay, topography.eval_scalar(ax, ay)))

    zones = _zones(labels, z, slope, profile, yaw)
    return SitePlan(
        site_id=profile.site_id, extent_m=length, bounds_min=tuple(lo), bounds_max=tuple(hi),
        zones=zones, main_axis_origin=tuple(origin), main_axis_yaw=yaw, entrance_anchors=entrances,
        lake_basins=[zone.polygon for zone in zones if zone.zone_type == ZoneType.WATERFRONT],
        provenance={"planner": "site_planner.grid_v1", "seed": seed,
                    "grid_shape": [n, n], "grid_resolution_m": [step, step],
                    "max_catchment_m2": float(flow.max()*step**2),
                    "mean_slope": float(slope.mean()), "min_elevation_m": float(z.min()),
                    "max_elevation_m": float(z.max()),
                    "zone_cells": {k.value: int((labels == i).sum()) for i, k in enumerate(ZoneType)}},
    )


build_site_plan = plan_site
