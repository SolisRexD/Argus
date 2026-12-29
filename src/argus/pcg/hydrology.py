"""R1: drainage first, then alluvial shelves, divides and fluvial incision.

The wet polygon, centreline XYZs and renderable triangles share a downstream
water-level function. All arrays are sampled south to north, in metres ENU.
"""
from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon, box
from shapely.geometry.polygon import orient

from ..ir.core import Physics
from ..utils import derived_seed
from .causal_types import BiomeGrid, HydrologyField
from .site_planner import _catchment, _local_mean

_THALWEG_GRADE = .002


def _river(x, width, wavelength, rng):
    """Scale the bends against measured sinuosity, including partial waves at the ends."""
    span = np.ptp(x)
    phase, drift, skew = rng.uniform(0, 2 * np.pi, 3)
    valley = span * (.032 * np.sin(2 * np.pi * x / span + drift) + rng.uniform(-.035, .035))
    angle = 2 * np.pi * x / wavelength + phase
    wave = np.sin(angle + .28 * np.sin(angle / 2 + skew)) * (1 + .11 * np.sin(angle / 3))
    target = rng.uniform(1.155, 1.195) if width <= 8 else rng.uniform(1.255, 1.355)
    lo, hi = 0., wavelength / 2
    for _ in range(24):
        amp = (lo + hi) / 2
        y = valley + amp * wave
        ratio = np.hypot(np.diff(x), np.diff(y)).sum() / np.hypot(span, y[-1] - y[0])
        if ratio < target:
            lo = amp
        else:
            hi = amp
    return y


def _profile(radius):
    """Breakpoints of the concave headwater grade, also used as mesh seams."""
    valley = .4 * radius
    rise = np.arange(0., .00024 * (radius - valley)**2, .31)
    offsets = np.unique(np.r_[np.sqrt(rise / .00024), 10., 20., 30., radius - valley])
    return valley + offsets, .00024 * offsets**2


def _stage(radius, x, y):
    # A gently descending thalweg through the alluvial plain. Tributary
    # headwaters have a concave longitudinal profile, graded to the same base.
    return _THALWEG_GRADE * (radius - x) + np.interp(np.abs(y), *_profile(radius))


def water_level(field: HydrologyField, x, y):
    """Design stage at wet XY, for bridge approaches; supports NumPy broadcasting."""
    return _stage(field.grid.bounds[1][0], np.asarray(x), np.asarray(y))


