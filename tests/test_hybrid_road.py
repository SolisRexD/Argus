from __future__ import annotations

import math

import numpy as np
import pytest
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.ops import unary_union

from argus.pcg.causal_types import SitePlan, SiteProfile, SiteZone, ZoneType
from argus.pcg.hybrid_road import build_hybrid_graph, validate_hybrid_graph
from argus.pcg.site_planner import plan_site
from argus.pcg.spline_road import TerrainFeature, TopographyField, catmull_rom_chain


def _site() -> SitePlan:
    return SitePlan(
        site_id="hybrid_test",
        extent_m=360.0,
        bounds_min=(-180.0, -180.0),
        bounds_max=(180.0, 180.0),
        main_axis_origin=(0.0, 0.0),
        main_axis_yaw=math.radians(12.0),
        entrance_anchors=[(-160.0, -160.0, 0.0), (160.0, 160.0, 0.0)],
        zones=[
            SiteZone(zone_id="core", zone_type=ZoneType.CORE_ORDERED,
                     polygon=[(-80.0, -80.0), (80.0, -80.0), (80.0, 80.0), (-80.0, 80.0)],
                     area_m2=25600.0, mean_slope=0.01, elevation_m=0.0),
            SiteZone(zone_id="ridge", zone_type=ZoneType.WILD_RIDGE,
                     polygon=[(-180.0, -180.0), (180.0, -180.0), (180.0, 180.0), (-180.0, 180.0)],
                     area_m2=129600.0, mean_slope=0.2, elevation_m=2.0),
        ],
    )


def test_hybrid_graph_is_deterministic_and_planar():
    topo = TopographyField(seed=11, base_amp=2.0, wavelength_m=180.0,
                           features=[TerrainFeature("ridge", 15.0, -20.0, 3.0, 80.0)])
    a = build_hybrid_graph(_site(), topo, seed=7)
    b = build_hybrid_graph(_site(), topo, seed=7)
    assert a.model_dump(mode="json") == b.model_dump(mode="json")
    report = validate_hybrid_graph(a)
    assert report["connected"] and report["planar"]
    assert report["min_edge_m"] >= 45.0
    assert report["min_junction_angle_deg"] >= 45.0 - 1e-5
    assert report["degree_min"] >= 2


def test_hybrid_road_classes_hazards_and_parcels():
    graph = build_hybrid_graph(_site(), TopographyField(seed=5), seed=3)
    assert {e.road_class for e in graph.edges} == {
        "boulevard", "core_street", "arterial", "terraced_lane", "narrow_alley"
    }
    assert graph.main_axis_edge_ids
    assert any(e.hazards == ["speed_hump"] for e in graph.edges if e.road_class == "boulevard")
    for edge in graph.edges:
        if any(h in ("pothole", "washboard") for h in edge.hazards):
            assert edge.road_class in {"terraced_lane", "narrow_alley"}
    assert len(graph.parcels) == len(graph.edges) - len(graph.nodes) + 1
    assert all(Polygon(p.polygon).exterior.is_ccw for p in graph.parcels)
    assert {h for e in graph.edges for h in e.hazards} == {"speed_hump", "pothole", "washboard"}
    assert all(p.area_m2 > 0 and len(p.polygon) >= 3 for p in graph.parcels)
    assert all(-math.pi <= p.fronting_yaw <= math.pi for p in graph.parcels)


