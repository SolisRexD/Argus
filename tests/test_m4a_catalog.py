import json
from argus.assets import import_artlibrary, validate_catalog
from argus.catalog.binder import Binder, SemanticSlot


def _entry(aid, category, tier, confidence="medium"):
    rel = f"{category}/{aid}"
    return {"asset_id": aid, "category": category, "relative_path": rel, "license": "CC0 1.0" if tier == "cc0" else "GPL",
            "license_tier": tier, "primary_file": "a.gltf" if category == "model_3d" else "a.hdr",
            "files": [{"path": "a.gltf" if category == "model_3d" else "a.hdr", "size": 2, "sha256": None}],
            "concept_id": "test", "semantic_class": "vegetation", "open_vocab": ["tree"], "dimensions_m_xyz": [1, 1, 2],
            "pivot_offset_m_xyz": [0, 0, 0], "support_surfaces": [{"name": "top"}], "sockets": [{"name": "top"}],
            "affordances": {}, "confidence": confidence, "verified_by_human": False, "quality_status": "simulation_tagged"}


def test_total_index_all_categories_and_cc0_isolation(tmp_path):
    root = tmp_path / "lib"
    entries = [_entry(f"a{i}", cat, "gpl_isolated" if i == 4 else "cc0")
               for i, cat in enumerate(("model_3d", "vegetation_3d", "texture_pbr", "hdri", "decal"))]
    for a in entries:
        d = root / a["relative_path"]; d.mkdir(parents=True)
        (d / a["primary_file"]).write_bytes(b"{}")
    (root / "_catalog").mkdir()
    (root / "_catalog" / "CATALOG_INDEX.json").write_text(json.dumps({"assets": entries}), "utf8")
    cat = import_artlibrary(root, tmp_path / "catalog.json")
    assert len(cat["assets"]) == 5 and cat["schema_version"] == "asset_catalog/1.2"
    assert cat["assets"][0]["support_surfaces"] and cat["assets"][0]["sockets"]
    assert all(len(a["files"][0]["sha256"]) == 64 for a in cat["assets"])
    assert validate_catalog(tmp_path / "catalog.json") == []
    import random
    for profile in ("dev", "release"):
        binder = Binder(cat, profile=profile, overrides={"require_verified": False, "min_confidence": "low"})
        bound = [binder.bind(SemanticSlot(slot_id=f"s{i}", semantic_class="vegetation"), random.Random(i)) for i in range(30)]
        assert any(b.kind == "asset" for b in bound)  # CC0 1.0 spelling must not fall back to proxies
        assert all(b.asset_id != "a4" for b in bound if b.kind == "asset")


def test_ir_pbr_environment_defaults():
    from argus.ir.core import Environment, Material
    m = Material(id="m")
    assert m.metallic == 0 and m.uv_scale_m == (1, 1) and m.pbr_asset_id is None
    e = Environment(hdri_asset_id="sky", sun_azimuth_deg=10, sun_elevation_deg=20)
    assert e.sky == (0.5, 0.7, 0.9) and e.hdri_asset_id == "sky"
