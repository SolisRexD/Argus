"""Argus UE5 synchronized RGB/semantic/instance/depth capture (M4b runtime).

Zero external Python dependencies inside UE5 (stdlib + unreal only):
- rgb:      RTF_RGBA8_SRGB  + SCS_FINAL_COLOR_LDR                 -> raw/rgb_XXXX.png
- semantic: RTF_RGBA8       + SCS_FINAL_COLOR_LDR + M_ArgusSemantic -> raw/sem_XXXX.png
- instance: RTF_RGBA32F     + SCS_SCENE_COLOR_HDR + M_ArgusInstance -> raw/inst_XXXX.exr
- depth:    RTF_RGBA32F     + SCS_SCENE_DEPTH                      -> raw/depth_XXXX.exr

Writes episode/raw_frames.json; if Argus/numpy/PIL are not in UE's embedded Python,
finalize offline via `argus.adapters.ue5.finalize.finalize_ue5_episode(kit_dir)`.
"""
import json
import math
import os
from pathlib import Path
import unreal

ROOT = Path(__file__).resolve().parent
M = json.loads((ROOT / "ue_manifest.json").read_text("utf-8"))
P = json.loads((ROOT / "capture_plan.json").read_text("utf-8"))
EAL = unreal.EditorAssetLibrary
EAA = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
LES = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
def _map_path() -> str:
    world_id = str(M.get("world_id") or "ArgusWorld")
    safe = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in world_id)
    return f"/Game/Argus/Maps/{safe or 'ArgusWorld'}"


MAP_PATH = _map_path()


def _fov_deg(intr: dict) -> float:
    return math.degrees(2.0 * math.atan(float(intr["width"]) / (2.0 * float(intr["fx"]))))


def make_rt(name, fmt, srgb):
    path = f"/Game/Argus/RenderTargets/{name}"
    if EAL.does_asset_exist(path):
        rt = EAL.load_asset(path)
    else:
        rt = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, "/Game/Argus/RenderTargets", unreal.TextureRenderTarget2D, unreal.TextureRenderTargetFactoryNew()
        )
    rt.set_editor_property("render_target_format", fmt)
    rt.set_editor_property("target_gamma", 2.2 if srgb else 1.0)
    rt.set_editor_property("size_x", int(P["intrinsics"]["width"]))
    rt.set_editor_property("size_y", int(P["intrinsics"]["height"]))
    rt.set_editor_property("clear_color", unreal.LinearColor(0.0, 0.0, 0.0, 1.0))
    return rt


def _finish_compilation() -> None:
    lib = getattr(unreal, "AutomationUtilsBlueprintLibrary", None)
    if lib is not None and hasattr(lib, "finish_all_asset_compilation"):
        lib.finish_all_asset_compilation()


def _refresh_sky_after_compilation() -> None:
    """Refresh the movable SkyLight only after all HDRI assets are ready."""
    refreshed = 0
    for actor in EAA.get_all_level_actors():
        try:
            if actor.get_class().get_name() == "SkyLight":
                actor.light_component.recapture_sky()
                refreshed += 1
        except Exception as exc:
            raise RuntimeError(f"Argus: SkyLight recapture failed before capture: {exc}") from exc
    if refreshed:
        _finish_compilation()


def capture_stream(name, rt, capture_source, pp=None, disable_aa=False, fixed_exposure=False):
    actor = EAA.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(), unreal.Rotator())
    actor.set_actor_label(f"ArgusCapture_{name}")
    comp = actor.capture_component2d
    comp.set_editor_property("texture_target", rt)
    comp.set_editor_property("capture_source", capture_source)
    for prop, val in (
        ("capture_every_frame", False),
        ("capture_on_movement", False),
        ("always_persist_rendering_state", True),
        # M7 scenes span 800 m. Keep the camera from silently clipping the
        # ridge or far river bank while remaining compatible with M4b UE APIs.
        ("max_view_distance_override", float(M.get("capture_max_view_distance_m", 5000.0)) * 100.0),
    ):
        try:
            comp.set_editor_property(prop, val)
        except Exception:
            pass
    if disable_aa:
        sf = list(comp.get_editor_property("show_flag_settings"))
        for flag in ("AntiAliasing", "TemporalAA", "Bloom", "MotionBlur", "EyeAdaptation", "Fog", "Atmosphere", "Decals"):
            try:
                sf.append(unreal.EngineShowFlagsSetting(show_flag_name=flag, enabled=False))
            except Exception:
                pass
        comp.set_editor_property("show_flag_settings", sf)
    if fixed_exposure:
        nadir_grid = all("grid" in pose.get("meta", {}) for pose in P["poses"])
        pps = comp.get_editor_property("post_process_settings")
        try:
            pps.set_editor_property("override_auto_exposure_min_brightness", True)
            pps.set_editor_property("override_auto_exposure_max_brightness", True)
            pps.set_editor_property("auto_exposure_min_brightness", 1.0 if nadir_grid else 0.5)
            pps.set_editor_property("auto_exposure_max_brightness", 1.0 if nadir_grid else 1.5)
            pps.set_editor_property("override_auto_exposure_bias", True)
            # Keep the photographic stream inside the calibrated daylight
            # range across both bright nadir terrain and shaded street views.
            pps.set_editor_property("auto_exposure_bias", -0.3)
            comp.set_editor_property("post_process_settings", pps)
            comp.set_editor_property("post_process_blend_weight", 1.0)
        except Exception:
            pass
    if pp is not None:
        pps = comp.get_editor_property("post_process_settings")
        wb = pps.get_editor_property("weighted_blendables")
        wb.array = [unreal.WeightedBlendable(weight=1.0, object=pp)]
        pps.set_editor_property("weighted_blendables", wb)
        comp.set_editor_property("post_process_settings", pps)
        comp.add_or_update_blendable(pp, 1.0)
        try:
            comp.set_editor_property("post_process_blend_weight", 1.0)
        except Exception:
            pass
        try:
            comp.mark_render_state_dirty()
        except Exception:
            pass
        unreal.log(f"ARGUS_UE5_PP stream={name} mat={pp.get_path_name()} blendables={len(comp.get_editor_property('post_process_settings').get_editor_property('weighted_blendables').array)}")
    return actor


