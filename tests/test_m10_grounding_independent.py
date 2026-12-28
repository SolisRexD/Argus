from argus.ir.core import AssetGeom, AssetRef, GeneratorInfo, MeshGeom, Meta, Node, PrimitiveGeom, Semantic, Transform, WorldSpec
from argus.ontology import default_ontology
from argus.qa.foundation import gate_grounding
from argus.pcg.palimpsest_assets import _append_detail_node, _asset_allowed, upgrade_ecology_assets
from shapely.geometry import Point, Polygon


def _world(nodes, assets):
    return WorldSpec(
        meta=Meta(id="grounding", name="grounding", generator=GeneratorInfo(
            name="test", version="1", seed=1, params_hash="x")),
        ontology=default_ontology(), nodes=nodes, assets=assets,
    )


def test_grounding_gate_recomputes_bottom_when_attrs_are_forged(tmp_path):
    road = Node(id="road", transform=Transform(t=(0, 0, 0.1)),
                geometry=PrimitiveGeom(shape="box", size=(10, 10, 0.2)),
                semantic=Semantic(cls="road", instance_id=1))
    ref = AssetRef(asset_id="lamp", dimensions_m=(1, 1, 2),
                   fallback=PrimitiveGeom(shape="box", size=(1, 1, 2)))
    # The real bottom is 0.5 m above the road.  Forged historical attrs must
    # not be trusted by the gate.
    lamp = Node(id="lamp", transform=Transform(t=(0, 0, 1.7)),
                geometry=AssetGeom(asset_id="lamp"),
                semantic=Semantic(cls="prop", instance_id=2,
                                  attributes={"support_z": 0.2,
                                              "bottom_z": 0.2,
                                              "grounding_error_m": 0.0,
                                              "grounding_mode": "pivot_at_bottom"}))
    findings, metrics = gate_grounding(_world([road, lamp], [ref]), tmp_path)
    assert any(f.severity == "error" for f in findings)
    assert metrics["worst_positive_error_m"] > 0.4


def test_grounding_gate_accepts_centered_asset_on_surface(tmp_path):
    road = Node(id="road", transform=Transform(t=(0, 0, 0.1)),
                geometry=PrimitiveGeom(shape="box", size=(10, 10, 0.2)),
                semantic=Semantic(cls="road", instance_id=1))
    ref = AssetRef(asset_id="lamp", dimensions_m=(1, 1, 2),
                   fallback=PrimitiveGeom(shape="box", size=(1, 1, 2)))
    lamp = Node(id="lamp", transform=Transform(t=(0, 0, 1.2)),
                geometry=AssetGeom(asset_id="lamp"),
                semantic=Semantic(cls="prop", instance_id=2))
    findings, metrics = gate_grounding(_world([road, lamp], [ref]), tmp_path)
    assert not any(f.severity == "error" for f in findings)
    assert metrics["worst_positive_error_m"] <= 0.06


def test_grounding_uses_mesh_triangle_support_instead_of_mesh_max_z(tmp_path):
    (tmp_path / "water.obj").write_text(
        "v 0 0 0\nv 10 0 0\nv 0 10 10\nf 1 2 3\n", encoding="utf-8")
    water = Node(id="water", transform=Transform(),
                 geometry=MeshGeom(file="water.obj", bounds_min=(0, 0, 0),
                                   bounds_max=(10, 10, 10),
                                   footprint=[(0, 0), (10, 0), (0, 10)]),
                 semantic=Semantic(cls="prop", instance_id=1), tags=["water"])
    ref = AssetRef(asset_id="pier", dimensions_m=(1, 1, 2),
                   fallback=PrimitiveGeom(shape="box", size=(1, 1, 2)))
    # At (1,1) the triangle's interpolated support is z=1.0.  The asset bottom
    # is exactly there even though the triangle's global max z is 10.
    pier = Node(id="pier", transform=Transform(t=(1, 1, 2.0)),
                geometry=AssetGeom(asset_id="pier"),
                semantic=Semantic(cls="prop", instance_id=2))
    findings, metrics = gate_grounding(_world([water, pier], [ref]), tmp_path)
    assert not any(f.severity == "error" for f in findings)
    assert metrics["worst_positive_error_m"] <= 0.06


def test_waterfront_detail_anchors_to_bank_footprint():
    """AABB centres of curved water ribbons may lie on dry land."""
    water = Node(id="water", transform=Transform(),
                 geometry=MeshGeom(file="water.obj", bounds_min=(-10, -10, 1.0),
                                   bounds_max=(10, 10, 1.2),
                                   footprint=[(-10, -1), (10, -1), (10, 1), (-10, 1)]),
                 semantic=Semantic(cls="prop", instance_id=1), tags=["water"])
    ref = AssetRef(asset_id="pier", dimensions_m=(3, 19, 7.5),
                   fallback=PrimitiveGeom(shape="box", size=(3, 19, 7.5)))
    world = _world([water], [ref])
    node = _append_detail_node(world, water, ref, "pier", 2,
                               ["waterfront", "catalog_asset"], (0.0, 3.0, 0.0), 3.0, "water")
    footprint = Polygon(water.geometry.footprint)
    point = Point(node.transform.t[0], node.transform.t[1])
    assert footprint.covers(point)
    assert point.distance(footprint.boundary) < 1.0


def test_live_vegetation_pool_excludes_deadwood_roots_flowers_and_lowpoly():
    for aid in ("polyhaven_dead_tree_trunk", "polyhaven_pine_roots", "polyhaven_tree_stump_01",
                "polyhaven_dandelion_01", "polyhaven_fern_02", "stylized_lowpoly_tree"):
        assert not _asset_allowed({"asset_id": aid, "category": "vegetation_3d",
                                   "pcg": {"role": "vegetation", "vegetation_form": "mature_tree",
                                           "environment": {"domain": "outdoor_land"}}}, "vegetation")
