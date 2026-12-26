"""R5/R6 on synthetic valley terraces, independent of tensor graph generation."""
from collections import defaultdict
from copy import deepcopy
import math

import numpy as np
import pytest
from shapely import STRtree
from shapely.geometry import Point, Polygon, box

from argus.ir.core import WorldSpec
from argus.ir.geometry import lane_polygon, node_footprint
from argus.pcg.causal_types import BiomeGrid, HydrologyField, TensorEdge, TensorGraph
from argus.pcg.ecology_streetscape import populate_ecology
from argus.pcg.road_assembly import sweep_network
from argus.pcg.spline_road import SurfaceModifier


@pytest.fixture(scope="module")
def valley():
    x, y = np.meshgrid(np.arange(-320, 321, 2.), np.arange(-320, 321, 2.))
    d = np.maximum(abs(y)-8, 0)
    z = (.12*np.maximum(d-110, 0) + .19*np.maximum(d-195, 0)
         + .37*np.maximum(d-291, 0))
    grid = BiomeGrid((-320., -320.), 2., z, np.hypot(*np.gradient(z, 2.)), d,
                     np.exp(-d/45), np.ones_like(z))
    field = HydrologyField(grid, [(-320, 0, 0), (320, 0, 0)], 16, box(-320, -8, 320, 8))
    nodes = dict(a=(-155, 40), b=(155, 40), c=(155, 96), d=(-155, 96))
    edges = []
    for u, v, kind in zip("abcd", "bcda", ["street", "arterial", "narrow_lane", "boulevard"]):
        mods = [SurfaceModifier("pothole", .47, 2., -.09, -1.5)] if kind == "narrow_lane" else []
        edges.append(TensorEdge(u+v, u, v, [nodes[u], nodes[v]], road_class=kind, surface_mods=mods,
                                sidewalk_width_m=1.25 if kind == "narrow_lane" else 2.4))
    graph = TensorGraph(nodes, edges, (-90, 72), 0.)
    cfg = dict(max_grade=.08, max_banking_deg=3.5, terrain_margin=20, shoulder_m=11, carve_m=.2)
    scene = sweep_network(nodes, edges, field, cfg, bounds=grid.bounds, refine_relief=True)
    scene.extra_materials = {}
    scene.add_box("square", -40, 70, .6, 23, 19, 1, "sidewalk", tags=["plaza"])
    scene.add_box("house", 75, 160, 22, 18, 26, 24, "building", yaw=.4)
    return scene, field, graph


def _populate(valley, theme="town"):
    source, field, graph = valley
    scene = deepcopy(source)
    populate_ecology(scene, field, graph, [], {"theme": theme}, 42)
    return scene


@pytest.fixture(scope="module")
def town(valley):
    return _populate(valley)


def _tag(scene, tag):
    return [n for n in scene.nodes if tag in n.tags]


def test_habitats_and_forest_geometry(town, valley):
    _, field, _ = valley
    forest = [n for n in _tag(town, "ecology") if "vegetation" in n.tags]
    assert 450 <= len(forest) <= len(_tag(town, "vegetation")) <= 1200
    assert _tag(town, "rock") and not any("rock" in n.tags for n in forest)
    assert _tag(town, "willow") and _tag(town, "mother") and _tag(town, "sapling")
    assert _tag(town, "shrub") and _tag(town, "scree")
    assert all(len(set(n.tags) & {"riparian", "broadleaf", "conifer"}) == 1
               for n in _tag(town, "vegetation"))
    samples = {}
    for biome in ("riparian", "broadleaf", "conifer"):
        xy = np.array([n.semantic.attributes["xy"] for n in forest if biome in n.tags])
        samples[biome] = np.array([field.grid.sample(k, *xy.T)
                                   for k in ("water_dist", "slope", "elevation")])
        assert len(xy) > 50
    assert samples["riparian"][0].max() <= 18 < samples["broadleaf"][0].min()
    assert np.all(samples["conifer"][1:].mean(axis=1) > samples["broadleaf"][1:].mean(axis=1))
    assert samples["conifer"][1].max() <= .65
    assert samples["broadleaf"][1].min() >= .04
    pines = _tag(town, "conifer")
    roots = np.array([n.semantic.attributes["xy"] for n in pines])
    distances = np.linalg.norm(roots[:, None]-roots[None, :], axis=2)
    np.fill_diagonal(distances, np.inf)
    assert distances.min() >= 4.5
    assert np.median(distances.min(axis=1)) < 9  # actual clustered stands
    # Inspect the OBJ, not its labels: three narrowing crown tiers and one apex.
    tree = pines[0]
    obj = town.attachments[tree.geometry.file]
    verts = np.array([line.split()[1:] for line in obj.splitlines() if line.startswith("v ")], float)
    radii = np.linalg.norm(verts[:, :2]-roots[0], axis=1)
    assert radii[13] > radii[25] > radii[37] > .9 and radii[19] < radii[25]
    assert radii[-1] < 1.e-4 and verts[-1, 2] == verts[:, 2].max()
    assert len(verts) < 50