def _channels(cfg, radius, width, rng):
    n = int(cfg.get("tributaries", 1))
    if not 1 <= n <= 3:
        raise ValueError("tributaries must be in [1, 3]")
    wavelength = width * rng.uniform(10.8, 13.2)
    x = np.linspace(-radius, radius, int(np.ceil(2 * radius / min(2.5, width / 4))) + 1)
    y = _river(x, width, wavelength, rng)

    def xyz(a, b):
        return list(map(tuple, np.column_stack((a, b, _stage(radius, a, b))).tolist()))

    main = xyz(x, y)
    wetlands = [LineString(main).buffer(width / 2)]
    tributaries, widths, lakes = [], [], []
    # Choose separated confluences on outer bends. A shared station prevents
    # a hanging outlet. Preserve the opposite bank for later settlements.
    side = rng.choice([-1, 1])
    for i in range(n):
        station = -.71 + 1.30 * i / max(1, n - 1) + rng.uniform(-.06, .06)
        nearby = np.abs(x / radius - station) < .10
        j = np.argmax(np.where(nearby, side * y, -np.inf))
        t = np.linspace(0., 1., int(radius / 2) + 1)
        phase = rng.uniform(0, 2 * np.pi)
        # The tributary runs downhill towards +X even in its final flat reach.
        tx = x[j] - radius * (.12 * t + .005 * (np.sin(6 * np.pi * t + phase) - np.sin(phase)))
        ty = np.linspace(y[j], side * radius, len(t))
        # The upper ravine can wind more freely once it has head to lose.
        bend = np.clip((abs(ty) / radius - .42) / .25, 0., 1.)
        tx += .02 * radius * bend * np.sin(4 * np.pi * t)
        branch = xyz(tx[::-1], ty[::-1])
        branch[-1] = main[j]
        w = float(np.clip(.34 * width, 4., 7.))
        tributaries.append(branch)
        widths.append(w)
        wetlands.append(LineString(branch).buffer(w / 2))
        side *= -1
    if cfg.get("lake", False):
        # An asymmetric drowned bend, not a disconnected patch. Its centre
        # lies on the thalweg and the shoreline is part of the same polygon.
        k = np.argmin(abs(x - rng.uniform(.28, .52) * radius))
        a = np.linspace(0, 2 * np.pi, 72, endpoint=False)
        r = min(width * 2.5, .11 * radius) * (1 + .12 * np.sin(3*a) + .05 * np.sin(5*a))
        basin = Polygon(np.column_stack((x[k] + 1.65*r*np.cos(a), y[k] + r*np.sin(a))))
        lakes.append(list(basin.exterior.coords)[:-1])
        wetlands.append(basin)
    wet = shapely.union_all(wetlands).intersection(box(-radius, -radius, radius, radius))
    # A drowned bend may temporarily leave a small shoal enclosed by two arms.
    water = orient(Polygon(wet.exterior), sign=1)
    if cfg.get("m10", cfg.get("m10_3a", False)):
        # Round the joined shoreline before tiling or computing wet-bank
        # distances. Preserve the clipping lines along the world boundary.
        pts = np.asarray(water.exterior.coords)[:-1]
        smooth = []
        for a, b, c in zip(np.roll(pts, 1, 0), pts, np.roll(pts, -1, 0)):
            u, v = b-a, c-b
            turn = np.arccos(np.clip(u @ v / (np.linalg.norm(u)*np.linalg.norm(v)), -1., 1.))
            if turn < .02 or np.max(abs(b)) >= radius-1e-6:
                smooth.append(b)
                continue
            t = np.linspace(0., 1., 3 + int(turn * 6))[:, None]
            smooth.extend(b - .38*(1-t)**2*u + .38*t**2*v)
        water = orient(Polygon(smooth), sign=1)
        # Lake extents are water polygons too. Round-off at convex bank
        # corners must not leave the old basin projecting onto dry land.
        lakes = [list(Polygon(ring).intersection(water).exterior.coords)[:-1] for ring in lakes]
    return main, tributaries, widths, lakes, water, wavelength


def _ridged(shape, rng):
    """Ridged value-noise cascade: fine relief inherits parent ridge strength."""
    strength = 1.
    terrain = np.zeros(shape)
    for cells, amplitude in ((5, 1.), (10, .48), (20, .23), (40, .105), (80, .045)):
        p = np.linspace(0, cells, shape[0], endpoint=False)
        i = p.astype(int)
        u = p - i
        u = u*u*(3 - 2*u)
        knots = rng.uniform(-1, 1, (cells + 1, cells + 1))
        rows = knots[:, i] * (1-u) + knots[:, i+1] * u
        noise = rows[i] * (1-u[:, None]) + rows[i+1] * u[:, None]
        ridge = (1 - np.abs(noise)) ** 2 * strength
        terrain += ridge * amplitude
        strength = np.minimum(1., 1.7 * ridge)
    return terrain / terrain.max()


def _slope(z, dx):
    return np.hypot(*np.gradient(z, dx))


