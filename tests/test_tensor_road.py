"""M6 R2/R3: test the actual splines, not graph metadata or a schematic."""
from collections import Counter, defaultdict
import math
from itertools import combinations
import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Point, Polygon

from argus.pcg.hydrology import build_hydrology
from argus.pcg.spline_road import catmull_rom_chain, _frame_and_curvature
from argus.pcg.tensor_road import build_tensor_graph, _astar, _rk4


@pytest.fixture(scope="module", params=[
    ("town", 800, 18, 36, .60),
    ("village", 750, 8, 55, .85),
    ("campus", 800, 16, 32, .40),
], ids=["town", "village", "campus"])
def site(request):
    theme, extent, width, relief, threshold = request.param
    cfg = dict(theme=theme, extent_m=extent, river_width_m=width,
               relief_m=relief, lake=theme == "campus", tributaries=1)
    field = build_hydrology(cfg, 42)
    graph = build_tensor_graph(field, cfg, 42)
    assert build_tensor_graph(field, cfg, 42).publish() == graph.publish()
    return field, graph, cfg, threshold


def test_search_and_integrator():
    # A direct valley crossing is shorter, but a ridge should divert the road.
    x, y = np.arange(16.), np.arange(9.)
    z = np.zeros((len(x), len(y)))
    dry = np.ones_like(z, bool)
    penalty = z.copy()
    assert np.all(_astar(x, y, z, dry, penalty, 4, 4) == 4)
    z[7:9, 2:7] = 2
    detour = _astar(x, y, z, dry, penalty, 4, 4)
    assert max(abs(detour-4)) >= 3
    dry[10] = False
    with pytest.raises(ValueError, match="unreachable"):
        _astar(x, y, z, dry, penalty, 4, 4)
    assert _rk4(lambda x, y: y, 0., 1., .1) == pytest.approx(math.exp(.1), abs=1e-7)


def test_planarity_and_hierarchy(site):
    field, g, cfg, threshold = site
    assert len(g.gateways) == 4
    assert all(p in g.nodes.values() for p in g.gateways)
    assert sum(cfg["extent_m"]/2-max(map(abs, p)) < 45 for p in g.gateways) >= 3
    assert math.hypot(*g.core) > 35
    assert g.core in g.nodes.values()
    assert len(g.blocks) == len(g.edges)-len(g.nodes)+1 >= 8
    assert all(Polygon(p).is_valid for p in g.blocks.values())
    assert {"astar", "ford", "major", "minor"} <= {e.source for e in g.edges}
    assert any(e.road_class == "boulevard" for e in g.edges)
    total = curved = 0.
    lines, rays, adj = {}, defaultdict(list), defaultdict(set)
    alpine = []
    for e in g.edges:
        path = catmull_rom_chain(e.control_pts)
        path[0], path[-1] = e.control_pts[0], e.control_pts[-1]
        lines[e.edge_id] = line = LineString(path)
        chord = LineString([path[0], path[-1]])
        assert chord.length >= 38 and line.is_simple
        assert (e.control_pts[0], e.control_pts[-1]) == (g.nodes[e.u], g.nodes[e.v])
        assert e.u not in adj[e.v]
        adj[e.u].add(e.v)
        adj[e.v].add(e.u)
        for node, samples in ((e.u, path), (e.v, path[::-1])):
            angles = [math.atan2(*(p-samples[0])[::-1]) for p in (samples[-1], samples[1])]
            for pair in rays[node]:
                assert all(abs(math.remainder(a-b, math.tau)) >= math.radians(42)
                           for a, b in zip(angles, pair))
            rays[node].append(angles)
        total += line.length
        if max(shapely.distance(shapely.points(path), chord)) >= .5:
            curved += line.length
        if e.source == "pass_astar":
            assert e.road_class == "narrow_lane"
            alpine.append(path)
            assert max(abs(_frame_and_curvature(path)[-1])) < 1/15
        # Even the outside edges of the swept sidewalks must not fold.
        _, _, normal, _ = _frame_and_curvature(path)
        margin = (e.lane_width_m+e.sidewalk_width_m+e.curb_width_m)*normal
        assert Polygon(np.vstack((path+margin, (path-margin)[::-1]))).is_valid
    if cfg["theme"] == "village":
        trace = np.vstack(alpine)
        assert trace[:, 1].min() < -.30*cfg["extent_m"]
        assert trace[:, 1].max() > .30*cfg["extent_m"]
        assert np.ptp(field.eval(*trace.T)) > 12
    assert curved/total >= threshold
    for a, b in combinations(lines.values(), 2):
        assert a.disjoint(b) or a.touches(b)
    assert min(map(len, adj.values())) >= 2
    seen, pending = set(), [g.edges[0].u]
    while pending:
        key = pending.pop()
        seen.add(key)
        pending.extend(adj[key]-seen)
    assert seen == g.nodes.keys()
    print(cfg["theme"], len(g.nodes), len(lines), len(g.blocks), round(total, 2), round(curved/total, 4),
          round(min(abs(math.degrees(math.remainder(i-j, math.tau)))
                    for angles in rays.values() for a, b in combinations(angles, 2)
                    for i, j in zip(a, b)), 3))


def test_fords_and_damage(site):
    f, g, cfg, _ = site
    spans = {s.edge_id:s for s in g.bridges}
    watercourses = [LineString(r) for r in [f.main, *f.tributaries]]
    crossings, damage = Counter(), Counter()
    dry = []
    for e in g.edges:
        line = LineString(catmull_rom_chain(e.control_pts))
        assert len(e.surface_mods) <= 1
        for mod in e.surface_mods:
            if mod.kind == "speed_hump":
                assert e.road_class == "boulevard"
                continue
            assert e.road_class in ("street", "narrow_lane") and not e.is_bridge
            damage[mod.kind] += 1
            if mod.kind == "pothole":
                assert -.12 <= mod.amplitude_m <= -.08
                assert mod.lat_offset_m == pytest.approx(-.52*e.lane_width_m)
            else:
                assert 2*mod.amplitude_m > .05
        assert (e.edge_id in spans) == e.is_bridge == line.intersects(f.water)
        if not e.is_bridge:
            assert line.distance(f.water) > e.lane_width_m+e.sidewalk_width_m+e.curb_width_m
            dry.append(line)
            continue
        span = spans[e.edge_id]
        centre = Point(span.center)
        assert span.clearance_m >= 1.5 and span.length_m > line.intersection(f.water).length
        assert line.distance(centre) < 1e-5
        course = min(watercourses, key=lambda c:c.distance(centre))
        crossings[course] += 1
        def tangent(curve):
            s = curve.project(centre)
            v = np.subtract(curve.interpolate(s+2).coords[0][:2],
                            curve.interpolate(s-2).coords[0][:2])
            return v/np.linalg.norm(v)
        assert abs(tangent(course) @ tangent(line)) < math.sin(math.radians(6))
    assert all(crossings[r] for r in watercourses)
    assert damage["pothole"] >= 6 and damage["washboard"] >= 2
    assert min(l.distance(f.water) for l in dry) <= 25
    for lake in f.lakes:
        assert 12 <= min(l.distance(Polygon(lake)) for l in dry) <= 20
    print(cfg["theme"], len(spans), damage)
