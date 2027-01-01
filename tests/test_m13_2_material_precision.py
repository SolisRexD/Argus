"""M13.2 contracts for exact outdoor PBR roles and weather propagation."""
from pathlib import Path

from argus.assets import load_catalog
from argus.catalog.material_binder import MaterialBinder
from argus.generators.palimpsest_world import generate
from argus.adapters.ue5 import UE5Adapter


ROOT = Path(__file__).resolve().parents[1]
DENY = ("indoor_", "fabric", "wallpaper", "gravel", "denim")


def test_declared_surface_role_is_exact_and_never_substring_matched():
    data = {"assets": [
        {"asset_id": "polyhaven_denim_fabric", "category": "texture_pbr",
         "license_tier": "cc0", "visual_style": "photoreal",
         "material_profile": {"surface_role": "denim_fabric"}},
        {"asset_id": "polyhaven_asphalt_01", "category": "texture_pbr",
         "license_tier": "cc0", "visual_style": "photoreal",
         "material_profile": {"surface_role": "road_asphalt"}},
    ]}
    binding = MaterialBinder(data, 1301).bind("road_asphalt", slot_id="road")
    assert binding and binding.asset_id == "polyhaven_asphalt_01"
    assert MaterialBinder(data, 1301).bind("roof_tile", slot_id="roof") is None


def test_real_catalog_m13_world_has_no_outdoor_pbr_holes_or_cross_class_pollution():
    catalog = load_catalog(ROOT / "catalog/catalog.json")
    binder = MaterialBinder(catalog, 1301, "daylight_dry")
    for role in ("road_asphalt", "sidewalk_paver", "curb_stone", "wall_plaster",
                 "wall_brick", "wall_concrete", "roof_tile", "roof_flat", "grass",
                 "metal_painted", "metal_rusted", "metal_corrugated", "wood_weathered"):
        binding = binder.bind(role, slot_id=role)
        assert binding is not None, role
        assert binding.asset_id.startswith("polyhaven_")
        assert not any(word in binding.asset_id.lower() for word in DENY), (role, binding.asset_id)

    world, _, _ = generate({
        "theme": "town", "extent_m": 800, "river_width_m": 18, "relief_m": 36,
        "tributaries": 1, "lake": False, "asset_mode": "catalog",
        "catalog_path": str(ROOT / "catalog/catalog.json"), "m10": True, "m11": True,
        "m13": True, "material_seed": 1301, "weather_preset": "daylight_dry",
        "m13_lumen": True, "capture_normal": True,
    }, 1301, "m13_2_material_contract")
    mats = {m.id: m for m in world.materials}
    for mid in ("sidewalk", "curb", "facade_plinth"):
        assert mats[mid].pbr_asset_id, mid
    for mat in world.materials:
        if mat.pbr_asset_id:
            assert not any(word in mat.pbr_asset_id.lower() for word in DENY), (mat.id, mat.pbr_asset_id)


def test_m13_weather_contract_is_root_level_and_distinguishes_dry_wet():
    class W:
        extensions = {"m13": {"weather_preset": "daylight_dry", "m13_lumen": True}}
    dry = UE5Adapter._m13_weather_contract(W())
    W.extensions = {"m13": {"weather_preset": "overcast_wet", "m13_lumen": True}}
    wet = UE5Adapter._m13_weather_contract(W())
    assert dry["wetness"] == 0.0 and wet["wetness"] == 0.78
    assert dry["weather"]["cloud_coverage"] < wet["weather"]["cloud_coverage"]
    assert dry["weather"]["sun_intensity"] > wet["weather"]["sun_intensity"]