def _iterative_erosion(z: np.ndarray, water_dist: np.ndarray, dx: float,
                       iterations: int = 6) -> np.ndarray:
    """Apply a deterministic stream-power and thermal relaxation pass.

    This is deliberately a bounded, grid-local approximation. It preserves the
    surveyed channel floor while adding branching gullies and talus variation
    on uplands. The fixed iteration count keeps seeds reproducible across
    engines and avoids any dependency on a fluid solver.
    """
    out = np.asarray(z, dtype=np.float64).copy()
    base = out.copy()
    wet = np.exp(-np.maximum(water_dist, 0.0) / 16.0)
    for _ in range(max(1, int(iterations))):
        slope = _slope(out, dx)
        gx, gy = np.gradient(out, dx)
        flow = (0.22 + 0.78 * wet) * np.power(np.maximum(slope, 1e-5), 1.18)
        # Stream-power cut is strongest on dry steep slopes and fades at the
        # water edge where the channel geometry already supplies the bed.
        cut = np.clip(0.0038 * flow, 0.0, 0.045) * (1.0 - 0.72 * wet)
        out -= cut
        # Thermal diffusion only moves material from cells above the local
        # neighbourhood mean, producing short debris fans without flattening
        # broad ridges.
        nbr = 0.25 * (np.roll(out, 1, 0) + np.roll(out, -1, 0) +
                      np.roll(out, 1, 1) + np.roll(out, -1, 1))
        excess = np.maximum(out - nbr, 0.0)
        slide = np.minimum(0.018, 0.035 * excess) * (0.25 + 0.75 * np.clip(slope / .22, 0, 1))
        out -= slide
        # Deposit a fraction in the four neighbours. Keep the operation
        # conservative so total terrain volume changes only by erosion cut.
        dep = 0.25 * slide
        out += (np.roll(dep, 1, 0) + np.roll(dep, -1, 0) +
                np.roll(dep, 1, 1) + np.roll(dep, -1, 1))
        # Clamp the rim to the original macro envelope and protect the wet bed.
        out[0, :] = base[0, :]
        out[-1, :] = base[-1, :]
        out[:, 0] = base[:, 0]
        out[:, -1] = base[:, -1]
        out = np.maximum(out, base - 0.65)
    return out.astype(np.float32)


def _derive_splatmap(z: np.ndarray, distance: np.ndarray, moisture: np.ndarray,
                     dx: float, water: np.ndarray) -> np.ndarray:
    """Derive normalized meadow/forest/wet-bank/rock material weights."""
    slope = _slope(z, dx)
    # A local roughness term catches exposed knolls and cut slopes.
    mean4 = 0.25 * (np.roll(z, 1, 0) + np.roll(z, -1, 0) +
                    np.roll(z, 1, 1) + np.roll(z, -1, 1))
    rough = np.abs(z - mean4)
    slope_n = np.clip(slope / .34, 0.0, 1.0)
    wet_n = np.exp(-np.maximum(distance, 0.0) / 14.0)
    wet_n = np.maximum(wet_n, water.astype(float) * .85)
    forest = np.clip((0.25 + .65 * moisture) * (1.0 - .55 * slope_n) *
                     (0.55 + .45 * np.clip(rough / .9, 0, 1)), 0, 1)
    meadow = np.clip((1.0 - slope_n) * (1.0 - .75 * wet_n) *
                     (1.0 - .55 * forest), 0, 1)
    bank = np.clip(wet_n * (1.0 - .45 * slope_n) +
                   .12 * np.exp(-distance / 4.0), 0, 1)
    rock = np.clip(slope_n**1.35 + .42 * np.clip(rough / .65, 0, 1), 0, 1)
    weights = np.stack((meadow, forest, bank, rock), axis=-1).astype(np.float32)
    weights = np.maximum(weights, 1e-5)
    weights /= weights.sum(axis=-1, keepdims=True)
    return weights.astype(np.float32)


def _repose(z, dx):
    """Lower unsupported slopes to an octile talus envelope, never fill the channel."""
    # Interior centred gradients are constrained by both diagonal chords.
    # At the rim the one-sided stencil only has the two axial bounds.
    run = np.full_like(z, .635 * dx)
    run[:2] = run[-2:] = run[:, :2] = run[:, -2:] = .49 * dx
    while True:
        padded = np.pad(z, 1, mode="edge")
        sides = np.minimum(padded[:, :-2], padded[:, 2:])
        axial = np.minimum(sides[1:-1], np.minimum(padded[:-2, 1:-1], padded[2:, 1:-1]))
        diagonal = np.minimum(sides[:-2], sides[2:])
        cap = np.minimum(axial + run, diagonal + .898 * dx)
        if not np.any(z > cap):
            return z
        z = np.minimum(z, cap)