def _capture_twice(comp):
    comp.capture_scene()
    comp.capture_scene()
    # The first render after a material/state transition can still contain
    # the previous frame in UE 5.8's editor render graph.  A third synchronous
    # capture makes the exported target deterministic for frame 0 as well.
    comp.capture_scene()


def _export_rt(rt, abs_path: Path):
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    unreal.RenderingLibrary.export_render_target(None, rt, str(abs_path.parent), abs_path.name)


_LEAF_IDS = {}


def _swap_instance_materials(inst_mat):
    saved = []
    tagged = 0
    for actor in EAA.get_all_level_actors():
        if not any(str(t).startswith("argus_instance_id:") for t in actor.tags):
            continue
        tagged += 1
        for comp in actor.get_components_by_class(unreal.StaticMeshComponent):
            mats = [comp.get_material(i) for i in range(comp.get_num_materials())]
            saved.append((comp, mats))
            for i in range(max(1, len(mats))):
                mat = mats[i] if mats else None
                if mat and mat.get_name().startswith("M_ArgusLeaf_"):
                    name = mat.get_path_name().split(".")[0] + "_ID"
                    if name not in _LEAF_IDS:
                        _LEAF_IDS[name] = EAL.load_asset(name)
                        if not _LEAF_IDS[name]:
                            raise RuntimeError(f"Leaf ID material missing: {name}")
                    comp.set_material(i, _LEAF_IDS[name])
                else:
                    comp.set_material(i, inst_mat)
            # Re-assert CPD after the material swap.  UE 5.8 may rebuild the
            # primitive render state when a component material changes.
            iid = next((int(str(t).split(":", 1)[1]) for t in actor.tags
                        if str(t).startswith("argus_instance_id:")), 0)
            rgb_vec = unreal.Vector(float(iid & 255) / 255.0,
                                    float((iid >> 8) & 255) / 255.0,
                                    float((iid >> 16) & 255) / 255.0)
            comp.set_custom_primitive_data_vector3(0, rgb_vec)
            try:
                comp.mark_render_state_dirty()
            except Exception:
                pass
    unreal.log(f"ARGUS_INSTANCE_SWAP tagged={tagged} components={len(saved)} mat={inst_mat.get_path_name() if inst_mat else 'none'}")
    return saved


def _restore_materials(saved):
    for comp, mats in saved:
        for i, m in enumerate(mats):
            comp.set_material(i, m)


