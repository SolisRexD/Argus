"""Focused tests for the engine-free causal L4 vignette placer."""
import math

import pytest
from shapely.geometry import box
from shapely.ops import unary_union

from argus.ir.core import GeneratorInfo, Meta, WorldSpec
from argus.ir.geometry import node_footprint, node_z_range
from argus.ontology import default_ontology
from argus.pcg.causal_types import HybridEdge, HybridGraph, HybridNode, VignetteAnchor, ZoneType
from argus.pcg.vignettes import check_clearance, generate_vignettes


def _graph():
    nodes = [HybridNode(node_id="a", xy=(0, 0), zone_type=ZoneType.CORE_ORDERED),
             HybridNode(node_id="b", xy=(80, 0), zone_type=ZoneType.CORE_ORDERED),
             HybridNode(node_id="c", xy=(0, 70), zone_type=ZoneType.TERRACED_SLOPE),
             HybridNode(node_id="d", xy=(70, 70), zone_type=ZoneType.WILD_RIDGE)]
    edges = [HybridEdge(edge_id="main", u="a", v="b", control_points=[(0, 0), (80, 0)],
                        road_class="boulevard", length_m=80),
             HybridEdge(edge_id="lane", u="c", v="d", control_points=[(0, 70), (70, 70)],
                        road_class="narrow_alley", length_m=70)]
    return HybridGraph(nodes=nodes, edges=edges)


def _anchors():
    return [VignetteAnchor(anchor_id=f"p{i}", kind="parking_bay", t=(8+i*2.7, 16, 7),
                           yaw=math.pi/2, footprint_m=(5.2, 2.6), parent_ref="lot",
                           zone_type=ZoneType.CORE_ORDERED) for i in range(10)] + [
        VignetteAnchor(anchor_id="eco", kind="ecology_cluster", t=(30, 45, 0), yaw=.2,
                       zone_type=ZoneType.WILD_RIDGE),
        VignetteAnchor(anchor_id="plaza", kind="plaza_edge", t=(20, 5, 9), yaw=-math.pi/2,
                       footprint_m=(2, 1), parent_ref="court", zone_type=ZoneType.CORE_ORDERED)]


def _world(result):
    meta = Meta(id="v", name="v", generator=GeneratorInfo(name="v", seed=1, version="1", params_hash="v"))
    return WorldSpec(meta=meta, ontology=default_ontology(), nodes=result.nodes, assets=result.assets)


def _yaw(node):
    w, _, _, z = node.transform.r_quat
    return 2*math.atan2(z, w)


def test_deterministic_proxy_and_ordered_orientation():
    a = generate_vignettes(_graph(), _anchors(), seed=12)
    b = generate_vignettes(_graph(), _anchors(), seed=12)
    assert a == b and not a.assets
    lamps = [n for n in a.nodes if "street_lamp" in n.tags and n.transform.t[1] > 0]
    assert [n.transform.t[0] for n in lamps] == pytest.approx([16, 40, 64])
    assert all(_yaw(n) == pytest.approx(-math.pi/2) for n in lamps)
    assert a.metrics["municipal"] > 0


def test_roadwork_secondary_only_and_clearance():
    result = generate_vignettes(_graph(), seed=4)
    assert result.metrics["roadwork_clusters"] == 1
    work = [n for n in result.nodes if "roadwork" in n.tags]
    assert len(work) == 5 and all("roadwork_lane" in n.tags for n in work)
    assert sum("cone" in n.tags for n in work) == 3
    assert {n.semantic.cls for n in work} == {"obstacle", "prop", "traffic_sign"}
    world = _world(result)
    fps = [node_footprint(world, n) for n in world.nodes]
    for i, p in enumerate(fps):
        assert all(p.buffer(.08).disjoint(q) for q in fps[i+1:])
    # A narrow obstruction through each possible work zone blocks just one
    # member. Neither that member nor any orphan sibling may be published.
    blockers = unary_union([box(x-.1, 60, x+.1, 80) for x in (22.5, 36.5, 43.5)])
    blocked = generate_vignettes(_graph(), seed=4, hardscape=blockers)
    assert blocked.metrics["roadwork_clusters"] == 0
    assert not any("roadwork" in n.tags for n in blocked.nodes)
    assert not blocked.anchors


