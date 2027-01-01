"""Argus UE5 synchronized RGB/semantic/instance/depth capture (M4b runtime).

Zero external Python dependencies inside UE5 (stdlib + unreal only):
- rgb:      RTF_RGBA8_SRGB  + SCS_FINAL_COLOR_LDR                 -> raw/rgb_XXXX.png
- semantic: RTF_RGBA8       + SCS_FINAL_COLOR_LDR + M_ArgusSemantic -> raw/sem_XXXX.png
- instance: RTF_RGBA32F     + SCS_SCENE_COLOR_HDR + M_ArgusInstance -> raw/inst_XXXX.exr
- depth:    RTF_RGBA32F     + SCS_SCENE_DEPTH                      -> raw/depth_XXXX.exr
- normal:   RTF_RGBA32F     + SCS_NORMAL                           -> raw/normal_XXXX.exr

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


def _configure_sm6_lumen() -> dict:
    commands = (
        "r.ShaderModel 6", "r.DynamicGlobalIlluminationMethod 1",
        "r.ReflectionMethod 1", "r.Lumen.HardwareRayTracing 0",
        "r.Lumen.Reflections.HardwareRayTracing 0",
    )
    for command in commands:
        unreal.SystemLibrary.execute_console_command(None, command)
    values = {}
    for name in ("r.ShaderModel", "r.DynamicGlobalIlluminationMethod", "r.ReflectionMethod",
                 "r.Lumen.HardwareRayTracing", "r.Lumen.Reflections.HardwareRayTracing"):
        try:
            values[name] = unreal.SystemLibrary.get_console_variable_int_value(name)
        except Exception:
            values[name] = None
    shader_strings = {}
    for name in ("r.ShaderPlatform", "r.FeatureLevel", "r.RHI"):
        try:
            shader_strings[name] = unreal.SystemLibrary.get_console_variable_string_value(name)
        except Exception:
            shader_strings[name] = ""
    shader_report = " ".join(str(v) for v in shader_strings.values()).upper()
    command_line = str(unreal.SystemLibrary.get_command_line()).upper()
    commandline_sm6 = "-SM6" in command_line and ("-D3D12" in command_line or "D3D12" in command_line)
    if ((values.get("r.ShaderModel") != 6 and
         not ("SM6" in shader_report or "PCD3D_SM6" in shader_report or commandline_sm6)) or
            values.get("r.DynamicGlobalIlluminationMethod") != 1):
        raise RuntimeError(f"Argus M13 capture requires D3D12 SM6 + Lumen, got {values}, strings={shader_strings}, cmd={command_line}")
    if values.get("r.ReflectionMethod") != 1:
        raise RuntimeError(f"Argus M13 capture requires Lumen reflections, got {values}")
    unreal.log("ARGUS_M13_CAPTURE_RENDERER " + json.dumps({"rhi": "D3D12", "feature_level": "SM6",
                                                              "lumen": True, "cvars": values,
                                                              "shader_strings": shader_strings,
                                                              "commandline_sm6": commandline_sm6}, sort_keys=True))
    return values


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


def _sun_profile():
    # M13 adds non-shadowing directional fill lobes.  The authoritative sun
    # is the unique directional light that still casts dynamic shadows.
    suns = [a for a in EAA.get_all_level_actors() if isinstance(a, unreal.DirectionalLight)
            and bool(a.light_component.get_editor_property("cast_shadows"))]
    if len(suns) != 1:
        raise RuntimeError(f"M13 expects one directional sun with shadows, found {len(suns)}")
    sun = suns[0]
    light = sun.light_component
    manifest = globals().get("M", {})
    if "m13" in manifest:
        # The persistent map may come from an older builder pass.  Normalize
        # the authoritative sun before recording the capture provenance.
        if float(light.get_editor_property("contact_shadow_length")) <= 0:
            light.set_editor_property("contact_shadow_length", .035)
        if int(light.get_editor_property("dynamic_shadow_cascades")) < 6:
            light.set_editor_property("dynamic_shadow_cascades", 6)
    color = light.get_editor_property("light_color")
    profile = {prop: light.get_editor_property(prop) for prop in (
        "intensity", "cast_dynamic_shadows", "cast_shadows", "contact_shadow_length",
        "dynamic_shadow_cascades", "dynamic_shadow_distance_movable_light")}
    profile.update(color_rgb=[color.r, color.g, color.b], elevation=-sun.get_actor_rotation().pitch)
    elevation_ok = (20 <= profile["elevation"] <= 60) if "m13" in manifest else (26 <= profile["elevation"] <= 34)
    if not (profile["cast_shadows"] and profile["cast_dynamic_shadows"]
            and profile["contact_shadow_length"] > 0 and elevation_ok):
        raise RuntimeError(f"Invalid directional light profile: {profile}")
    P["episode_meta"]["sun"] = profile
    unreal.log("ARGUS_CAPTURE_SUN " + json.dumps(profile))
    return sun


def _daylight_capture(comp):
    """Apply the calibrated daylight profile, with Lumen for M13 manifests."""
    manifest = globals().get("M", {})
    sky = manifest["environment"]["sky"]
    # Keep the legacy M12-A profile independent of a live level. M13 opts
    # into the stronger one-sun/one-SkyLight readback below.
    lumen = bool(manifest.get("m13_lumen") or manifest.get("m13")
                 or "m13" in str(manifest.get("world_id", "")).lower())
    if lumen:
        actors = globals().get("EAA") or unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        suns = [a for a in actors.get_all_level_actors() if isinstance(a, unreal.DirectionalLight)
                and bool(a.light_component.get_editor_property("cast_shadows"))]
        if len(suns) != 1:
            raise RuntimeError(f"M13 daylight capture requires one shadow sun, found {len(suns)}")
        sky_lights = [a for a in actors.get_all_level_actors() if a.get_class().get_name() == "SkyLight"]
        if len(sky_lights) != 1:
            raise RuntimeError(f"M13 daylight capture requires one SkyLight, found {len(sky_lights)}")
    path = f"/Game/Argus/HDRI/{sky['hdri_asset_id']}/{Path(sky['hdri_file']).stem}"
    cube = EAL.load_asset(path)
    if not isinstance(cube, unreal.TextureCube):
        raise RuntimeError(f"Missing ambient HDRI cubemap {path}")
    settings = comp.get_editor_property("post_process_settings")
    # M12-A keeps its established ambient-cubemap profile. M13 explicitly
    # selects Lumen and leaves the indirect light to the movable SkyLight.
    values = {
        "ambient_occlusion_intensity": .92,
        "ambient_occlusion_radius": 100.,
        "ambient_occlusion_quality": 90.,
        "dynamic_global_illumination_method": (getattr(unreal.DynamicGlobalIlluminationMethod, "LUMEN", unreal.DynamicGlobalIlluminationMethod.NONE)
                                               if lumen else unreal.DynamicGlobalIlluminationMethod.NONE),
        "reflection_method": (getattr(unreal.ReflectionMethod, "LUMEN", unreal.ReflectionMethod.SCREEN_SPACE)
                               if lumen else unreal.ReflectionMethod.SCREEN_SPACE),
        "screen_space_reflection_quality": 80.,
        "auto_exposure_method": unreal.AutoExposureMethod.AEM_MANUAL,
        "auto_exposure_apply_physical_camera_exposure": False,
        "auto_exposure_bias": -.74,
        # Calibrated UE film curve. A shallower toe preserves detail on
        # shaded masonry without raising the sunlit pavement exposure.
        "film_slope": .88, "film_toe": .405, "film_shoulder": .26,
        "film_black_clip": 0., "film_white_clip": .04,
        "motion_blur_amount": 0.,
    }
    if lumen:
        # Software Lumen still needs a low-energy sky fill for deep shadowed
        # surfaces on the SM6 capture path.  Keep the physical sun and Lumen
        # GI authoritative, while using the imported HDRI as environment
        # radiance instead of leaving those pixels at zero.
        values["ambient_cubemap_intensity"] = .32
        settings.set_editor_property("ambient_cubemap", cube)
    else:
        values["ambient_cubemap_intensity"] = .38
        settings.set_editor_property("ambient_cubemap", cube)
    for prop, value in values.items():
        settings.set_editor_property("override_" + prop, True)
        settings.set_editor_property(prop, value)
    comp.set_editor_property("post_process_settings", settings)
    comp.set_editor_property("post_process_blend_weight", 1.)
    actual = comp.get_editor_property("post_process_settings")
    profile = {k: actual.get_editor_property(k) for k in values}
    for key in ("auto_exposure_method", "dynamic_global_illumination_method", "reflection_method"):
        profile[key] = str(profile[key])
    if lumen:
        profile["hdri_cubemap_source"] = cube.get_path_name()
    else:
        profile["ambient_cubemap"] = cube.get_path_name()
    profile["cvars"] = {
        k: unreal.SystemLibrary.get_console_variable_int_value(k)
        for k in ("r.DynamicGlobalIlluminationMethod", "r.GenerateMeshDistanceFields",
                  "r.ShadowQuality", "r.Shadow.Virtual.Enable",
                  "r.AmbientOcclusion.Method", "r.AmbientOcclusionLevels",
                  "r.AmbientOcclusionMaxQuality", "r.ContactShadows", "r.VolumetricCloud")
    }
    P["episode_meta"]["daylight"] = profile
    unreal.log("ARGUS_DAYLIGHT_PP " + json.dumps(profile, sort_keys=True))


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
    if fixed_exposure and ("m12a" in M or M.get("m13_lumen") or M.get("m13")
                           or "m13" in str(M.get("world_id", "")).lower()):
        _daylight_capture(comp)
    elif fixed_exposure:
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


def _validate_truth_frame(ep: Path, frame_idx: int, with_normal: bool) -> None:
    names = [f"rgb_{frame_idx:04d}.png", f"sem_{frame_idx:04d}.png",
             f"inst_{frame_idx:04d}.exr", f"depth_{frame_idx:04d}.exr"]
    if with_normal:
        names.append(f"normal_{frame_idx:04d}.exr")
    missing = [name for name in names if not (ep / "raw" / name).is_file()]
    if missing:
        raise RuntimeError(f"Argus M13 five-modal truth missing frame={frame_idx}: {missing}")
    unreal.log(f"ARGUS_M13_TRUTH frame={frame_idx} streams=rgb,depth,normal,semantic,instance edge=published")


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


def _vehicle_normal_slots():
    """Interchange can leave SM5 GBuffer normals empty on imported trim.

    Use the source GLB to identify two-sided, opaque surfaces that depend
    only on vertex normals. Keep mapped, masked and transparent materials.
    """
    eligible = set()
    for rel in M.get("vehicle_files", {}).values():
        with (ROOT / rel).open("rb") as stream:
            header = stream.read(20)
            if header[:4] != b"glTF" or header[16:20] != b"JSON":
                raise ValueError(f"Expected GLB with JSON header: {rel}")
            glb = json.loads(stream.read(int.from_bytes(header[12:16], "little")))
        for mat in glb["materials"]:
            if (mat.get("doubleSided") and mat.get("alphaMode", "OPAQUE") == "OPAQUE"
                    and "normalTexture" not in mat):
                eligible.add(mat["name"].replace(".", "_").lower())
    slots = []
    for actor in EAA.get_all_level_actors():
        if "argus_semantic_class:vehicle" not in map(str, actor.tags):
            continue
        comp = actor.static_mesh_component
        # The local glass override is opaque two-sided DefaultLit with no
        # normal input. SCS_NORMAL reads only its interpolated mesh normals.
        mats = [comp.get_material(i) for i in range(comp.get_num_materials())]
        lit = next(m for m in mats if m and m.get_name() == "M_window_glass")
        for slot, mat in enumerate(mats):
            if mat and mat.get_name().lower() in eligible:
                slots.append((comp, slot, mat, lit))
    unreal.log(f"ARGUS_NORMAL vehicle_geometry_slots={len(slots)}")
    return slots


def _capture_normals(actor, slots):
    try:
        for comp, slot, _, lit in slots:
            comp.set_material(slot, lit)
        _capture_twice(actor.capture_component2d)
    finally:
        for comp, slot, original, _ in slots:
            comp.set_material(slot, original)


def main():
    renderer = _configure_sm6_lumen()
    capture_normal = bool(M.get("capture_normal", bool(M.get("m13_lumen") or M.get("m13")
                                                      or "m13" in str(M.get("world_id", "")).lower())
                          or "m12a" in M))
    has_argus = any(
        any(str(t).startswith("argus_instance_id:") for t in a.tags)
        for a in EAA.get_all_level_actors()
    )
    if not has_argus and EAL.does_asset_exist(MAP_PATH):
        LES.load_level(MAP_PATH)
    if capture_normal:
        _sun_profile()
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
    if capture_normal:
        normal_slots = _vehicle_normal_slots()
        targets["normal"] = make_rt("RT_ArgusNormal", unreal.TextureRenderTargetFormat.RTF_RGBA32F, False)
        streams["normal"] = capture_stream("normal", targets["normal"],
                                            unreal.SceneCaptureSource.SCS_NORMAL, disable_aa=True)
        # SceneCapturePixelShader.usf writes float4(GBufferData.WorldNormal, 0).
        # Finalize converts the signed UE-world vectors to IR ENU.
        P["episode_meta"].setdefault("normal", {}).update(
            source="SCS_NORMAL", raw_encoding="ue_world_signed", vehicle_geometry_slots=len(normal_slots),
            raw_sky_sentinel=[-0.57735026] * 3)
        unreal.log("ARGUS_NORMAL SCS_NORMAL RTF_RGBA32F signed UE world AA=off")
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
        if capture_normal:
            _capture_normals(streams["normal"], normal_slots)
        warm_saved = _swap_instance_materials(inst_mat) if inst_mat else []
        try:
            _finish_compilation()
            _capture_twice(streams["instance"].capture_component2d)
        finally:
            _restore_materials(warm_saved)
        _finish_compilation()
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
        if capture_normal:
            # Capture before swapping the GBuffer materials for unlit ID shaders.
            _capture_normals(streams["normal"], normal_slots)
            _export_rt(targets["normal"], ep / "raw" / f"normal_{i:04d}.exr")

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
        if "normal" in streams:
            raw_frames[-1]["raw_files"]["normal"] = f"raw/normal_{i:04d}.exr"
        _validate_truth_frame(ep, i, "normal" in streams)
        if "timestamp_s" in pose:
            raw_frames[-1]["timestamp_s"] = pose["timestamp_s"]
        unreal.log(f"ARGUS_UE5_FRAME_DONE {i + 1}/{len(P['poses'])}")

    P["episode_meta"]["renderer"] = {"rhi": "D3D12", "feature_level": "SM6", "lumen": True, "cvars": renderer}
    P["episode_meta"]["truth_streams"] = ["rgb", "depth", "normal", "semantic", "instance", "edge"]
    manifest = {"episode_meta": P["episode_meta"], "frames": raw_frames}
    tmp = ep / "raw_frames.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), "utf-8")
    os.replace(tmp, ep / "raw_frames.json")
    unreal.log(f"ARGUS_UE5_CAPTURE_DONE frames={len(raw_frames)} dir={ep}")


if __name__ == "__main__":
    main()