def test_outer_edges_follow_topography_without_crossing():
    topo = TopographyField(seed=99, base_amp=4.0, wavelength_m=120.0,
                           slope_xy=(0.02, -0.01))
    graph = build_hybrid_graph(_site(), topo, seed=19)
    outer = [e for e in graph.edges if e.road_class == "arterial"]
    assert outer and all(len(e.control_points) > 7 for e in outer)
    deviations = []
    for edge in outer:
        a, left, left2, *interior, right2, right, b = edge.control_points
        chord = LineString([a, b])
        assert all(chord.distance(Point(p)) < 1e-9 for p in (left, left2, right2, right))
        deviations.append([chord.distance(Point(p)) for p in interior])
    assert any(sum(d > 1 for d in offsets) >= 3 for offsets in deviations)
    curves = []
    for edge in graph.edges:
        curve = catmull_rom_chain(edge.control_points)
        # Polynomial evaluation can shift a shared endpoint by a few ulps.
        for i in (0, -1):
            assert math.dist(curve[i], edge.control_points[i]) < 1e-10
            curve[i] = edge.control_points[i]
        curves.append(curve)
    assert MultiLineString(curves).is_simple
    assert validate_hybrid_graph(graph)["min_junction_angle_deg"] >= 45.0 - 1e-9


def test_spline_overshoot_is_rejected_even_when_control_lines_are_planar():
    site = _site()
    site.main_axis_yaw = 0
    graph = build_hybrid_graph(site)
    edge = next(e for e in graph.edges if e.road_class == "boulevard")
    # Two controls just below the next parallel street. Catmull-Rom's
    # tangent at the first one points beyond that street before turning.
    start, end = edge.control_points
    y = min(n.xy[1] for n in graph.nodes if n.xy[1] > 0) - 1
    edge.control_points = [start, (start[0]+8, 0), (start[0]+20, y),
                           (end[0]-20, y), (end[0]-8, 0), end]
    edge.length_m = LineString(edge.control_points).length
    assert MultiLineString([e.control_points for e in graph.edges]).is_simple
    with pytest.raises(ValueError, match="crossing Catmull-Rom"):
        validate_hybrid_graph(graph)


@pytest.mark.parametrize("seed,extent,core", [(0, 600, .22), (1, 700, .30), (2, 800, .42)])
def test_contour_cost_and_true_zone_frontages(seed, extent, core):
    topo = TopographyField(seed, base_amp=2, wavelength_m=175, features=[
        TerrainFeature("basin", .29*extent, .05*extent, -12, 65, 55),
        TerrainFeature("hill", -.25*extent, -.15*extent, 17, 60, 65),
    ])
    site = plan_site(topo, SiteProfile(extent_m=extent, grid_resolution_m=5,
                                       core_fraction=core, lake_fraction=.08))
    graph = build_hybrid_graph(site, topo, seed=seed, split_zones=True)
    actual, baseline = [], []
    sources = {}
    for edge in graph.edges:
        points = np.array(edge.control_points)
        curve = catmull_rom_chain(edge.control_points) if len(points) > 2 else points
        curve[0], curve[-1] = points[0], points[-1]
        sources[edge.edge_id] = LineString(curve)
        if edge.road_class != "arterial":
            continue
        straight = np.linspace(points[0], points[-1], len(points))
        z = topo.eval(*points.T)
        target = np.linspace(z[0], z[-1], len(points))
        actual.extend(abs(z - target))
        baseline.extend(abs(topo.eval(*straight.T) - target))
    assert np.mean(actual) < np.mean(baseline)
    assert MultiLineString(list(sources.values())).is_simple
    assert {p.zone_type for p in graph.parcels if p.area_m2 > 500} == set(ZoneType)
    regions = {kind: unary_union([Polygon(z.polygon) for z in site.zones_of(kind)]) for kind in ZoneType}
    for p in graph.parcels:
        geometry = Polygon(p.polygon, holes=p.road_keepout)
        assert geometry.difference(regions[p.zone_type]).area < 1e-6
        assert geometry.area == pytest.approx(p.area_m2)
        owner = p.parcel_id.split("_", 3)[-1]
        assert sources[owner].covers(LineString(p.fronting_edge))
        (x0, y0), (x1, y1) = p.fronting_edge
        assert math.atan2(y1-y0, x1-x0) == pytest.approx(p.fronting_yaw)
    raw = build_hybrid_graph(site, topo, seed=seed)
    assert raw.edges == graph.edges
    assert sum(p.area_m2 for p in raw.parcels) == pytest.approx(sum(p.area_m2 for p in graph.parcels))
