import json
import py_compile
import numpy as np
from argus.adapters.ue5 import UE5Adapter
from argus.adapters.ue5.strategy import choose_strategy
from argus.ir.transforms import position, rotation


def test_ue5_offline_compile_coordinates_and_templates(world_pkg, tmp_path):
    w, wd = world_pkg
    ad = UE5Adapter(); result = ad.compile(w, wd, tmp_path)
    kit = tmp_path / "ue5"
    for name in ("ue_manifest.json", "build_ue_scene.py", "capture_ue_episode.py", "RUN_UE5.md", "world_spec.json"):
        assert (kit / name).is_file()
    for name in ("build_ue_scene.py", "capture_ue_episode.py"):
        py_compile.compile(str(kit / name), doraise=True)
    m = json.loads((kit / "ue_manifest.json").read_text("utf8"))
    rec = next(a for a in m["actors"] if a["id"] == "ego")
    n = w.node("ego"); t, q = w.world_pose(n)
    assert np.allclose(rec["position_ue_cm"], position("ue5", t))
    assert np.allclose(rec["rotation_ue_wxyz"], rotation("ue5", q))
    assert rec["position_ue_cm"][0] == 100 * t[0] and rec["position_ue_cm"][1] == -100 * t[1]
    assert m["strategy"]["semantic"]["unknown"] == 250
    assert m["strategy"]["instance"]["encoding"] == "primitive_data_rgb24"
    assert m["strategy"]["depth"]["format"] == "exr_float32"
    build_src = (kit / "build_ue_scene.py").read_text("utf8")
    capture_src = (kit / "capture_ue_episode.py").read_text("utf8")
    assert "unreal.get_editor_subsystem(unreal.EditorActorSubsystem)" in build_src
    assert "unreal.get_editor_subsystem(unreal.EditorActorSubsystem)" in capture_src
    assert 'comp.set_editor_property("argus_' not in build_src
    assert 'mesh_actor.tags = tags' in build_src
    assert 'unreal.MaterialDomain.MD_POST_PROCESS' in build_src
    assert 'pp=sem_pp if k == "semantic"' in capture_src


def test_ue5_capture_plan_uses_locked_transforms(world_pkg, tmp_path):
    w, wd = world_pkg
    plan = {"poses": [{"sensor_id": "cam_front", "t": [1, 2, 3], "r_quat": [0.9238795, 0, 0, 0.3826834], "meta": {}}]}
    UE5Adapter().compile_capture(w, wd, tmp_path, plan)
    p = json.loads((tmp_path / "ue5" / "capture_plan.json").read_text("utf8"))
    pose = p["poses"][0]
    assert np.allclose(pose["t"], position("ue5", [1, 2, 3]))
    assert np.allclose(pose["r_quat"], rotation("ue5", [0.9238795, 0, 0, 0.3826834]), atol=1e-6)
    assert pose["t_ir"] == [1, 2, 3]
    assert p["episode_meta"]["depth"]["semantics"] == "z_buffer_meters"
    assert "publish_photographic_ortho" in p["episode_meta"]["orthophoto_interface"]


def test_normal_green_channel_strategy(world_pkg):
    w, _ = world_pkg
    records = {"gl": {"mesh_rel_path": "a.gltf", "files": [{"path": "a_nor_gl_1k.jpg"}], "license_tier": "cc0"},
               "dx": {"files": [{"path": "a_normal_dx_1k.jpg"}], "license_tier": "cc0"}}
    from argus.ir.core import AssetRef
    w = w.model_copy(deep=True)
    w.assets = [AssetRef(asset_id="gl", mesh_rel_path="a.gltf"), AssetRef(asset_id="dx")]
    s = choose_strategy(w, {"asset_records": records})
    flips = {a["asset_id"]: a["normal_green_flip"] for a in s["assets"]}
    assert flips == {"gl": True, "dx": False}
