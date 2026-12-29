"""Exercise the opt-in editor profile without importing UE or spawning an editor."""
import ast
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from argus.ir.core import AssetGeom, Material, Node, PrimitiveGeom, Semantic
from argus.qa.physical_glass import gate_glass_material_physical


@pytest.fixture
def glazing():
    pane = Node(id="pane", tags=["secondary_glass"], material="window_glass",
                geometry=PrimitiveGeom(shape="box", size=(1., .03, 1.)),
                semantic=Semantic(cls="building", instance_id=1, attributes={"building_id": "block"}))
    car = Node(id="car", tags=["photoreal_vehicle"], geometry=AssetGeom(asset_id="sample_car"),
               semantic=Semantic(cls="vehicle", instance_id=2))
    material = Material(id="window_glass", base_color=(.012, .016, .021), roughness=.06, metallic=.12)
    return SimpleNamespace(nodes=[Node(id="block", tags=["building_body"]), pane, car],
                           materials=[material], extensions={"m12a": {"glass_specular": .8}})


def test_physical_glass_checks_actual_bindings(glazing):
    findings, metrics = gate_glass_material_physical(glazing)
    assert findings[0].severity == "info"
    assert metrics["glazed_buildings"] == metrics["vehicle_override_targets"] == 1
    glazing.nodes[1].material = "wall"
    glazing.nodes[2].tags.clear()
    findings, metrics = gate_glass_material_physical(glazing)
    assert findings[0].severity == "error"
    assert metrics["invalid_nodes"] == ["pane", "car"]
    assert metrics["glazed_buildings"] == 0


@pytest.mark.parametrize("override", [
    {"base_color": (.1, .55, .85)}, {"roughness": .081}, {"roughness": .039},
    {"pbr_asset_id": "paint"}, {"metallic": .8}, {"specular": .45},
])
def test_physical_glass_rejects_invalid_finish(glazing, override):
    if "specular" in override:
        glazing.extensions["m12a"]["glass_specular"] = override["specular"]
    else:
        glazing.materials[0] = glazing.materials[0].model_copy(update=override)
    findings, _ = gate_glass_material_physical(glazing)
    assert findings[0].code == "gate_glass_material_physical"
    assert findings[0].severity == "error"


UE = Path(__file__).resolve().parents[1] / "src/argus/adapters/ue5"


def _editor_function(script, name, **bindings):
    path = UE / script
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == name]
    exec(compile(tree, str(path), "exec"), bindings)
    return bindings[name]


class _Properties(dict):
    get_editor_property = dict.__getitem__
    set_editor_property = dict.__setitem__


def test_actual_sun_readback_rejects_fill_or_disabled_shadows():
    ue, actors = Mock(), Mock()
    ue.DirectionalLight = Mock
    sun = Mock()
    sun.light_component = _Properties(
        light_color=Mock(r=255, g=237, b=214), intensity=10., cast_dynamic_shadows=True,
        cast_shadows=True, contact_shadow_length=.035, dynamic_shadow_cascades=4,
        dynamic_shadow_distance_movable_light=30000.)
    sun.get_actor_rotation.return_value.pitch = -30.
    actors.get_all_level_actors.return_value = [sun]
    capture = {"episode_meta": {}}
    fn = _editor_function("capture_ue_episode.py", "_sun_profile", unreal=ue, EAA=actors,
                          P=capture, json=json)
    fn()
    assert capture["episode_meta"]["sun"]["color_rgb"] == [255, 237, 214]
    actors.get_all_level_actors.return_value = [sun, Mock()]
    with pytest.raises(RuntimeError, match="one directional sun"):
        fn()
    actors.get_all_level_actors.return_value = [sun]
    sun.light_component["cast_dynamic_shadows"] = False
    with pytest.raises(RuntimeError, match="Invalid directional light"):
        fn()


def test_hdr_daylight_settings_and_missing_cube():
    ue, assets = Mock(), Mock()
    ue.TextureCube = Mock
    ue.SystemLibrary.get_console_variable_int_value.return_value = 1
    assets.load_asset.return_value.get_path_name.return_value = "/Game/Argus/HDRI/day/sky"
    capture = {"episode_meta": {}}
    fn = _editor_function("capture_ue_episode.py", "_daylight_capture",
                          unreal=ue, EAL=assets, json=json, Path=Path, P=capture,
                          M={"environment": {"sky": {"hdri_asset_id": "day", "hdri_file": "sky.hdr"}}})
    component = _Properties(post_process_settings=_Properties())
    fn(component)
    assets.load_asset.assert_called_once_with("/Game/Argus/HDRI/day/sky")
    pp = component["post_process_settings"]
    assert pp["auto_exposure_method"] == ue.AutoExposureMethod.AEM_MANUAL
    assert pp["override_auto_exposure_bias"] and pp["motion_blur_amount"] == 0
    assert pp["override_film_toe"] and pp["override_film_shoulder"]
    assert pp["dynamic_global_illumination_method"] == ue.DynamicGlobalIlluminationMethod.NONE
    profile = capture["episode_meta"]["daylight"]
    assert profile["ambient_occlusion_intensity"] > 0 and profile["ambient_cubemap_intensity"] > 0
    assets.load_asset.return_value = None
    with pytest.raises(RuntimeError, match="Missing ambient HDRI"):
        fn(component)


