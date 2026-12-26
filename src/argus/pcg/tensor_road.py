"""Galin valley routes followed by Chen major/minor streamlines (RFC-0006).

The chart is the downstream X axis of the hydrology contract. Its two banks
are separate search domains: only surveyed fords can connect them. Stations
are inserted into existing curves *before* fitting the final Catmull splines.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from heapq import heappop, heappush
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import polygonize

from .causal_types import BridgeSpan, HydrologyField, TensorEdge, TensorGraph
from .seeds import SeedTree
from .spline_road import SurfaceModifier, catmull_rom_chain


def _smooth(values, sigma):
    n = math.ceil(3*sigma)
    k = np.exp(-.5*(np.arange(-n, n+1)/sigma)**2)
    return np.convolve(np.pad(values, n, mode="edge"), k/k.sum(), "valid")


def _astar(x, y, z, allowed, penalty, start, end):
    """Forward-star valley chart, metric A* with admissible Euclidean heuristic.

    Travelling across contours costs more than following them. Longitudinal
    grade is measured on each candidate step, not from a scalar slope map.
    """
    dx, dy = float(x[1]-x[0]), float(y[1]-y[0])
    steps = [(dj, math.hypot(dx, dj*dy)) for dj in (0, -1, 1, -2, 2)]
    best, parent = np.full(z.shape, np.inf), np.full(z.shape, -1, dtype=int)
    best[0, start] = 0.
    queue = [(0., 0., 0, start)]
    while queue:
        _, g, i, j = heappop(queue)
        if g > best[i, j]:
            continue
        if i == len(x)-1:
            if j != end:
                continue
            cols = [j]
            while i:
                cols.append(parent[i, cols[-1]])
                i -= 1
            return y[cols[::-1]]
        for dj, dist in steps:
            k = j + dj
            if k < 0 or k >= len(y) or not allowed[i+1, k]:
                continue
            s = abs(z[i+1, k]-z[i, j])/dist
            cost = g + dist*(1 + 18*s*s + 60*(s > .10) + penalty[i+1, k])
            if cost < best[i+1, k]:
                parent[i+1, k], best[i+1, k] = j, cost
                h = math.hypot(x[-1]-x[i+1], (end-k)*dy)
                heappush(queue, (cost+h, cost, i+1, k))
    raise ValueError("unreachable river gateway")


def _arteries(f):
    """Select four low passes on the two ends of the valley; skirt embayments."""
    (xmin, ymin), (xmax, ymax) = f.grid.bounds
    x = np.linspace(xmin+22, xmax-22, round((xmax-xmin-44)/4)+1)
    y = np.arange(ymin+20, ymax-20, 3.)
    X, Y = np.meshgrid(x, y, indexing="ij")
    z, slope = f.eval(X, Y), f.grid.sample("slope", X, Y)
    d = f.grid.sample("water_dist", X, Y)
    main = LineString(np.asarray(f.main)[:, :2]).buffer(f.width_m/2)
    lake = shapely.union_all([Polygon(p) for p in f.lakes])
    # The main channel is impassable here. Side streams have a very high
    # crossing cost, which favours the shortest, transverse crossing.
    protected = main.union(lake).buffer(15.)
    cuts = shapely.linestrings(np.stack([np.column_stack((x, np.full_like(x, v)))
                                         for v in (ymin, ymax)], axis=1))
    bounds = shapely.bounds(shapely.intersection(cuts, protected))
    banks = []
    for side, shore in ((-1, bounds[:, 1]), (1, bounds[:, 3])):
        offset = side*(Y-shore[:, None])
        allowed = (offset >= 0) & (offset < 90)
        # Prefer terrace sites, not the water's edge or an upland bypass.
        cost = 120*(d < 1.) + .001*(offset-4.)**2 + .8*slope
        passes = z + 75*slope + .012*(offset-5.)**2
        a, b = np.argmin(np.where(allowed, passes, np.inf)[[0, -1]], axis=1)
        route = _astar(x, y, z, allowed, cost, a, b)
        # Smooth the A* staircase, restoring the dry setback at convex bends.
        t = _smooth(route, 4.)
        deficit = np.maximum(0., side*(shore-t))
        t += side*np.max(deficit[:, None]*np.exp(-.5*((x[:, None]-x)/20)**2), axis=0)
        banks.append(_landings(f, _Band(x, t, "astar"), side))
    return banks


class _Tensor:
    """Traceless [[a,b],[b,-a]] field; sum in doubled angles, not headings."""

    def __init__(self, f, core, yaw, radius):
        grid = f.grid
        self.origin, self.dx = grid.origin, grid.dx
        y, x = np.indices(grid.elevation.shape)*grid.dx
        x += grid.origin[0]
        y += grid.origin[1]
        # A road responds to topography on its bench scale, not single cells.
        def contour(layer):
            n = max(1, round(10/grid.dx))
            gx = np.roll(layer, -n, 1)-np.roll(layer, n, 1)
            gy = np.roll(layer, -n, 0)-np.roll(layer, n, 0)
            return np.arctan2(gx, -gy), np.hypot(gx, gy)/(2*n*grid.dx)

        terrain, slope = contour(grid.elevation)
        shore, _ = contour(grid.water_dist)
        distance = np.hypot(x-core[0], y-core[1])
        trunk = np.asarray(f.main)
        valley = _smooth(np.interp(x[0], trunk[:, 0], trunk[:, 1]), 46/grid.dx)
        base = np.arctan(np.gradient(valley, grid.dx))
        self.a, self.b = np.zeros_like(x), np.zeros_like(x)
        for angle, weight in (
            (base, 1.),
            (terrain, np.minimum(4., 18*slope)),
            (shore, 2.4*np.maximum(0., 1.-grid.water_dist/80)),
            (yaw, 9*np.maximum(0., 1.-(distance/radius)**2)**2),
        ):
            self.a += weight*np.cos(2*angle)
            self.b += weight*np.sin(2*angle)

    def gradient(self, x, y):
        u, v = (x-self.origin[0])/self.dx, (y-self.origin[1])/self.dx
        h, w = self.a.shape
        j, i = min(max(int(u), 0), w-2), min(max(int(v), 0), h-2)
        s, t = u-j, v-i

        def interp(a):
            return ((1-t)*((1-s)*a[i, j]+s*a[i, j+1])
                    + t*((1-s)*a[i+1, j]+s*a[i+1, j+1]))

        # dY/dX of the major eigenline; dX/dY is its negative on the minor.
        # Limit the turn within a single downstream chart before re-seeding.
        return math.tan(max(-.62, min(.62, .5*math.atan2(interp(self.b), interp(self.a)))))


def _rk4(fn, x, y, h):
    k1 = fn(x, y)
    k2 = fn(x+h/2, y+h*k1/2)
    k3 = fn(x+h/2, y+h*k2/2)
    k4 = fn(x+h, y+h*k3)
    return y + h*(k1+2*k2+2*k3+k4)/6


@dataclass
class _Band:
    x: np.ndarray
    y: np.ndarray
    source: str
    ports: list = field(default_factory=list)

    def at(self, x):
        return float(x), float(np.interp(x, self.x, self.y))

    def snap(self, p):
        near = min(self.ports, key=lambda q: math.dist(q, p), default=None)
        if near and math.dist(near, p) < 22:
            return near
        return p


def _landings(f, band, side):
    """Square a longitudinal approach to the local tributary normal.

    Fit a short, straight deck between eased approach curves. Preserve
    the main bank setback even at the inside of a confluence.
    """
    x, y = band.x, band.y
    for stream in f.tributaries:
        channel = LineString(np.asarray(stream)[:, :2])
        p = channel.intersection(LineString(np.c_[x, y]))
        if not isinstance(p, Point) or p.is_empty:
            continue
        base = y.copy()
        for _ in range(3):
            s = channel.project(p)
            dx, dy = np.subtract(channel.interpolate(s+3).coords[0], channel.interpolate(s-3).coords[0])
            if abs(dy) < 1:
                break
            along = x-p.x
            cross = -dx/dy*along
            near = abs(along) <= 16
            intercept = side*np.max(side*(base-cross)[near])
            weight = np.clip((abs(along)-17)/42, 0, 1)
            weight = weight**2*(3-2*weight)
            y[:] = weight*base + (1-weight)*(intercept+cross)
            p = channel.intersection(LineString(np.c_[x, y]))
            if not isinstance(p, Point) or p.is_empty:
                break
    return band


def _major(tensor, bank, side, spacing, f):
    """Seed on a buildable terrace and trace in both directions. A soft
    separation term prevents converging streamlines on steep valley sides.
    """
    x = bank.x
    corridor = _smooth(bank.y, 9.)
    offsets = spacing*np.linspace(.70, 1.23, 17)[:, None]
    Y = corridor + side*offsets
    ground = f.eval(x, Y)
    score = (offsets/spacing-1)**2 + .7*f.grid.sample("slope", x, Y)
    score += .012*np.abs(ground-f.eval(x, corridor))
    target = _smooth(Y[score.argmin(axis=0), np.arange(len(x))], 5.)
    seed = int(score.min(axis=0).argmin())
    y = target.copy()

    def direction(a, b):
        return tensor.gradient(a, b) + step*(np.interp(a, x, target)-b)/60

    for step in (-1, 1):
        for i in range(seed+step, len(x) if step == 1 else -1, step):
            y[i] = _rk4(direction, x[i-step], y[i-step], x[i]-x[i-step])
    return _landings(f, _Band(x, _smooth(y, 3.5), "major"), side)


def _minor(tensor, a, other, side):
    """Follow the minor integral curve to its first major intersection."""
    x, y = a
    trace = [a]
    for _ in range(50):
        x = _rk4(lambda v, u: -tensor.gradient(u, v), y, x, side*4)
        y += side*4
        trace.append((x, y))
        if side*(y-other.at(x)[1]) >= 0:
            cross = LineString(trace[-2:]).intersection(LineString(np.c_[other.x, other.y]))
            if isinstance(cross, Point) and not cross.is_empty:
                return trace[:-1]+[other.at(cross.x)]
            return None
    return None

def _fords(f, banks):
    """Survey perpendicular dry-to-dry crossings. Avoid confluences/lakes."""
    points = np.asarray(f.main)[:, :2]
    lines = [LineString(np.c_[b.x, b.y]) for b in banks]
    options = []
    for p, tangent in zip(points, np.gradient(points, axis=0)):
        if abs(tangent[1]) > .50*tangent[0]:
            continue
        normal = np.array([-tangent[1], tangent[0]])/np.linalg.norm(tangent)
        axis = LineString([p-160*normal, p+160*normal])
        cuts = [axis.intersection(l) for l in lines]
        if not all(isinstance(q, Point) and not q.is_empty for q in cuts):
            continue
        a, b = [bank.at(q.x) for bank, q in zip(banks, cuts)]
        link = LineString([a, b])
        wet = link.intersection(f.water)
        if not isinstance(wet, LineString) or not 0 < wet.length < 1.15*f.width_m:
            continue
        score = link.length + 32*abs(normal[0]) + 4*abs(f.eval_scalar(*a)-f.eval_scalar(*b))
        options.append((score, a, b))
    return sorted(options)


@dataclass
class _Section:
    control: list
    source: str

    def __post_init__(self):
        pts = catmull_rom_chain(self.control)
        pts[0], pts[-1] = self.control[0], self.control[-1]
        self.line = LineString(pts)
        self.ends = self.control[0], self.control[-1]
        self.angles = {}
        for p, i in zip(self.ends, (1, -2)):
            self.angles[p] = [math.atan2(q[1]-p[1], q[0]-p[0])
                              for q in (self.ends[i], self.control[i], pts[i])]


def _fit(trace, a, b, source):
    """Respace integral/A* samples and ease in any endpoint snap."""
    trace = np.asarray(trace)
    s = np.r_[0., np.hypot(*np.diff(trace, axis=0).T).cumsum()]
    t = np.linspace(0, 1, max(2, round(s[-1]/18))+1)
    path = np.column_stack([np.interp(t*s[-1], s, col) for col in trace.T])
    path += (1-t[:, None])*(a-trace[0]) + t[:, None]*(b-trace[-1])
    if source == "minor":
        path[1:-1] = .25*path[:-2]+.5*path[1:-1]+.25*path[2:]
    return _Section([a, *map(tuple, path[1:-1].tolist()), b], source)


def _compatible(section, others):
    if math.dist(*section.ends) < 38 or not section.line.is_simple:
        return False
    for other in others:
        shared = section.angles.keys() & other.angles.keys()
        if shared:
            for p in shared:
                if any(abs(math.remainder(a-b, math.tau)) < math.radians(43)
                       for a, b in zip(section.angles[p], other.angles[p])):
                    return False
            if not section.line.touches(other.line):
                return False
        elif section.line.distance(other.line) < 17:
            return False
    return True


class _Plan:
    """Insert links transactionally. Recheck both halves of a split against
    their neighbours, for both endpoint chords and actual spline tangents.
    """
    def __init__(self, f, theme):
        self.f, self.theme = f, theme
        self.sections = {}
        self.core = None

    def connect(self, near, far, trace, source):
        if not trace:
            return False
        a, b = near.snap(trace[0]), far.snap(trace[-1])
        if source == "ford" and (a != trace[0] or b != trace[-1]):
            return False
        if any(Point(q).distance(self.f.water) < 12 for q in (a, b)):
            return False
        inserts, replaced = [], set()
        for band, p in ((near, a), (far, b)):
            if p in band.ports:
                continue
            j = bisect_left(band.ports, p)
            neighbors = band.ports[max(j-1, 0):j+1]
            if len(neighbors) == 2:
                replaced.add(tuple(neighbors))
            for q in neighbors:
                u, v = sorted([p, q])
                if math.dist(u, v) < 38 or v[0]-u[0] < 25:
                    return False
                mask = (band.x > u[0]) & (band.x < v[0])
                curve = np.vstack([u, np.c_[band.x[mask], band.y[mask]], v])
                inserts.append(_fit(curve, u, v, band.source))
        inserts.append(_fit(trace, a, b, source))
        active = [v for k, v in self.sections.items() if k not in replaced]
        for sec in inserts:
            if not _compatible(sec, active):
                return False
            wet = self.f.water.intersection(sec.line)
            if wet.is_empty:
                if sec.line.distance(self.f.water) < 9:
                    return False
            elif sec.source == "minor":
                return False
            elif not isinstance(wet, LineString) or wet.length > 1.2*self.f.width_m:
                return False
            active.append(sec)
        for key in replaced:
            del self.sections[key]
        for sec in inserts:
            self.sections[sec.ends] = sec
        for band, p in ((near, a), (far, b)):
            if p not in band.ports:
                band.ports.insert(bisect_left(band.ports, p), p)
        return True


def _grow(plan, bank, outer, side, tensor, spacing, rng, limit):
    """Sample transverse seeds densest near the core, connecting to existing
    nodes where possible. One isolated shoot is a dead end, not a road.
    """
    before, ports = plan.sections.copy(), bank.ports.copy()
    seeds = list(bank.x)
    seeds += [q[0] for q in bank.ports]
    seeds = [x for x in seeds if abs(x-plan.core[0]) < limit]
    if not seeds:
        return
    def priority(x):
        if x == bank.x[0] or x == bank.x[-1]:
            return -10.
        p = bank.at(x)
        if p in bank.ports:
            return -5.
        return rng.random()+.6*math.dist(p, plan.core)/limit
    for x in sorted(seeds, key=priority):
        a = bank.at(x)
        if any(math.dist(p, a) < spacing for p in bank.ports if p not in ports):
            continue
        b = outer.at(x)
        if any(math.dist(p, b) < spacing*.88 for p in outer.ports):
            continue
        trace = _minor(tensor, a, outer, side)
        if trace:
            b = trace[-1]
            if abs(plan.f.eval_scalar(*a)-plan.f.eval_scalar(*b)) > 6.8:
                continue
            if plan.connect(bank, outer, trace, "minor"):
                continue
        # Where a full trace misses the map, shorten to the closest admissible
        # boundary port with a vertical connector.
        if x in (bank.x[0], bank.x[-1]):
            plan.connect(bank, outer, [a, outer.at(x)], "minor")
    if len(outer.ports) < 2:
        bank.ports, plan.sections = ports, before
        outer.ports.clear()


def _pass_route(f, band, side, a, b, reach):
    """Heading-aware A* over the upland. The search must gain a ridge
    contour before descending, but chooses where (and whether) to turn.
    """
    (x0, y0), (x1, y1) = f.grid.bounds
    step = 8.
    xs = np.arange(x0+15, x1-14, step)
    ys = np.arange(y0+15, y1-14, step)
    X, Y = np.meshgrid(xs, ys)
    ground = f.eval(X, Y)
    slope = f.grid.sample("slope", X, Y)
    boundary = np.interp(X, band.x, band.y)
    dry = (f.grid.sample("water_dist", X, Y) > 18) & (slope < .48)
    valid = dry & (side*(Y-boundary) > 18)
    pass_line = reach*(y1-y0)/2
    # Exclude the footprints of existing roads except for the two mouths.
    def mouth(p):
        j, i = int(abs(xs-p[0]).argmin()), int(abs(ys-p[1]).argmin())
        valid[:] |= dry & (np.hypot(X-p[0], Y-p[1]) < 28)
        # Preserve the up-slope departure cone through the first few moves.
        valid[:] &= (np.hypot(X-p[0], Y-p[1]) > 62) | (abs(X-p[0]) <= 5+.30*abs(Y-p[1]))
        return i, j
    start, finish = mouth(a), mouth(b)
    moves = [(2, 0), (2, 1), (1, 1), (1, 2), (0, 2), (-1, 2), (-1, 1), (-2, 1),
             (-2, 0), (-2, -1), (-1, -1), (-1, -2), (0, -2), (1, -2), (1, -1), (2, -1)]
    heading = 4 if side == 1 else 12
    initial = (*start, heading, False)
    best, previous = {initial:0.}, {}
    queue = [(0., 0., initial)]
    # The reflected end point bounds the remaining distance via the pass.
    heuristic = [np.hypot(X-b[0], Y-(2*side*pass_line-b[1])), np.hypot(X-b[0], Y-b[1])]
    while queue:
        _, g, state = heappop(queue)
        if g > best[state]:
            continue
        i, j, k, crossed = state
        if crossed and (i, j) == finish and (k-heading)%16 in (7, 8, 9):
            points = []
            while state != initial:
                i, j = state[:2]
                points.append((xs[j], ys[i]))
                state = previous[state]
            path = np.array([a, *points[:0:-1], b])
            for _ in range(3):
                path[1:-1] = .25*(path[:-2]+2*path[1:-1]+path[2:])
            return path
        for turn in (0, 1, -1, 2, -2):
            h = (k+turn)%16
            dj, di = moves[h]
            r, c = i+di, j+dj
            if not (0 <= r < len(ys) and 0 <= c < len(xs) and valid[r, c]):
                continue
            length = step*math.hypot(di, dj)
            grade = abs(ground[r, c]-ground[i, j])/length
            cost = g + length*(1+24*grade**2+45*max(0., grade-.085)+slope[r, c]) + 3.5*turn**2
            reached = crossed or side*ys[r] >= pass_line
            child = (r, c, h, reached)
            if cost < best.get(child, math.inf):
                previous[child], best[child] = state, cost
                heappush(queue, (cost+heuristic[int(reached)][r, c], cost, child))
    return None


def _climb(plan, band, side):
    """Return to a different existing junction; never leave an uphill stub."""
    if len(band.ports) < 3:
        return
    options = [(a, b) for i, a in enumerate(band.ports) for b in band.ports[i+2:]
               if LineString([a, b]).distance(plan.f.water) > 18]
    for a, b in sorted(options, key=lambda pair:-math.dist(*pair))[:4]:
        path = _pass_route(plan.f, band, side, a, b, .70)
        if path is None:
            continue
        # Split on the ascent and descent, preserving long continuous bends
        # rather than replacing every direction change by a flat junction.
        k = int(np.argmax(side*path[:, 1]))
        if min(k, len(path)-k-1) < 5:
            continue
        for delta in (4, 3, 5, 7):
            if len(path) < 2*delta+5:
                continue
            parts = [path[:delta+1], path[delta:-delta], path[-delta-1:]]
            lines = [_Section(list(map(tuple, p.tolist())), "pass_astar") for p in parts]
            active = list(plan.sections.values())
            for sec in lines:
                if not _compatible(sec, active) or sec.line.distance(plan.f.water) < 12:
                    break
                active.append(sec)
            else:
                plan.sections.update({s.ends:s for s in lines})
                return


def _publish(plan, banks, yaw, rng):
    f, theme, sections = plan.f, plan.theme, list(plan.sections.values())
    ids = {q: f"n{i}" for i, q in enumerate(sorted({p for s in sections for p in s.ends}))}
    gates = [b.ports[i] for b in banks for i in (0, -1)]
    graph = TensorGraph({v:k for k, v in ids.items()}, [], plan.core, yaw, gates)
    profiles = {"arterial": (3.50, 1.2 if theme == "village" else 2., 45),
                "boulevard": (3.40, 3., 35), "street": (3.10, 2.3, 30),
                "narrow_lane": (2.45, 1.25, 20)}
    lengths = {}
    for i, sec in enumerate(sorted(sections, key=lambda s: (s.source, s.ends))):
        wet = f.water.intersection(sec.line)
        distance = sec.line.distance(Point(plan.core))
        if not wet.is_empty or sec.source in ("astar", "ford"):
            kind = "arterial" if distance > 125 or not wet.is_empty else "boulevard"
        elif sec.source == "major" and distance < 145 and theme == "campus":
            kind = "boulevard"
        else:
            kind = "narrow_lane" if distance > 190 or theme == "village" else "street"
        width, walk, speed = profiles[kind]
        a, b = sec.ends
        e = TensorEdge(f"t{i}", ids[a], ids[b], sec.control, lane_width_m=width,
                       sidewalk_width_m=walk, speed_limit_mps=speed/3.6, road_class=kind,
                       max_banking_deg=3.5, is_bridge=not wet.is_empty, source=sec.source)
        graph.edges.append(e)
        lengths[e.edge_id] = sec.line.length
        if e.is_bridge:
            c = wet.interpolate(.5, normalized=True)
            reach = min([f.main, *f.tributaries], key=lambda r: LineString(r).distance(c))
            z = LineString(reach).interpolate(LineString(reach).project(c)).z
            graph.bridges.append(BridgeSpan(edge_id=e.edge_id, center=(c.x, c.y),
                                            length_m=wet.length+12, water_z=z))
    # Each damage patch has its own unambiguous ribbon and reference profile.
    local = [e for e in graph.edges if e.road_class in ("street", "narrow_lane")]
    rng.shuffle(local)
    local.sort(key=lambda e: (e.road_class != "narrow_lane", -lengths[e.edge_id]))
    if len(local) < 8:
        raise ValueError("too few independent secondary streets for the damage budget")
    n_wave = min(3, len(local)-6)
    for i, e in enumerate(local[:n_wave+min(10, max(6, len(local)//4))]):
        if i < n_wave:
            mod = SurfaceModifier("washboard", .5, 14., .034)
        else:
            mod = SurfaceModifier("pothole", rng.uniform(.43, .57), 2.45, -rng.uniform(.094, .110),
                                  -.52*e.lane_width_m, .78)
        e.surface_mods.append(mod)
    for e in graph.edges:
        if e.road_class == "boulevard" and lengths[e.edge_id] > 52:
            e.surface_mods.append(SurfaceModifier("speed_hump", 11.5/(lengths[e.edge_id]-14), 3., .065))
    faces = sorted(polygonize([s.line for s in sections]), key=lambda p: p.distance(Point(plan.core)))
    if len(faces) != len(graph.edges)-len(ids)+1:
        raise ValueError("incomplete planar embedding")
    graph.blocks = {f"b{i}":list(orient(p).exterior.coords)[:-1] for i, p in enumerate(faces)}
    return graph


def build_tensor_graph(field: HydrologyField, cfg: dict, seed: int) -> TensorGraph:
    """Surviving settlement layers: river routes → bridgeheads → terraces → plots."""
    rng = SeedTree(seed).stream("topology").derive("tensor_road").rng()
    theme = cfg["theme"]
    banks = _arteries(field)
    plan = _Plan(field, theme)
    spacing, density, radius = {"town":(82, 56, 110), "village":(83, 90, 50),
                                "campus":(99, 77, 205)}[theme]
    for _, a, b in _fords(field, banks):
        if any(abs(p[0]-a[0]) < (260 if theme == "village" else 165) for p in banks[0].ports):
            continue
        plan.connect(*banks, [a, b], "ford")
    if not banks[0].ports:
        raise ValueError("no feasible river crossing")
    # A flat bridgehead with room to expand, not a geometric centre.
    def score(pair):
        _, p = pair
        return (field.grid.sample("slope", *p)*60 + .000018*p[0]**2
                + field.eval_scalar(*p) - .012*Point(p).distance(field.water))
    bank, plan.core = min([(b, p) for b in banks for p in b.ports], key=score)
    x = plan.core[0]
    yaw = math.atan2(bank.at(x+32)[1]-bank.at(x-32)[1], 64)
    tensor = _Tensor(field, plan.core, yaw, radius)
    for side, bank in zip((-1, 1), banks):
        major = _major(tensor, bank, side, spacing, field)
        _grow(plan, bank, major, side, tensor, density, rng, math.inf)
        if theme == "village":
            _climb(plan, major, side)
        if theme != "village" and major.ports:
            upper = _major(tensor, major, side, spacing, field)
            _grow(plan, major, upper, side, tensor, density+8, rng, 275.)
    return _publish(plan, banks, yaw, rng)
