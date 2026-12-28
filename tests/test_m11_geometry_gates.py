"""M11 inspects the rendered OBJ surfaces and the final transformed crowns."""
import numpy as np
import pytest
from shapely.geometry import box
from shapely.strtree import STRtree

from argus.ir.core import (AssetGeom, AssetRef, GeneratorInfo, Meta, Node, PrimitiveGeom,
                           Semantic, Transform, WorldSpec)
from argus.ir.extensions import Junction, RoadNetwork
from argus.ontology import default_ontology
from argus.pcg.palimpsest_assets import _fit_plant
from argus.pcg.road_assembly import RoadScene
from argus.pcg.spline_road import build_flat_polygon_mesh, sweep_road_ribbon
from argus.qa.foundation import (gate_junction_gapless, gate_vegetation_building_clearance,
                                 run_foundation_gates)


def _world(nodes, **extensions):
    return WorldSpec(
        meta=Meta(id="m11-test", name="m11-test", generator=GeneratorInfo(
            name="test", version="1", seed=1, params_hash="x")),
        ontology=default_ontology(), nodes=nodes, extensions=extensions)


def _junction_world(folder, fault=""):
    scene = RoadScene()
    junctions = []
    for name, x in (("a", -4.), ("b", 4.)):
        p = [(x-2., -2.), (x+2., -2.), (x+2., 2.), (x-2., 2.)]
        verts, tris = build_flat_polygon_mesh(p, 0., constrained=True)
        if name == "a" and fault == "apron_hole":
            tris = tris[1:]
        scene.add_mesh_node("road_junc_"+name, verts, tris, "road", "asphalt", fp_pts=p)
        junctions.append(Junction(id="J_"+name, kind="straight", polygon=p))
    pts = np.array([[-2., 0., 0.], [0., 0., 0.], [2., 0., 0.]])
    verts, tris, fp, _ = sweep_road_ribbon(pts, np.ones(3), taper_crown=True)
    # Corrupt only the real OBJ, preserving cached footprints and bounds.
    if fault == "corner":
        verts[0, 0] += .002
    if fault == "middle":
        verts[4, 0] += .005
    if fault == "step":
        verts[8, 2] += .01
    if fault == "missing_triangle":
        tris = tris[1:]
    scene.add_mesh_node("road_ab", verts, tris, "road", "asphalt", fp_pts=fp)
    (folder / "attachments").mkdir()
    for path, contents in scene.attachments.items():
        (folder / path).write_text(contents, "utf8")
    return _world(scene.nodes,
                  palimpsest={"graph": {"edges": [{"edge_id": "ab", "u": "a", "v": "b"}]}},
                  road_network=RoadNetwork(lanes=[], junctions=junctions).model_dump())


def test_full_asphalt_mouth_joins_apron_in_xyz(tmp_path):
    findings, stats = gate_junction_gapless(_junction_world(tmp_path), tmp_path)
    assert not any(f.severity == "error" for f in findings)
    assert stats["arms"] == 2 and stats["endpoint_checks"] == 18
    assert stats["max_gap_m"] == stats["max_z_step_m"] == stats["max_uncovered_width_m"] == 0.


@pytest.mark.parametrize("fault", ["corner", "middle", "step", "apron_hole", "missing_triangle"])
def test_bad_obj_fails_despite_gapless_cached_footprint(tmp_path, fault):
    findings, stats = gate_junction_gapless(_junction_world(tmp_path, fault), tmp_path)
    assert any(f.severity == "error" for f in findings)
    assert stats["failures"] > 0


@pytest.mark.parametrize("kind,tag", [("building", "building_body"), ("prop", "awning"),
                                       ("fence", "garden_wall"), ("sidewalk", "plaza"), ("road", "street")])
def test_vegetation_clearance_catches_crown_and_trunk(tmp_path, kind, tag):
    obstacle = Node(id="wall", transform=Transform(t=(0., 0., 1.)),
                    geometry=PrimitiveGeom(shape="box", size=(4., 4., 2.)),
                    semantic=Semantic(cls=kind, instance_id=1), tags=[tag])
    tree = Node(id="tree", transform=Transform(t=(5., 0., 2.)),
                geometry=PrimitiveGeom(shape="box", size=(2., 2., 4.)),
                semantic=Semantic(cls="tree", instance_id=2, attributes={"xy": (5., 0.)}))
    world = _world([obstacle, tree])
    for x, errors in ((5., 0), (2.7, 1), (1.5, 1)):
        tree.transform.t = (x, 0., 2.)
        findings, stats = gate_vegetation_building_clearance(world, tmp_path)
        assert sum(f.severity == "error" for f in findings) == stats["violations"] == errors


def test_verge_search_shrinks_uniformly_or_skips_tight_slot():
    scene = RoadScene()
    scene.terrain_z = lambda x, y: 1.
    scene.edge_geoms = {"ab": (np.asarray([[-10., 0., 0.], [10., 0., 0.]]), None)}
    ref = AssetRef(asset_id="tree", dimensions_m=(4., 4., 8.),
                   fallback=PrimitiveGeom(shape="box", size=(4., 4., 8.)))
    tree = Node(id="tree", geometry=AssetGeom(asset_id="tree"),
                semantic=Semantic(cls="tree", instance_id=1, attributes={
                    "xy": (0., 3.1), "edge_id": "ab", "station_m": 10., "setback_m": .6}),
                tags=["vegetation", "street_tree"])
    lane = box(-10., -2.5, 10., 2.5)
    assert _fit_plant(scene, tree, ref, STRtree([lane, box(-10., 6., 10., 20.)]))
    x, y, z = tree.transform.t
    scale = tree.transform.s[0]
    assert tree.transform.s == (scale,) * 3 and scale < 1.
    assert 2.5 < y - 2*scale and y + 2*scale < 6.
    assert z - 4*scale == pytest.approx(.90)
    assert not _fit_plant(scene, tree, ref, STRtree([lane, box(-10., 4., 10., 20.)]))


def test_m11_gates_do_not_run_for_historical_worlds(tmp_path):
    _, metrics = run_foundation_gates(_junction_world(tmp_path), tmp_path)
    assert not {"gate_junction_gapless", "gate_vegetation_building_clearance"} & metrics.keys()