def test_shared_foliage_atlas_reuses_lit_and_id_pair():
    ue, assets, edit, new, id_material = (Mock() for _ in range(5))
    assets.does_asset_exist.return_value = False
    texture = edit.get_material_instance_texture_parameter_value.return_value
    texture.get_path_name.return_value = "/Game/Tree/Atlas"
    fn = _editor_function("build_ue_scene.py", "_foliage_slots", unreal=ue, EAL=assets, MEL=edit,
                          M={"m12a": {}}, SURFACES="world", _LEAF_PAIRS={}, _FOLIAGE_SLOTS={},
                          hashlib=hashlib, _new_surface=new, build_instance_material=id_material,
                          _leaf_sample=Mock(), _connect_prop=Mock())
    for key in ("oak1", "oak2"):
        mesh, slot = Mock(), Mock()
        mesh.get_path_name.return_value = key
        mesh.get_editor_property.return_value = [slot]
        slot.get_editor_property.return_value.get_name.return_value = key + "_leaves"
        assert fn(mesh) == {0: new.return_value}
    new.assert_called_once()
    name, folder = new.call_args.args
    id_material.assert_called_once_with(name + "_ID", texture, folder)
    edit.recompile_material.assert_called_once()


def test_vehicle_normal_pass_keeps_mapped_and_transparent_slots_and_restores_on_error(tmp_path):
    payload = json.dumps({"materials": [
        {"name": "car.rubber", "doubleSided": True},
        {"name": "car.lens", "doubleSided": True, "alphaMode": "BLEND"},
        {"name": "car.seat", "doubleSided": True, "normalTexture": {"index": 1}},
        {"name": "car.mask", "doubleSided": True, "alphaMode": "MASK"},
    ]}).encode()
    path = tmp_path / "car.glb"
    path.write_bytes(b"glTF" + bytes(8) + len(payload).to_bytes(4, "little") + b"JSON" + payload)
    original = [SimpleNamespace(get_name=lambda n=n: n) for n in
                ("car_rubber", "car_lens", "car_seat", "car_mask", "M_window_glass")]
    working = original.copy()
    component = SimpleNamespace(get_material=working.__getitem__, set_material=working.__setitem__,
                                get_num_materials=lambda: len(working))
    actors = Mock()
    actors.get_all_level_actors.return_value = [
        SimpleNamespace(tags=["argus_semantic_class:vehicle"], static_mesh_component=component),
        SimpleNamespace(tags=["argus_semantic_class:vegetation"]),
    ]
    find = _editor_function("capture_ue_episode.py", "_vehicle_normal_slots", unreal=Mock(), EAA=actors,
                            M={"vehicle_files": {"car": path.name}}, ROOT=tmp_path, json=json)
    slots = find()
    assert slots == [(component, 0, original[0], original[-1])]

    def fail(_):
        assert working == [original[-1], *original[1:]]
        raise RuntimeError("no render target")

    capture = _editor_function("capture_ue_episode.py", "_capture_normals", _capture_twice=fail)
    with pytest.raises(RuntimeError, match="no render target"):
        capture(Mock(), slots)
    assert working == original


def test_single_shadowed_sun_and_float_normal_before_instance_swap():
    build = (UE / "build_ue_scene.py").read_text(encoding="utf-8-sig")
    sun = build.split("def _daylight_sun(", 1)[1].split("def spawn_environment", 1)[0]
    assert sun.count("unreal.DirectionalLight") == 1
    assert '"cast_shadows", True' in sun and '"contact_shadow_length", .035' in sun
    assert '_daylight_sun(sky, sky_comp)\n        return sky_actor' in build
    assert 'set_material(slot, materials["window_glass"])' in build
    assert "MP_SPECULAR" in build and 'M["m12a"]["glass_specular"]' in build
    capture = (UE / "capture_ue_episode.py").read_text(encoding="utf-8-sig")
    assert 'make_rt("RT_ArgusNormal", unreal.TextureRenderTargetFormat.RTF_RGBA32F, False)' in capture
    assert 'SCS_NORMAL, disable_aa=True' in capture and 'raw_encoding="ue_world_signed"' in capture
    loop = capture.split("for i, pose in enumerate", 1)[1]
    assert loop.index('_export_rt(targets["normal"]') < loop.index("_swap_instance_materials(")
    assert '["raw_files"]["normal"]' in loop
