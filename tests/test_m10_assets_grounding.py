from pathlib import Path
import json
from argus.assets import import_artlibrary
from argus.ir.core import AssetRef, Node, Semantic, Transform, AssetGeom, PrimitiveGeom
from argus.pcg import palimpsest_assets as pa


def test_import_merged_index_preserves_pcg(tmp_path):
    root = tmp_path / "lib"
    (root / "_catalog").mkdir(parents=True)
    payload = {"assets": [{"asset_id": "tree", "relative_path": "vegetation/tree",
                           "category": "vegetation_3d", "license": "CC0",
                           "license_tier": "cc0", "primary_file": "tree.glb",
                           "files": [], "pcg": {"role": "vegetation", "height_m": 9.5,
                           "attachment": {"mode": "ground_stand"},
                           "environment": {"surface_class": ["outdoor_ground"]}}}]}
    (root / "_catalog" / "MERGED_CATALOG_INDEX.json").write_text(json.dumps(payload), encoding="utf-8")
    out = import_artlibrary(root, tmp_path / "catalog.json")
    assert out["assets"][0]["pcg"]["role"] == "vegetation"
    assert out["assets"][0]["pcg"]["height_m"] == 9.5


def test_outdoor_filter_rejects_cross_domain_assets():
    assert not pa._asset_allowed({"asset_id": "polyhaven_ocean_buoy", "semantic_class": "vehicle",
                                  "pcg": {"role": "waterfront_structure"}}, "land")
    assert not pa._asset_allowed({"asset_id": "polyhaven_dutch_ship_large_01", "semantic_class": "vehicle",
                                  "pcg": {"role": "ground_prop"}}, "waterfront")
    assert not pa._asset_allowed({"asset_id": "polyhaven_potted_plant_01", "category": "vegetation_3d",
                                  "pcg": {"role": "vegetation"}}, "vegetation")
    assert pa._asset_allowed({"asset_id": "polyhaven_modular_wooden_pier", "semantic_class": "structure",
                              "pcg": {"role": "waterfront_structure", "environment": {"surface_class": ["water_edge"]}}}, "waterfront")


def test_ground_asset_node_places_scaled_bbox_on_support():
    ref = AssetRef(asset_id="demo", dimensions_m=(2.0, 2.0, 4.0), pivot_offset=(0, 0, 0),
                   fallback=PrimitiveGeom(shape="box", size=(2.0, 2.0, 4.0)))
    node = Node(id="n", geometry=AssetGeom(asset_id="demo"), transform=Transform(t=(1, 2, 40), s=(2, 2, 2)),
                semantic=Semantic(cls="prop", instance_id=1))
    err = pa.ground_asset_node(node, ref, support_z=12.0, embed_m=0.10)
    bottom = node.transform.t[2] - ref.dimensions_m[2] * node.transform.s[2] / 2
    assert abs(bottom - 11.9) < 1e-9
    assert abs(err + 0.1) < 1e-9
    assert node.semantic.attributes["grounding_mode"] == "pivot_at_bottom"