def test_street_furniture_and_work_group(town, valley):
    _, _, graph = valley
    per_side = defaultdict(list)
    junctions = [Point(xy) for xy in graph.nodes.values()]
    crossings = [Polygon(m.polyline) for m in town.markings if m.kind == "crosswalk"]
    for tag, step in [("street_lamp", 30), ("street_tree", 10)]:
        for n in _tag(town, tag):
            a = n.semantic.attributes
            p = Point(a.get("xy", n.transform.t[:2]))
            assert min(p.distance(q) for q in junctions) >= (12 if tag == "street_lamp" else 10)
            assert min(p.distance(q) for q in crossings) >= 5
            assert a["edge_id"] != "cd"
            per_side[tag, a["edge_id"], a["side"]].append(a["station_m"])
        assert np.allclose(np.diff(per_side[tag, "ab", 1]), step)
        assert len(per_side[tag, "ab", 1]) >= 8
    assert _tag(town, "plaza_bench") and _tag(town, "planter") and _tag(town, "bin")
    assert _tag(town, "plaza_tree")
    work = _tag(town, "roadwork")
    assert len(work) == 5 and len(_tag(town, "cone")) == 3
    assert all(n.semantic.attributes["edge_id"] == "cd" for n in work)
    assert all(n.semantic.attributes["hazard"] == "pothole" for n in work)
    world = WorldSpec.model_construct(nodes=town.nodes)
    walks = STRtree([node_footprint(world, world.node(i)) for i in town.sidewalk_ids])
    assert all(not walks.query(node_footprint(world, n), "intersects").size for n in work)
    assert not _tag(_populate(valley, "village"), "street_tree")


def test_parking_is_measurable(town):
    world = WorldSpec.model_construct(nodes=town.nodes)
    parked, pads = _tag(town, "parked"), _tag(town, "parking")
    assert {n.semantic.attributes["size_class"] for n in parked} == {"sedan", "suv", "van"}
    assert len({town.extra_materials[n.material].base_color for n in parked}) == 6
    assert len({n.geometry.size for n in parked}) == 3
    for pad in pads:
        a = pad.semantic.attributes
        cars = [n for n in parked if n.semantic.attributes["parking_id"] == pad.id]
        assert .60 <= len(cars) / a["slots"] <= .80
        for n in cars:
            w, _, _, z = n.transform.r_quat
            dev = math.remainder(2*math.atan2(z, w)-a["bay_yaw"], math.tau)
            assert 0 < abs(math.degrees(dev)) <= 3.5
            assert abs(n.semantic.attributes["longitudinal_m"]) <= .25
            assert node_footprint(world, pad).covers(node_footprint(world, n))


def test_zero_lane_intrusion_and_determinism(town, valley):
    source, field, _ = valley
    world = WorldSpec.model_construct(nodes=town.nodes)
    lanes = STRtree([lane_polygon(lane) for lane in town.lanes.values()])
    building = node_footprint(world, world.node("house"))
    for n in town.nodes[len(source.nodes):]:
        fp = node_footprint(world, n)
        assert not lanes.query(fp, "intersects").size
        assert fp.disjoint(building) and fp.disjoint(field.water)
    assert len({n.id for n in town.nodes}) == len(town.nodes)
    assert [n.semantic.instance_id for n in town.nodes] == list(range(1, len(town.nodes)+1))
    again = _populate(valley)
    assert again.nodes == town.nodes
    assert all(again.attachments[k] == v for k, v in town.attachments.items() if k.endswith(".obj"))
