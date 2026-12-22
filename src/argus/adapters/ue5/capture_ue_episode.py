"""Argus UE5 synchronized RGB/semantic/instance/depth capture (M4b runtime)."""
import json
import os
from pathlib import Path
import unreal
ROOT = Path(__file__).resolve().parent
M = json.loads((ROOT / "ue_manifest.json").read_text("utf-8"))
P = json.loads((ROOT / "capture_plan.json").read_text("utf-8"))
EAA = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def make_rt(name, fmt, srgb):
    path = f"/Game/Argus/RenderTargets/{name}"
    if unreal.EditorAssetLibrary.does_asset_exist(path): return unreal.EditorAssetLibrary.load_asset(path)
    rt = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, "/Game/Argus/RenderTargets", unreal.TextureRenderTarget2D, unreal.TextureRenderTargetFactoryNew())
    rt.set_editor_property("render_target_format", fmt)
    rt.set_editor_property("target_gamma", 2.2 if srgb else 1.0)
    rt.set_editor_property("size_x", P["intrinsics"]["width"]); rt.set_editor_property("size_y", P["intrinsics"]["height"])
    return rt


def capture_stream(name, rt, pp=None):
    actor = EAA.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(), unreal.Rotator())
    actor.set_actor_label(f"ArgusCapture_{name}")
    comp = actor.capture_component2d
    comp.texture_target = rt
    comp.capture_source = unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR
    if pp: comp.post_process_settings.weighted_blendables.array = [unreal.WeightedBlendable(1.0, pp)]
    comp.show_flags.show_flag_translucency = True
    return actor


def main():
    # RGB is sRGB/RGBA8; truth targets are linear and bypass tone mapping via PP.
    targets = {"rgb": make_rt("RT_ArgusRGB", unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB, True),
               "semantic": make_rt("RT_ArgusSemantic", unreal.TextureRenderTargetFormat.RTF_RGBA8, False),
               "instance": make_rt("RT_ArgusInstance", unreal.TextureRenderTargetFormat.RTF_RGBA8, False),
               "depth": make_rt("RT_ArgusDepth", unreal.TextureRenderTargetFormat.RTF_R32F, False)}
    sem_pp = unreal.EditorAssetLibrary.load_asset("/Game/Argus/Materials/M_ArgusSemantic")
    streams = {k: capture_stream(k, v, pp=sem_pp if k == "semantic" else None)
               for k, v in targets.items()}
    frames = []
    for i, pose in enumerate(P["poses"]):
        t = pose["t"]; q = pose["r_quat"]
        location = unreal.Vector(*t); rotation = unreal.Quat(x=q[1], y=q[2], z=q[3], w=q[0]).rotator()
        for actor in streams.values():
            actor.set_actor_location(location, False, False); actor.set_actor_rotation(rotation, False)
            actor.capture_component2d.fov_angle = P["intrinsics"].get("fov_deg", 90.0)
        # M4b: after World Partition warm-up, call SceneCapture + export RGBA8
        # PNG and R32f scanline EXR, then atomically publish this same frame index.
        frames.append({"frame_idx": i, "t": pose["t_ir"], "r_quat": pose["r_quat_ir"],
                       "sensor_id": pose["sensor_id"], "meta": pose.get("meta", {}), "files": {}})
    (ROOT / "capture_runtime_plan.json").write_text(json.dumps({"targets": list(targets), "frames": frames}, indent=2), "utf-8")
    unreal.log("Argus: capture streams prepared; export/publish requires M4b editor runtime")
if __name__ == "__main__": main()
