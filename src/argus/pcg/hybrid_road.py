"""Deterministic planar hybrid road skeleton for the causal PCG pipeline.

The module only produces the L2 graph contract.  It deliberately does not know
about a renderer, a simulator, or a concrete site.  A square ordered core is
stitched to a terrain-following perimeter.  The construction is small enough
to make the planarity and junction constraints explicit, while remaining useful
for arbitrary ``SitePlan`` instances.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import random

import numpy as np
from shapely import contains_xy, get_parts
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import polygonize, unary_union

from .causal_types import DistrictParcel, HybridEdge, HybridGraph, HybridNode, SitePlan, ZoneType
from .spline_road import TopographyField, catmull_rom_chain


@dataclass(frozen=True)
class _Frame:
    origin: np.ndarray
    ux: np.ndarray
    uy: np.ndarray

    def to_world(self, x: float, y: float) -> tuple[float, float]:
        p = self.origin + self.ux * x + self.uy * y
        return float(p[0]), float(p[1])


def _stable_int(seed: int, text: str) -> int:
    digest = hashlib.sha256(f"{seed}:{text}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "little")


def _regions(site):
    return {kind: unary_union([Polygon(z.polygon) for z in site.zones_of(kind)])
            for kind in ZoneType}


def _terrain_curve(a, b, topo, strength, lo, hi, water, inward_limit):
    """Find a low-cut, gentle contour route through normal-offset stations.

    The loop is CCW (positive offsets point toward the grid). Keep two
    collinear controls per end so even Catmull-Rom's first span is straight.
    """
    a, b = np.asarray(a), np.asarray(b)
    d = b - a
    length = float(np.linalg.norm(d))
    if length < 110 or topo is None or strength <= 0:
        return [tuple(a), tuple(b)]
    n = np.array([-d[1], d[0]], dtype=float) / length
    spans = max(7, math.ceil(length / 29))
    step = length / spans
    t = np.linspace(0., 1., spans + 1)
    base = a + t[:, None] * d
    radius = min(.20 * length, 80.) * min(strength, 1.25)
    # Keep exact zero available at every station, including the pinned ends.
    offsets = np.linspace(-1., 1., 49) * radius
    xy = base[:, None, :] + offsets[None, :, None] * n
    x, y = xy.transpose(2, 0, 1)
    h = topo.eval(x, y)
    target = np.interp(t, [0., 1.], h[[0, -1], len(offsets) // 2])
    slope = np.hypot(topo.eval(x+1, y) - topo.eval(x-1, y),
                     topo.eval(x, y+1) - topo.eval(x, y-1)) / 2
    # Cut/fill error (metres), cross-slope over a 10 m bench and protected basin.
    cost = abs(h - target[:, None]) + 10 * slope + .5 * (offsets / radius)**2
    if not water.is_empty:
        cost += 12 * contains_xy(water, x, y)
    # Disjoint approach cones fit inside the 45 degree port separation.
    limit = .32 * length * np.minimum(t, 1-t)
    limit[:3] = limit[-3:] = 0
    valid = (abs(offsets) <= limit[:, None]) & (offsets <= inward_limit)
    valid &= ((xy >= lo + 3) & (xy <= hi - 3)).all(axis=-1)
    cost[~valid] = np.inf

    # Minimize the whole path, penalizing abrupt lateral changes between stations.
    rate = (offsets[:, None] - offsets[None, :]) / step
    transition = np.where(abs(rate) <= .65, 3 * rate**2, np.inf)
    prev = []
    for i in range(1, len(t)):
        candidates = cost[i-1, :, None] + transition
        prev.append(candidates.argmin(axis=0))
        cost[i] += candidates.min(axis=0)
    k = int(cost[-1].argmin())
    if not np.isfinite(cost[-1, k]):
        raise ValueError("no feasible contour route within site bounds")
    shift = np.zeros_like(t)
    for i in range(spans, 0, -1):
        shift[i] = offsets[k]
        k = prev[i-1][k]
    for _ in range(2):
        shift[3:-3] = (shift[2:-4] + 2 * shift[3:-3] + shift[4:-2]) / 4
    ctrl = base + shift[:, None] * n
    ctrl[0], ctrl[-1] = a, b
    return [tuple(p) for p in ctrl.tolist()]


def _spline(edge):
    """Match the swept road sampling and weld shared endpoints to exact graph XY."""
    if len(edge.control_points) == 2:
        return LineString(edge.control_points)
    curve = catmull_rom_chain(edge.control_points, step_m=1.5)
    curve[0], curve[-1] = edge.control_points[0], edge.control_points[-1]
    return LineString(curve)


def _edge_angle(a: HybridEdge, b: HybridEdge, node_id: str) -> float:
    def ray(edge: HybridEdge) -> np.ndarray:
        pts = np.asarray(edge.control_points, dtype=float)
        if edge.u == node_id:
            v = pts[1] - pts[0]
        else:
            v = pts[-2] - pts[-1]
        n = float(np.linalg.norm(v))
        return v / max(n, 1e-12)

    va, vb = ray(a), ray(b)
    dot = float(np.clip(np.dot(va, vb), -1.0, 1.0))
    return math.degrees(math.acos(dot))


def _extract_parcels(site, graph, regions, topo, split_zones) -> list[DistrictParcel]:
    """Polygonize swept centrelines. Zone boundaries never become street frontages."""
    lines = {e.edge_id: _spline(e) for e in graph.edges}
    faces = list(polygonize(list(lines.values())))
    if len(faces) != len(graph.edges) - len(graph.nodes) + 1:
        raise ValueError("road splines failed to enclose all district faces")
    origin = Point(site.main_axis_origin)
    faces.sort(key=lambda p: (p.centroid.distance(origin), p.centroid.x, p.centroid.y))
    result = []
    for i, face in enumerate(faces):
        roads = {key: line for key, line in lines.items() if face.exterior.contains(line)}
        if not roads:
            raise ValueError("district face without a fronting road")
        if split_zones:
            parts = [(zone, p) for zone, region in regions.items()
                     for p in get_parts(face.intersection(region))
                     if isinstance(p, Polygon) and p.area > 1e-6]
            parts.sort(key=lambda item: (item[0].value, -item[1].area, item[1].bounds))
        else:
            zone = max(regions, key=lambda k: regions[k].intersection(face).area)
            parts = [(zone, face)]

        for j, (zone, poly) in enumerate(parts):
            # Prefer actual contact, then the boulevard, then longest frontage.
            # A fully enclosed zone inherits its nearest street on the same face.
            def rank(key):
                line = roads[key]
                contact = poly.exterior.intersection(line).length
                return (contact > 1, -poly.distance(line), key in graph.main_axis_edge_ids, contact)

            owner = max(roads, key=rank)
            center = poly.representative_point()
            frontage = roads[owner]
            coords = np.asarray(frontage.coords)
            distances = np.linalg.norm(np.diff(coords, axis=0), axis=1).cumsum()
            k = min(int(np.searchsorted(distances, frontage.project(center))), len(coords) - 2)
            p0, p1 = coords[k:k+2]
            yaw = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
            result.append(DistrictParcel(
                parcel_id=f"parcel_{i:03d}_{j:03d}_{owner}",
                polygon=list(orient(poly).exterior.coords)[:-1],
                fronting_road_id=owner, on_main_axis=owner in graph.main_axis_edge_ids,
                zone_type=zone, fronting_yaw=yaw, fronting_edge=(p0, p1),
                road_keepout=[list(r.coords)[:-1] for r in poly.interiors],
                elevation_m=topo.eval_scalar(center.x, center.y) if topo is not None else 0.,
                buildable=zone in (ZoneType.CORE_ORDERED, ZoneType.TERRACED_SLOPE),
                area_m2=poly.area,
            ))
    return result


def validate_hybrid_graph(graph: HybridGraph, *, min_edge_m: float = 45.0,
                          min_angle_deg: float = 45.0) -> dict[str, object]:
    """Validate graph invariants and raise ``ValueError`` on a hard violation."""
    nodes = {n.node_id: n for n in graph.nodes}
    if not nodes or not graph.edges:
        raise ValueError("hybrid graph must contain nodes and edges")
    adj = {n: set() for n in nodes}
    lines = []
    for edge in graph.edges:
        line = LineString(edge.control_points)
        if not line.is_simple or (edge.control_points[0], edge.control_points[-1]) != (nodes[edge.u].xy, nodes[edge.v].xy):
            raise ValueError(f"invalid control points for {edge.edge_id}")
        if line.length + 1e-7 < min_edge_m or not math.isclose(edge.length_m, line.length):
            raise ValueError(f"edge {edge.edge_id} is shorter than {min_edge_m} m")
        lines.append(line)
        adj[edge.u].add(edge.v)
        adj[edge.v].add(edge.u)
    seen = set()
    stack = [next(iter(nodes))]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(adj[cur] - seen)
    if seen != set(nodes):
        raise ValueError("hybrid graph is disconnected")
    if any(len(nbs) < 2 for nbs in adj.values()):
        raise ValueError("hybrid graph contains a degree-one dead end")
    # A simple MultiLineString only permits intersections at shared endpoints.
    if not MultiLineString(lines).is_simple or len(set(n.xy for n in graph.nodes)) != len(graph.nodes):
        raise ValueError("hybrid graph has crossing edges or coincident junctions")
    if not MultiLineString([_spline(e) for e in graph.edges]).is_simple:
        raise ValueError("hybrid graph has crossing Catmull-Rom splines")
    angles: list[float] = []
    for node_id in adj:
        inc = [e for e in graph.edges if e.u == node_id or e.v == node_id]
        for i, a in enumerate(inc):
            for b in inc[i + 1:]:
                angle = _edge_angle(a, b, node_id)
                angles.append(angle)
                if angle + 1e-6 < min_angle_deg:
                    raise ValueError(f"junction {node_id} has angle {angle:.3f} deg")
    for edge in graph.edges:
        if any(h in ("pothole", "washboard") for h in edge.hazards):
            if edge.road_class not in ("terraced_lane", "narrow_alley"):
                raise ValueError(f"rough hazard on ordered road {edge.edge_id}")
    return {
        "connected": True,
        "planar": True,
        "min_edge_m": min(e.length_m for e in graph.edges),
        "min_junction_angle_deg": min(angles) if angles else 180.0,
        "degree_min": min(len(v) for v in adj.values()),
    }


def build_hybrid_graph(site_plan: SitePlan, topo: TopographyField | None = None,
                       seed: int = 0, *, min_edge_m: float = 45.0,
                       curve_strength: float = 1.0, split_zones: bool = False) -> HybridGraph:
    """Fit a main-axis grid and a terrain-following loop to the site bounds.

    By default parcels are exact unsplit spline faces. With split_zones=True
    intersect each face with L1 regions before placing buildings or vegetation.
    Parcel IDs encode source face, part and road ID. fronting_edge records the
    actual source road sample pair, including for landlocked parts.
    """
    if min_edge_m < 45:
        raise ValueError("minimum edge length must be at least 45 m")
    lo, hi = np.asarray(site_plan.bounds_min), np.asarray(site_plan.bounds_max)
    yaw = site_plan.main_axis_yaw
    c, s = math.cos(yaw), math.sin(yaw)
    # Fit the *rotated* footprint, allowing for perimeter deflection. Keep
    # the planned axis origin wherever possible on strongly off-centre sites.
    half = float(min(hi - lo)) / 2
    projection = abs(c) + abs(s)
    margin = max(0.7 * half, 2.1 * min_edge_m * projection)
    if margin > half:
        raise ValueError("site too small for minimum junction spacing")
    origin = np.clip(site_plan.main_axis_origin, lo + margin, hi - margin)
    frame = _Frame(origin, np.array([c, s]), np.array([-s, c]))
    outer = float(np.minimum(hi - origin, origin - lo).min()) / (projection + 0.12)
    area = sum(z.area_m2 for z in site_plan.zones_of(ZoneType.CORE_ORDERED))
    core = max(min_edge_m, min(0.40 * math.sqrt(area), outer - min_edge_m / math.sqrt(2)))
    # The planned plateau area controls the number of blocks. An even number
    # of transverse blocks reserves a street exactly on the planned axis.
    nx = max(2, round(2 * core / max(90, 1.5 * min_edge_m)))
    ny = max(2, 2 * round(core / max(90, 1.5 * min_edge_m)))
    points = {f"c_{i}_{j}": frame.to_world(x, y)
              for i, x in enumerate(np.linspace(-core, core, nx + 1))
              for j, y in enumerate(np.linspace(-core, core, ny + 1))}
    ring = ["r_sw", "r_se", "r_ne", "r_nw"]
    corners = ["c_0_0", f"c_{nx}_0", f"c_{nx}_{ny}", f"c_0_{ny}"]
    for name, u in zip(ring, corners):
        p = origin + (np.asarray(points[u]) - origin) * outer / core
        points[name] = tuple(p.tolist())

    entries = {min((f"c_0_{ny//2}", f"c_{nx}_{ny//2}"),
                   key=lambda k: math.dist(points[k], a[:2])) for a in site_plan.entrance_anchors}
    regions = _regions(site_plan)

    def zone_at(xy):
        return next((z for z, region in regions.items() if region.covers(Point(xy))), ZoneType.TERRACED_SLOPE)

    nodes = [HybridNode(node_id=k, xy=xy, zone_type=zone_at(xy),
                        kind="entry" if k in entries else "port" if k in corners else "junction")
             for k, xy in points.items()]
    edges: list[HybridEdge] = []
    rng = random.Random(_stable_int(seed, site_plan.site_id))

    def add(u: str, v: str, role: str, hazard: str | None = None):
        a, b = points[u], points[v]
        ctrl = [a, b]
        if role not in ("boulevard", "core_street"):
            ctrl = _terrain_curve(a, b, topo, curve_strength * rng.uniform(0.8, 1.2),
                                  lo, hi, regions[ZoneType.WATERFRONT], .50 * (outer - core))
        edges.append(HybridEdge(edge_id=f"hy_{len(edges):03d}", u=u, v=v,
                                control_points=ctrl, road_class=role, length_m=LineString(ctrl).length,
                                fronting_yaw=math.atan2(b[1] - a[1], b[0] - a[0]),
                                hazards=[hazard] if hazard else []))

    for j in range(ny + 1):
        for i in range(nx):
            u, v = f"c_{i}_{j}", f"c_{i+1}_{j}"
            if j == ny // 2:
                add(u, v, "boulevard", "speed_hump" if {u, v} & entries else None)
            else:
                add(u, v, "core_street")
    for i in range(nx + 1):
        for j in range(ny):
            add(f"c_{i}_{j}", f"c_{i}_{j+1}", "core_street")
    for u, v in zip(ring, ring[1:] + ring[:1]):
        add(u, v, "arterial")

    # Rough patches are confined to uphill approaches and narrow shortcuts.
    links = list(zip(corners, ring))
    if topo is not None:
        links.sort(key=lambda uv: abs(topo.eval_scalar(*points[uv[0]]) - topo.eval_scalar(*points[uv[1]])))
    for i, (u, v) in enumerate(links):
        add(u, v, "narrow_alley" if i < 2 else "terraced_lane",
            {0: "pothole", 3: "washboard"}.get(i))

    graph = HybridGraph(nodes=nodes, edges=edges,
                        main_axis_edge_ids=[e.edge_id for e in edges if e.road_class == "boulevard"])
    validate_hybrid_graph(graph, min_edge_m=min_edge_m)
    graph.parcels = _extract_parcels(site_plan, graph, regions, topo, split_zones)
    return graph
