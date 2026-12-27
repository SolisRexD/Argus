from __future__ import annotations

import json
from pathlib import Path

import yaml

from argus.assets import _import_catalog_index, import_artlibrary
from argus.generators.palimpsest_world import generate


ROOT = Path(__file__).parents[1]


def test_importer_accepts_merged_envelope_and_string_files(tmp_path):
    root = tmp_path / "library"
    (root / "_catalog").mkdir(parents=True)
    payload = {
        "schema_version": "artlibrary_catalog/2.0",
        "catalog": {"entries": [{
            "id": "demo_tree", "path": "vegetation/demo_tree", "primary": "tree.glb",
            "asset_type": "vegetation_3d", "license": "CC0", "tags": "tree",
            "files": ["tree.glb"], "dimensions": {"x": 2, "y": 2, "z": 5},
        }]},
    }
    index = root / "_catalog" / "CATALOG_INDEX_MERGED.json"
    index.write_text(json.dumps(payload), encoding="utf-8")
    result = import_artlibrary(root, tmp_path / "catalog.json")
    assert result["source_index"] == "CATALOG_INDEX_MERGED.json"
    assert result["assets"][0]["asset_id"] == "demo_tree"
    assert result["assets"][0]["license_tier"] == "cc0"
    assert result["assets"][0]["dimensions_m"] == [2, 2, 5]


def test_importer_falls_back_when_merged_index_is_still_empty(tmp_path):
    root = tmp_path / "library"
    (root / "_catalog").mkdir(parents=True)
    (root / "_catalog" / "CATALOG_INDEX_MERGED.json").write_text(json.dumps({"assets": []}))
    (root / "_catalog" / "CATALOG_INDEX.json").write_text(json.dumps({"assets": [{
        "asset_id": "legacy", "relative_path": "models/legacy", "primary_file": "legacy.glb",
        "license": "CC0", "license_tier": "cc0", "files": [],
    }]}))
    result = import_artlibrary(root, tmp_path / "catalog.json")
    assert result["source_index"] == "CATALOG_INDEX.json"
    assert result["assets"][0]["asset_id"] == "legacy"


def test_dynamic_catalog_consumes_all_five_cc0_categories(tmp_path):
    config = yaml.safe_load((ROOT / "configs/generators/river_valley_town_800m_ue.yaml").read_text())
    world, _, _ = generate(config, 42, "m9_dynamic_town")
    source = json.loads((ROOT / "catalog/catalog.json").read_text())
    by_id = {a["asset_id"]: a for a in source["assets"]}
    used = {a.asset_id for a in world.assets}
    categories = {by_id[aid]["category"] for aid in used}
    assert {"model_3d", "vegetation_3d", "texture_pbr", "decal", "hdri"} <= categories
    assert len(used) >= 60
    assert not [aid for aid in used if by_id[aid].get("license_tier") != "cc0"]
    assert any("decal" in n.tags for n in world.nodes)
    assert any("facade_attachment" in n.tags for n in world.nodes)
    assert any("waterfront" in n.tags for n in world.nodes)


def test_two_catalog_worlds_have_deterministic_broad_rotation():
    town_cfg = yaml.safe_load((ROOT / "configs/generators/river_valley_town_800m_ue.yaml").read_text())
    campus_cfg = yaml.safe_load((ROOT / "configs/generators/palimpsest_campus_800m_ue.yaml").read_text())
    town, _, _ = generate(town_cfg, 42, "m9_town")
    campus, _, _ = generate(campus_cfg, 43, "m9_campus")
    town_ids = {a.asset_id for a in town.assets}
    campus_ids = {a.asset_id for a in campus.assets}
    assert len(town_ids | campus_ids) >= 60
    assert town_ids != campus_ids
