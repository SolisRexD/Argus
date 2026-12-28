from pathlib import Path


SOURCE = Path("src/argus/adapters/ue5/build_ue_scene.py")


def test_terrain_splat_uses_four_real_pbr_groups_and_world_uv():
    source = SOURCE.read_text("utf-8")
    assert "M_ArgusTerrainSplat" in source
    # The four-layer loop instantiates 3 samples per layer at runtime.
    assert source.count("MaterialExpressionTextureSample") >= 8
    for asset_id in (
        "polyhaven_leafy_grass",
        "polyhaven_brown_mud_leaves_01",
        "polyhaven_clay_floor_001",
        "polyhaven_brown_mud_rocks_01",
    ):
        assert asset_id in source
    assert "AbsoluteWorldPosition" in source
    assert "MaterialExpressionComponentMask" not in source
    assert "SAMPLERTYPE_NORMAL" in source
    assert "SAMPLERTYPE_COLOR" in source
    assert "SAMPLERTYPE_LINEAR_COLOR" in source
    assert "SamplerSourceMode.SSM_WRAP_WORLD_GROUP_SETTINGS" in source
    terrain = source.split("def build_terrain_splat_material():", 1)[1].split("def apply_truth", 1)[0]
    assert "MaterialExpressionConstant3Vector" not in terrain
    for sample in ("weights", "base_node", "normal_node", "rough_node"):
        assert f"_shared_sampler({sample})" in terrain
    assert 'MEL.connect_material_expressions(weights, channel, weighted, "B")' in terrain
    assert 'tex.set_editor_property("srgb", True)' in source
    assert "MaterialExpressionConstant3Vector" in source  # tint only, never the terrain source


def test_basic_shape_uv_contract_is_world_space_and_water_has_two_normals():
    source = SOURCE.read_text("utf-8")
    assert "def _world_uv" in source
    assert "centimetres = max(float(tile_m) * 100.0" in source
    assert "normal_candidates[:2]" in source
    assert "M_ArgusWater" in source
    assert "shallow" in source and "deep" in source

