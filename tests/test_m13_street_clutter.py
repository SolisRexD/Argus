"""M13 opt-in stochastic streetscape details stay deterministic and bounded."""
import math

from shapely.geometry import box
from shapely.ops import unary_union

from argus.ir.core import GeneratorInfo, Meta, WorldSpec
from argus.ir.geometry import node_footprint
from argus.ontology import default_ontology
from argus.pcg.causal_types import HybridEdge, HybridGraph, HybridNode, VignetteAnchor, ZoneType
from argus.pcg.vignettes import VignetteConfig, generate_vignettes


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
    return [VignetteAnchor(anchor_id="eco", kind="ecology_cluster", t=(30, 45, 0), yaw=.2,
                           zone_type=ZoneType.WILD_RIDGE),
            VignetteAnchor(anchor_id="plaza", kind="plaza_edge", t=(20, 5, 9), yaw=-math.pi/2,
                           footprint_m=(2, 1), parent_ref="court", zone_type=ZoneType.CORE_ORDERED)]


def _world(result):
    meta = Meta(id="m13", name="m13", generator=GeneratorInfo(name="m13", seed=1,
                                                                  version="1", params_hash="m13"))
    return WorldSpec(meta=meta, ontology=default_ontology(), nodes=result.nodes, assets=result.assets)


def test_stochastic_clutter_is_seeded_and_has_long_tail():
    cfg = VignetteConfig(stochastic_clutter=True, clutter_density=.9, road_decal_rate=1.)
    a = generate_vignettes(_graph(), _anchors(), seed=19, config=cfg)
    b = generate_vignettes(_graph(), _anchors(), seed=19, config=cfg)
    assert a == b
    assert a.metrics["clutter_clusters"] > 0
    assert a.metrics["clutter_nodes"] > 0
    assert a.metrics["road_decals"] > 0
    assert a.provenance["clutter_sampling"] == "neyman_scott_rayleigh"
    assert all("stochastic_clutter" in n.tags for n in a.nodes if "road_decal" in n.tags)


def test_stochastic_physical_children_use_clearance_and_decals_are_noncolliding():
    roads = unary_union([box(-10, -5.6, 100, 5.6), box(-10, 66, 100, 74)])
    cfg = VignetteConfig(stochastic_clutter=True, clutter_density=1., road_decal_rate=1.)
    result = generate_vignettes(_graph(), _anchors(), seed=23, config=cfg, road_keepout=roads,
                                terrain=lambda x, y: .02*x - .01*y)
    world = _world(result)
    physical = [n for n in world.nodes if "decal" not in n.tags]
    fps = [node_footprint(world, n) for n in physical]
    assert all(roads.disjoint(fp) for fp in fps)
    decals = [n for n in world.nodes if "decal" in n.tags]
    assert decals and all(n.physics.collision == "none" for n in decals)
    assert all(n.semantic.attributes["sampling"] == "inhomogeneous_poisson_thinning"
               for n in decals)


def test_proxy_default_provenance_has_no_stochastic_details():
    result = generate_vignettes(_graph(), _anchors(), seed=23)
    assert not result.metrics["clutter_nodes"] and not result.metrics["road_decals"]
    assert result.provenance["stochastic_clutter"] is False
