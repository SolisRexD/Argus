import math
from itertools import combinations

import pytest
from shapely.geometry import Point, Polygon, box

from argus.ir.core import GeneratorInfo, Meta, WorldSpec
from argus.ir.geometry import node_footprint, node_z_range
from argus.ontology import default_ontology
from argus.pcg.causal_types import DistrictParcel, ZoneType
from argus.pcg.layout import _rect_fp
from argus.pcg.site_grammar import GrammarConfig, SiteGrammar, generate_site_grammar


def _parcel(pid, zone, x=0, yaw=0, keepout=(), buildable=True):
    poly = box(x, 0, x+48, 40)
    return DistrictParcel(parcel_id=pid, polygon=list(poly.exterior.coords)[:-1],
                          zone_type=zone, fronting_yaw=yaw, buildable=buildable,
                          fronting_edge=((x, 0), (x+48, 0)) if not yaw else None,
                          road_keepout=keepout, elevation_m=2, area_m2=poly.area)


def _world(result):
    info = GeneratorInfo(name="test", version="1", seed=1, params_hash="test")
    return WorldSpec(meta=Meta(id="test", name="test", generator=info),
                     ontology=default_ontology(), nodes=result.nodes)


def test_all_modes_hardscape_first_and_entry_access():
    parcels = [_parcel("a", ZoneType.WILD_RIDGE), _parcel("b", ZoneType.CORE_ORDERED, 50),
               _parcel("c", ZoneType.CORE_ORDERED, 100), _parcel("d", ZoneType.TERRACED_SLOPE, 150),
               _parcel("e", ZoneType.WATERFRONT, 200)]
    result = SiteGrammar(seed=8).generate(parcels, instance_base=70)
    assert set(result.provenance["modes"].values()) == {
        "plaza_landmark", "courtyard_quad", "terraced_cluster", "park_woodland"}
    world = _world(result)
    assert result.nodes[:len(result.hardscape_nodes)] == result.hardscape_nodes
    assert [n.semantic.instance_id for n in result.nodes] == list(range(71, 71+len(result.nodes)))
    tags = {tag for n in result.nodes for tag in n.tags}
    assert {"plaza", "parking", "courtyard", "courtyard_green", "setback", "parapet_x0"} <= tags
    assert all(n.semantic.attributes["parcel_id"] not in {"a", "e"} for n in result.building_nodes)
    entries = {a.parent_ref: a for a in result.anchors if a.kind == "building_entry"}
    assert set(entries) == {n.id for n in result.building_nodes}
    for n in result.building_nodes:
        pad = world.node(n.semantic.attributes["support_id"])
        assert node_footprint(world, pad).covers(node_footprint(world, n))
        assert not node_footprint(world, n).intersects(Point(entries[n.id].t[:2]))
        assert entries[n.id].t[2] == pytest.approx(node_z_range(world, pad)[1])
    for a, b in combinations(result.building_nodes, 2):
        assert node_footprint(world, a).disjoint(node_footprint(world, b))


def test_rotated_frontage_respects_inner_and_outer_keepouts():
    hole = box(20, 17, 25, 21)
    road = box(-10, 0, 50, 4)
    parcel = _parcel("aligned", ZoneType.CORE_ORDERED, yaw=.44,
                     keepout=[list(hole.exterior.coords)[:-1]])
    result = generate_site_grammar([parcel], seed=4, road_keepout=road)
    world = _world(result)
    assert result.building_nodes
    for node in result.nodes:
        fp = node_footprint(world, node)
        assert fp.distance(road) >= 2 and fp.distance(hole) >= 2
        assert Polygon(parcel.polygon).buffer(-2).covers(fp)
        q = node.transform.r_quat
        assert 2 * math.atan2(q[3], q[0]) == pytest.approx(parcel.fronting_yaw)


def test_parking_anchors_fit_actual_slots_with_jitter():
    parcel = _parcel("lot", ZoneType.CORE_ORDERED)
    parcel.fronting_edge = ((48, 40), (0, 40))
    result = generate_site_grammar([parcel])
    world = _world(result)
    bays = [a for a in result.anchors if a.kind == "parking_bay"]
    assert len(bays) >= 5
    for a in bays:
        pad = world.node(a.parent_ref)
        assert "parking" in pad.tags and a.t[1] > 20
        for deg in (-3, 3):
            car = _rect_fp(*a.t[:2], a.yaw + math.radians(deg), 4.5, 1.9, .08)
            assert node_footprint(world, pad).covers(car)


def test_waterfront_is_dry_at_anchors_and_no_build_override():
    parcels = [_parcel("lake", ZoneType.WATERFRONT),
               _parcel("wild", ZoneType.CORE_ORDERED, 50, buildable=False)]
    result = generate_site_grammar(parcels, mode="plaza_landmark")
    world = _world(result)
    assert not result.building_nodes
    water = next(n for n in result.nodes if "water" in n.tags)
    walk = next(n for n in result.nodes if "waterfront" in n.tags and n != water)
    lake = node_footprint(world, water)
    assert lake.intersection(node_footprint(world, walk)).area == pytest.approx(0)
    assert any(a.kind == "slope_woodland" and a.zone_type == ZoneType.WATERFRONT for a in result.anchors)
    assert all(not lake.contains(Point(a.t[:2])) for a in result.anchors)


def test_terrain_deep_foundation_and_determinism():
    def terrain(x, y):
        return .25*x + .07*y

    parcels = [_parcel("slope", ZoneType.TERRACED_SLOPE), _parcel("park", ZoneType.WILD_RIDGE, 50)]
    grammar = SiteGrammar(seed=19, terrain=terrain, config=GrammarConfig(foundation_depth_m=2))
    result = grammar.generate(parcels)
    assert result == grammar.generate(parcels[::-1])
    world = _world(result)
    assert len(result.building_nodes) >= 2
    for n in result.building_nodes:
        bottom, roof = node_z_range(world, n)
        pad = world.node(n.semantic.attributes["support_id"])
        heights = [terrain(x, y) for x, y in node_footprint(world, pad).exterior.coords]
        assert bottom == pytest.approx(min(heights)-2)
        assert node_z_range(world, pad)[1] > max(heights)
        assert roof > max(heights) + 5