def test_parking_occupancy_and_yaw_bound():
    result = generate_vignettes(_graph(), _anchors(), seed=3)
    cars = [n for n in result.nodes if "parked" in n.tags]
    assert result.metrics["parking_total"] == 10
    assert 6 <= len(cars) == result.metrics["parking_occupied"] <= 8
    deviations = [math.degrees(_yaw(n)-math.pi/2) for n in cars]
    assert 0 < max(map(abs, deviations)) <= 3
    assert len(set(deviations)) > 1


def test_ecology_is_clustered_and_clearance_helper():
    result = generate_vignettes(_graph(), _anchors(), seed=9)
    eco = [n for n in result.nodes if "ecology" in n.tags]
    assert {"big_tree", "mid_tree", "shrub", "rock"} <= {tag for n in eco for tag in n.tags}
    assert len({(round(n.transform.t[0], 2), round(n.transform.t[1], 2)) for n in eco}) > 3
    assert not check_clearance(box(0, 0, 1, 1), [box(1, 0, 2, 1)], min_clearance_m=.01)


@pytest.mark.parametrize("suffix", ["gltf", "glb"])
def test_catalog_mode_keeps_cc0_boundary(suffix):
    good = dict(asset_id="good_lamp", license="CC0", license_tier="cc0", confidence="high",
                semantic_class="lamp", dimensions_m=[.32, .24, 5], mesh_rel_path=f"lamp.{suffix}")
    catalog = {"assets": [dict(good, asset_id="gpl", license_tier="gpl_isolated"),
                          dict(good, asset_id="bad", mesh_rel_path="lamp.fbx"),
                          dict(good, asset_id="missing", mesh_rel_path=None),
                          dict(good, asset_id="zero", dimensions_m=[0, .1, 4]), good]}
    result = generate_vignettes(_graph(), seed=1, asset_mode="catalog", catalog=catalog,
                                terrain=lambda x, y: .25*x-y)
    assert [a.asset_id for a in result.assets] == ["good_lamp"]
    ref = result.assets[0]
    assert ref.fallback.size == (.32, .24, 5)
    world = _world(result)
    lamps = [n for n in result.nodes if "street_lamp" in n.tags]
    assert lamps
    for node in lamps:
        assert node.geometry.kind == "asset" and node.geometry.asset_id == ref.asset_id
        assert node.transform.s == (.5,)*3
        x, y, _ = node.transform.t
        assert node_z_range(world, node)[0] == pytest.approx(.25*x-y)
        assert node_footprint(world, node).area == pytest.approx(.16*.12)


def test_swept_keepout_hardscape_anchor_heights_and_terrain():
    roads = unary_union([box(-10, -5.6, 100, 5.6), box(-10, 66, 100, 74), box(35, 60, 45, 80)])
    lot, court = box(6, 13, 34, 19), box(18, 8, 22, 11)
    hardscape = unary_union([lot, court, box(39, -12, 42, -4)])
    anchors = _anchors()
    anchors[-1].t = (20, 9, 9)
    anchors.append(anchors[-1].model_copy(update=dict(anchor_id="blocked", t=(1, 5, 9))))
    def terrain(x, y):
        return .02*x - .12*y + 1

    result = generate_vignettes(_graph(), anchors, seed=2, terrain=terrain, road_keepout=roads,
                                hardscape=hardscape, instance_base=83)
    world = _world(result)
    assert [n.semantic.instance_id for n in world.nodes] == list(range(84, 84+len(world.nodes)))
    assert result.metrics["parking_occupied"] >= 6
    assert result.metrics["roadwork_clusters"] == result.metrics["ecology_clusters"] == 1
    assert [n.id for n in world.nodes if "plaza_bench" in n.tags] == ["bench_plaza"]
    for node in world.nodes:
        fp = node_footprint(world, node)
        assert roads.disjoint(fp)
        if "parked" in node.tags:
            assert lot.covers(fp)
            ground = 7
        elif "plaza_bench" in node.tags:
            assert court.covers(fp)
            ground = 9
        else:
            assert hardscape.disjoint(fp)
            ground = terrain(*node.transform.t[:2])
        assert node_z_range(world, node)[0] == pytest.approx(ground)
