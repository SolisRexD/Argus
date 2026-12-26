import math

import pytest
from shapely.ops import unary_union

from shapely.geometry import Point, Polygon

from argus.pcg.causal_types import SiteProfile, ZoneType
from argus.pcg.site_planner import plan_site
from argus.pcg.spline_road import TerrainFeature, TopographyField


def _profile() -> SiteProfile:
    return SiteProfile(
        site_id="planner_test",
        extent_m=120.0,
        grid_resolution_m=3.0,
        core_slope_max=0.10,
        waterfront_slope_max=0.20,
        terraced_slope_max=0.45,
        lake_fraction=0.10,
        core_fraction=0.28,
        entrance_count=4,
    )


def _topography() -> TopographyField:
    return TopographyField(
        seed=17,
        base_amp=0.8,
        wavelength_m=180.0,
        slope_xy=(0.012, 0.004),
        features=[
            TerrainFeature("basin", -25.0, -18.0, -5.0, 22.0, 16.0),
            TerrainFeature("ridge", 30.0, 28.0, 4.0, 24.0, 18.0, 0.3),
        ],
    )


def test_site_plan_is_deterministic_and_has_four_zones():
    first = plan_site(_topography(), _profile(), seed=1234)
    second = plan_site(_topography(), _profile(), seed=1234)
    assert first.model_dump() == second.model_dump()
    assert {zone.zone_type for zone in first.zones} == set(ZoneType)
    assert len(first.entrance_anchors) == 4
    assert first.lake_basins


def test_zone_polygons_are_valid_and_inside_site_bounds():
    plan = plan_site(_topography(), _profile(), seed=9)
    xmin, ymin = plan.bounds_min
    xmax, ymax = plan.bounds_max
    bounds = Polygon([(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)])
    for zone in plan.zones:
        polygon = Polygon(zone.polygon)
        assert polygon.is_valid and polygon.area > 0.0
        assert bounds.covers(polygon)
        assert polygon.exterior.is_ccw and zone.area_m2 == polygon.area
    assert sum(zone.area_m2 for zone in plan.zones) == pytest.approx(bounds.area)
    assert unary_union([Polygon(z.polygon) for z in plan.zones]).equals(bounds)
    for x, y, _ in plan.entrance_anchors:
        assert math.isclose(x, xmin, abs_tol=1e-6) or math.isclose(x, xmax, abs_tol=1e-6) \
            or math.isclose(y, ymin, abs_tol=1e-6) or math.isclose(y, ymax, abs_tol=1e-6)


def test_basin_and_core_are_terrain_driven():
    plan = plan_site(_topography(), _profile())
    waterfront = plan.zones_of(ZoneType.WATERFRONT)[0]
    core = plan.zones_of(ZoneType.CORE_ORDERED)[0]
    assert waterfront.elevation_m < core.elevation_m
    assert core.mean_slope <= 0.30
    assert plan.provenance["planner"] == "site_planner.grid_v1"


def test_axis_origin_lies_in_core_and_points_toward_basin():
    plan = plan_site(_topography(), _profile(), seed=44)
    core = unary_union([Polygon(z.polygon) for z in plan.zones_of(ZoneType.CORE_ORDERED)])
    assert core.covers(Point(plan.main_axis_origin))
    basin = Polygon(plan.lake_basins[0])
    dx = basin.centroid.x - plan.main_axis_origin[0]
    dy = basin.centroid.y - plan.main_axis_origin[1]
    if math.hypot(dx, dy) > 6.0:
        dot = math.cos(plan.main_axis_yaw) * dx + math.sin(plan.main_axis_yaw) * dy
        assert dot > 0.0



def test_flow_accumulates_into_sink_without_wrapping_edges():
    import numpy as np
    from argus.pcg.site_planner import _catchment

    y, x = np.mgrid[-3:4, -3:4]
    assert _catchment(x*x + y*y)[3, 3] == 49
    assert np.all(_catchment(np.ones((4, 4))) == 1)