def _bank_distance(axis, water, tile=8):
    """Exact distances to bank segments, excluding the open ends on the boundary.

    Prune in tiles: a segment farther from the centre than its nearest
    neighbour plus the tile diagonal cannot win at any point in the tile.
    """
    points = shapely.get_coordinates(water)
    edge = (points[:-1] == points[1:]) & (abs(points[:-1]) == axis[-1])
    keep = ~edge.any(axis=1)
    ax, ay = points[:-1][keep].T
    u, v = np.diff(points, axis=0)[keep].T
    inverse = 1 / (u*u + v*v)

    def squared(x, y, index):
        rx, ry = x - ax[index], y - ay[index]
        vx, vy = u[index], v[index]
        t = np.clip((rx*vx + ry*vy) * inverse[index], 0., 1.)
        return (rx - t*vx)**2 + (ry - t*vy)**2

    size = len(axis)
    xs = np.pad(axis, (0, -size % tile), mode="edge").reshape(-1, tile)
    centers = (xs[:, :1] + xs[:, -1:]) / 2
    diagonal = (tile - 1) * (axis[1] - axis[0]) * np.sqrt(2)
    result = np.empty((size, size))
    for row in range(0, size, tile):
        ys = axis[row:row+tile]
        d = np.sqrt(squared(centers, ys.mean(), slice(None)))
        cols, candidates = np.nonzero(d <= d.min(axis=1)[:, None] + diagonal)
        d2 = squared(xs[cols, None, :], ys[:, None], candidates[:, None, None])
        starts = np.r_[0, np.flatnonzero(np.diff(cols)) + 1]
        nearest = np.minimum.reduceat(d2, starts, axis=0)
        result[row:row+tile] = nearest.transpose(1, 0, 2).reshape(len(ys), -1)[:, :size]
    return np.sqrt(result)


def _terrain(x, y, dx, width, relief, main, floodplain, water, rng, *, m10=False, basin=False):
    radius = x[0, -1]
    wet = shapely.intersects_xy(water, x, y)
    distance = _bank_distance(x[0], water)
    stage = _stage(radius, x, y)
    water_dist = np.where(wet, 0., distance)
    terrace = rng.uniform(1.9, 2.45)
    # Channel, bank and gravel bench. Leave a modest submerged lip to keep
    # even sub-cell slivers wet under bilinear terrain interpolation.
    shelf = _THALWEG_GRADE * (radius - x) + terrace + .006 * water_dist
    bank = stage - .45 + .43 * np.where(wet, -np.minimum(distance, 2.), distance)
    # A broad primary terrace behind the floodplain allows settlement on
    # both sides. The watershed responds to the long bends, not every ripple.
    river = np.interp(x[0], *np.asarray(main)[:, :2].T)
    axis = _local_mean(river[None, :], int(5.5 * width / dx))[0]
    shelf_width = max(.3 * radius, floodplain + 2.2 * width)
    upland = np.clip((np.abs(y - axis) - shelf_width) / (radius - shelf_width), 0., 1.)
    if basin:
        # A bowl with a tilted, asymmetric rim. Tributaries cut the rim at
        # both ends, and the channel and lake stages remain authoritative.
        r = np.hypot(.87*x, y - .45*axis + .18*x)
        rim = np.clip((r/radius - .58)/.40, 0., 1.)
        upland = np.maximum(.60*upland, rim)
    ramp = upland * upland * (3 - 2 * upland)
    ridge = _ridged(x.shape, rng)
    uplift = relief * ramp * (.5 + .58 * ridge)
    uplift *= np.clip((np.abs(y - river) - floodplain) / (3 * width), 0., 1.)
    # A V-profile around the tributaries, a U-profile across the broad valley.
    initial = np.minimum(shelf + uplift, bank)
    flow = _catchment(initial)
    power = np.sqrt(flow) * _slope(initial, dx)
    # Limit erosion to the erodible layer; diffuse sediment over a 3x3
    # neighbourhood. Protect the dry bench but incise both hills and bed.
    cut = _local_mean(np.minimum(power, 3.), 1)
    z = np.minimum(np.maximum(shelf + uplift - ramp * cut, stage + 1.2), bank)
    z -= .25 * cut * np.where(wet, np.minimum(distance / 3., 1.), 0.)
    z = _repose(z, dx)
    # Several short stream-power/thermal passes give the ridges and gullies
    # measurable branching relief while retaining the surveyed water floor.
    # M10 is opt-in so the historical proxy generator remains byte-for-byte
    # stable for M1-M9 worlds.
    if m10:
        z = _iterative_erosion(z, water_dist, dx, iterations=6)
        z = _repose(z, dx)
    return z, water_dist


