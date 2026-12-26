from __future__ import annotations

import json
from pathlib import Path

import yaml

from argus.generators.palimpsest_world import generate
from argus.ir.io import content_hash, save_world
from argus.validators import validate_world


ROOT = Path(__file__).parents[1]
BASE_PROXY_HASH = "dda37ee667b6d4c5a549c9ccce158cea6cccac81eeb8030db2f0ec5780daa4fe"


def _config(name):
    return yaml.safe_load((ROOT / "configs" / "generators" / name).read_text("utf-8"))


def test_catalog_ids_are_real_cc0():
    catalog = json.loads((ROOT / "catalog" / "catalog.json").read_text("utf-8"))
    by_id = {a["asset_id"]: a for a in catalog["assets"]}
    required = {
        "polyhaven_fir_sapling", "polyhaven_fir_sapling_medium", "polyhaven_pine_sapling_small",
        "polyhaven_tree_small_02", "polyhaven_shrub_01", "polyhaven_shrub_02", "polyhaven_shrub_03",
        "polyhaven_shrub_04", "polyhaven_grass_medium_01", "polyhaven_grass_bermuda_01",
        "polyhaven_boulder_01", "polyhaven_namaqualand_boulder_06", "polyhaven_rock_07",
        "polyhaven_tree_stump_01", "polyhaven_tree_stump_02", "polyhaven_street_lamp_01",
        "polyhaven_street_lamp_02", "polyhaven_concrete_road_barrier", "polyhaven_concrete_road_barrier_02",
        "polyhaven_fire_hydrant", "polyhaven_wooden_picnic_table", "polyhaven_outdoor_table_chair_set_01",
        "polyhaven_barrel_02", "polyhaven_asphalt_01", "polyhaven_brushed_concrete_03",
        "polyhaven_brick_wall_001", "polyhaven_aerial_mud_1", "polyhaven_autumn_road",
    }
    assert required <= by_id.keys()
    assert all(by_id[aid].get("license_tier") == "cc0" for aid in required)


def test_catalog_mode_upgrades_real_assets_and_validates(tmp_path):
    cfg = _config("river_valley_town_800m_ue.yaml")
    world, attachments, provenance = generate(cfg, 42, "river_valley_town_800m_ue")
    out = tmp_path / "world"
    save_world(world, out, attachments, provenance)
    asset_nodes = [n for n in world.nodes if getattr(n.geometry, "kind", None) == "asset"]
    assert len(asset_nodes) >= 500
    catalog = json.loads((ROOT / "catalog" / "catalog.json").read_text("utf-8"))
    by_id = {a["asset_id"]: a for a in catalog["assets"]}
    assert all(by_id[r.asset_id].get("license_tier") == "cc0" for r in world.assets)
    assert world.environment and world.environment.hdri_asset_id == "polyhaven_autumn_road"
    assert any(m.pbr_asset_id == "polyhaven_asphalt_01" for m in world.materials)
    assert not [f for f in validate_world(world, out) if f.severity == "error"]


def test_proxy_mode_hash_is_unchanged():
    cfg = _config("river_valley_town_800m.yaml")
    world, _, _ = generate(cfg, 42, "river_valley_town_800m")
    assert content_hash(world) == BASE_PROXY_HASH
