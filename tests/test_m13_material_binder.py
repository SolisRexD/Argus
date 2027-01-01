from argus.catalog.material_binder import MaterialBinder
from argus.ir.core import Material
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def catalog():
    return {"assets": [
        {"asset_id": "a_asphalt", "category": "texture_pbr", "license_tier": "cc0", "visual_style": "photoreal",
         "semantic_hint": "road asphalt", "material_profile": {"surface_role": "road_asphalt", "physical_tile_size_m": 3.0, "channels": {"ao": "ao"}}},
        {"asset_id": "b_asphalt", "category": "texture_pbr", "license_tier": "cc0", "visual_style": "photoreal",
         "semantic_hint": "road asphalt worn", "material_profile": {"surface_role": "road_asphalt", "physical_tile_size_m": 2.5}},
        {"asset_id": "wall", "category": "texture_pbr", "license_tier": "cc0", "visual_style": "photoreal",
         "tags": ["brick", "wall"], "material_profile": {"surface_role": "wall_brick", "physical_tile_size_m": 1.2}},
        {"asset_id": "gpl", "category": "texture_pbr", "license_tier": "gpl", "visual_style": "photoreal",
         "semantic_hint": "road asphalt", "material_profile": {"surface_role": "road_asphalt", "physical_tile_size_m": 9}},
    ]}


def test_material_binder_is_deterministic_and_cc0_only():
    a = MaterialBinder(catalog(), material_seed=7).bind("road_asphalt")
    b = MaterialBinder(catalog(), material_seed=7).bind("road_asphalt")
    assert a == b and a.asset_id in {"a_asphalt", "b_asphalt"}
    assert a.physical_tile_size_m > 0


def test_material_seed_changes_only_material_binding():
    xs = {MaterialBinder(catalog(), material_seed=i).bind("road_asphalt").asset_id for i in range(12)}
    assert xs == {"a_asphalt", "b_asphalt"}
    assert all("gpl" not in x for x in xs)


def test_apply_transmits_tile_and_channels():
    mat = Material(id="road")
    binding = MaterialBinder(catalog(), material_seed=2).apply(mat, "road_asphalt", wetness=.8)
    assert binding and mat.pbr_asset_id == binding.asset_id
    assert mat.uv_scale_m == (binding.physical_tile_size_m, binding.physical_tile_size_m)
    assert mat.textures.get("ao") == "ao"
    assert binding.wetness == .8


def test_tile_size_list_and_slot_seed_are_supported():
    data = catalog()
    data["assets"][0]["material_profile"]["physical_tile_size_m"] = [2.0, 1.5]
    binder = MaterialBinder(data, material_seed=3)
    binding = binder.bind("road_asphalt", slot_id="sidewalk_a")
    assert binding and binding.physical_tile_size_m == (2.0, 1.5)
    other = binder.bind("road_asphalt", slot_id="sidewalk_b")
    assert other and binding.slot_id != other.slot_id


def test_catalog_mode_uses_material_roles_without_pool_length_cycles():
    source = (ROOT / "src/argus/pcg/palimpsest_assets.py").read_text(encoding="utf-8")
    assert "polyhaven_" not in source
    assert "% len(" not in source
    assert "MaterialBinder" in source