def build_hydrology(cfg: dict, seed: int) -> HydrologyField:
    """Generate a deterministic river network and its co-registered biome grid."""
    radius = .5 * float(cfg.get("extent_m", 800))
    width = float(cfg.get("river_width_m", 18))
    relief = float(cfg.get("relief_m", 36))
    if not 0 < width < radius / 9 or relief <= 0:
        raise ValueError("positive relief and at least 18 river widths across the site required")
    rng = np.random.default_rng(derived_seed(seed, "hydrology"))
    main, branches, widths, lakes, water, wavelength = _channels(cfg, radius, width, rng)
    floodplain = width * rng.uniform(4.7, 5.6)
    axis = np.linspace(-radius, radius, 513)
    dx = axis[1] - axis[0]
    x, y = np.meshgrid(axis, axis)
    m10 = bool(cfg.get("m10", cfg.get("m10_3a", False)))
    z, distance = _terrain(x, y, dx, width, relief, main, floodplain, water, rng, m10=m10,
                           basin=cfg.get("landform") == "ridge_basin")
    catchment = _catchment(z)
    log_area = np.log(catchment)
    moisture = np.clip(np.exp(-distance / 45.) + .35 * log_area / log_area.max(), 0., 1.)
    grid = BiomeGrid((-radius, -radius), float(dx), z, _slope(z, dx), distance, moisture, catchment)
    splat = _derive_splatmap(z, distance, moisture, dx, shapely.intersects_xy(water, x, y)) if m10 else None
    return HydrologyField(grid, main, width, water, branches, widths, lakes, floodplain, wavelength, splatmap=splat)


def _water_tiles(field):
    """Cut at grade breaks, then limit each clearance envelope to <40 cm.

    Gate 2 compares whole-mesh Z extrema with the lane. Splitting on stage
    rather than river chainage also works at confluences and drowned bends.
    """
    radius = field.grid.bounds[1][0]
    breaks, _ = _profile(radius)
    bands = np.r_[-breaks[::-1], breaks]
    for low, high in zip(bands, bands[1:]):
        strip = field.water.intersection(box(-radius, low, radius, high))
        rise = abs(_stage(radius, 0, high) - _stage(radius, 0, low))
        for part in shapely.get_parts(strip):
            if part.area <= 0:
                continue
            left, _, right, _ = part.bounds
            count = max(1, int(np.ceil(_THALWEG_GRADE * (right - left) / (.39 - rise))))
            cuts = np.linspace(left, right, count + 1)
            for a, b in zip(cuts, cuts[1:]):
                for poly in shapely.get_parts(part.intersection(box(a, low, b, high))):
                    if poly.area > 0:
                        yield orient(poly, sign=1.)


def add_water(scene, field: HydrologyField) -> None:
    """Publish a continuous, non-colliding, triangulated water skin in world ENU."""
    for i, polygon in enumerate(_water_tiles(field)):
        # Round at OBJ precision before triangulating, not after: eliminate
        # near-duplicate vertices and preserve the concave shoreline exactly.
        polygon = shapely.set_precision(polygon, 1e-5)
        if polygon.is_empty:
            continue
        triangles = shapely.constrained_delaunay_triangles(polygon)
        xy = shapely.get_coordinates(triangles).reshape(-1, 4, 2)[:, :3]
        a, b = xy[:, 1] - xy[:, 0], xy[:, 2] - xy[:, 0]
        clockwise = a[:, 0]*b[:, 1] < a[:, 1]*b[:, 0]
        xy[clockwise] = xy[clockwise, ::-1]
        points, indices = np.unique(xy.reshape(-1, 2), axis=0, return_inverse=True)
        vertices = np.column_stack((points, water_level(field, *points.T)))
        scene.add_mesh_node(f"water_{i:03d}", vertices, indices.reshape(-1, 3),
                            "prop", "water", fp_pts=list(orient(polygon).exterior.coords)[:-1],
                            tags=["water"])
        scene.nodes[-1].physics = Physics(collision="none")