def main():
    has_argus = any(
        any(str(t).startswith("argus_instance_id:") for t in a.tags)
        for a in EAA.get_all_level_actors()
    )
    if not has_argus and EAL.does_asset_exist(MAP_PATH):
        LES.load_level(MAP_PATH)
    _finish_compilation()
    _refresh_sky_after_compilation()
    if P["episode_meta"]["world_hash"] != M["world_hash"]:
        raise ValueError("Recompile the capture plan for this world before capture")
    ep = ROOT / "episode"
    (ep / "raw").mkdir(parents=True, exist_ok=True)

    targets = {
        "rgb": make_rt("RT_ArgusRGB", unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB, True),
        "semantic": make_rt("RT_ArgusSemantic", unreal.TextureRenderTargetFormat.RTF_RGBA8, False),
        "instance": make_rt("RT_ArgusInstance", unreal.TextureRenderTargetFormat.RTF_RGBA32F, False),
        "depth": make_rt("RT_ArgusDepth", unreal.TextureRenderTargetFormat.RTF_RGBA32F, False),
    }
    sem_pp = EAL.load_asset("/Game/Argus/Materials/M_ArgusSemantic")
    depth_pp = EAL.load_asset("/Game/Argus/Materials/M_ArgusDepth")
    inst_mat = EAL.load_asset("/Game/Argus/Materials/M_ArgusInstance")
    _finish_compilation()

    # Semantic: AFTER_TONEMAPPING PP on linear RTF_RGBA8 (exact integer stencil 0..250).
    # Instance: SCS_SCENE_COLOR_HDR + unlit M_ArgusInstance on RTF_RGBA32F EXR (linear float, bit-exact RGB24).
    # Depth:    SCS_SCENE_DEPTH on RTF_RGBA32F EXR (exact camera-space depth in cm).
    streams = {
        "rgb": capture_stream("rgb", targets["rgb"], unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR, pp=None, fixed_exposure=True),
        "semantic": capture_stream("semantic", targets["semantic"], unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR, pp=sem_pp, disable_aa=False),
        "instance": capture_stream("instance", targets["instance"], unreal.SceneCaptureSource.SCS_SCENE_COLOR_HDR, pp=None, disable_aa=True),
        "depth": capture_stream("depth", targets["depth"], unreal.SceneCaptureSource.SCS_SCENE_DEPTH, pp=None, disable_aa=True),
    }
    _ = depth_pp
    fov = _fov_deg(P["intrinsics"])
    # Prime the render graph once at the first pose.  Without this discarded
    # warm-up UE 5.8 can export the editor's previous scene into frame 0 even
    # though subsequent capture calls are correct.
    if P.get("poses"):
        warm = P["poses"][0]
        wloc = unreal.Vector(float(warm["t"][0]), float(warm["t"][1]), float(warm["t"][2]))
        wrot = unreal.Quat(x=float(warm["r_quat"][1]), y=float(warm["r_quat"][2]),
                           z=float(warm["r_quat"][3]), w=float(warm["r_quat"][0])).rotator()
        for actor in streams.values():
            actor.set_actor_location(wloc, False, False)
            actor.set_actor_rotation(wrot, False)
            actor.capture_component2d.fov_angle = fov
        _capture_twice(streams["rgb"].capture_component2d)
        _capture_twice(streams["semantic"].capture_component2d)
        _capture_twice(streams["depth"].capture_component2d)
        warm_saved = _swap_instance_materials(inst_mat) if inst_mat else []
        try:
            _finish_compilation()
            _capture_twice(streams["instance"].capture_component2d)
        finally:
            _restore_materials(warm_saved)
    raw_frames = []
    for i, pose in enumerate(P["poses"]):
        t = pose["t"]
        q = pose["r_quat"]
        location = unreal.Vector(float(t[0]), float(t[1]), float(t[2]))
        rotation = unreal.Quat(x=float(q[1]), y=float(q[2]), z=float(q[3]), w=float(q[0])).rotator()
        for actor in streams.values():
            actor.set_actor_location(location, False, False)
            actor.set_actor_rotation(rotation, False)
            actor.capture_component2d.fov_angle = fov

        rgb_raw = ep / "raw" / f"rgb_{i:04d}.png"
        sem_raw = ep / "raw" / f"sem_{i:04d}.png"
        inst_raw = ep / "raw" / f"inst_{i:04d}.exr"
        depth_raw = ep / "raw" / f"depth_{i:04d}.exr"

        _capture_twice(streams["rgb"].capture_component2d)
        _export_rt(targets["rgb"], rgb_raw)
        _capture_twice(streams["semantic"].capture_component2d)
        _export_rt(targets["semantic"], sem_raw)
        _capture_twice(streams["depth"].capture_component2d)
        _export_rt(targets["depth"], depth_raw)

        saved = _swap_instance_materials(inst_mat) if inst_mat else []
        try:
            _finish_compilation()
            _capture_twice(streams["instance"].capture_component2d)
            _export_rt(targets["instance"], inst_raw)
        finally:
            _restore_materials(saved)

        raw_frames.append({
            "frame_idx": i,
            "t": pose["t_ir"],
            "r_quat": pose["r_quat_ir"],
            "sensor_id": pose["sensor_id"],
            "meta": pose.get("meta", {}),
            "raw_files": {
                "rgb": f"raw/rgb_{i:04d}.png",
                "semantic": f"raw/sem_{i:04d}.png",
                "instance": f"raw/inst_{i:04d}.exr",
                "depth": f"raw/depth_{i:04d}.exr",
            },
        })
        unreal.log(f"ARGUS_UE5_FRAME_DONE {i + 1}/{len(P['poses'])}")

    manifest = {"episode_meta": P["episode_meta"], "frames": raw_frames}
    tmp = ep / "raw_frames.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), "utf-8")
    os.replace(tmp, ep / "raw_frames.json")
    unreal.log(f"ARGUS_UE5_CAPTURE_DONE frames={len(raw_frames)} dir={ep}")


if __name__ == "__main__":
    main()
