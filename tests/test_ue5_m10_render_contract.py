import json
from pathlib import Path


def test_ue5_uv_contract_is_metre_based_and_splat_material_is_present():
    source = Path("src/argus/adapters/ue5/build_ue_scene.py").read_text("utf-8")
    assert "SAMPLERTYPE_LINEAR_COLOR" in source
    assert "build_terrain_splat_material" in source
    assert "* 100.0, 1.0" not in source


def test_m10_manifest_carries_splatmap_contract_and_obj_budget():
    manifest = json.loads(Path("build/river_valley_town_800m_m10/ue5/ue_manifest.json").read_text("utf-8"))
    assert manifest["terrain_splatmap"]["channels"] == [
        "meadow_grass", "forest_floor", "wet_bank_pebble", "steep_rock"
    ]
    assert len(list(Path("build/river_valley_town_800m_m10/ue5/meshes").glob("*.obj"))) <= 80
