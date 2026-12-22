"""Argus UE5 editor builder. Run inside UE5 (M4b), never by offline compile."""
import json
from pathlib import Path
import unreal
ROOT = Path(__file__).resolve().parent
M = json.loads((ROOT / "ue_manifest.json").read_text("utf-8"))
EAL = unreal.EditorAssetLibrary
EAA = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def vec(a): return unreal.Vector(float(a[0]), float(a[1]), float(a[2]))
def rot(q): return unreal.Quat(x=q[1], y=q[2], z=q[3], w=q[0]).rotator()


def import_mesh(aid):
    dest = f"/Game/Argus/Assets/{aid}"
    strategy = next(a for a in M["strategy"]["assets"] if a["asset_id"] == aid)
    rel = strategy.get("mesh_rel_path")
    if not rel: return None
    source = ROOT / "assets" / aid / Path(rel).name
    if not source.is_file():
        unreal.log_warning(f"Argus: bundle {source} missing; expecting preimported {dest}")
    else:
        task = unreal.AssetImportTask()
        task.filename = str(source); task.destination_path = dest
        task.automated = True; task.replace_existing = True; task.save = True
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    for path in EAL.list_assets(dest, recursive=True, include_folder=False):
        asset = EAL.load_asset(path)
        if isinstance(asset, unreal.StaticMesh): return asset
    return None


def material_for(actor):
    name = f"/Game/Argus/Materials/M_{actor['semantic_class']}"
    if EAL.does_asset_exist(name): return EAL.load_asset(name)
    return None


def apply_truth(actor, mesh_actor, components=None):
    mesh_actor.set_actor_label(f"Argus_{actor['id']}")
    comps = components or mesh_actor.get_components_by_class(unreal.StaticMeshComponent)
    for comp in comps:
        comp.set_render_custom_depth(True)
        comp.set_custom_depth_stencil_value(int(actor["stencil"]))
        comp.set_custom_primitive_data_float(0, float(actor["instance_id"] & 255) / 255)
        comp.set_custom_primitive_data_float(1, float((actor["instance_id"] >> 8) & 255) / 255)
        comp.set_custom_primitive_data_float(2, float((actor["instance_id"] >> 16) & 255) / 255)
    tags = [str(t) for t in mesh_actor.tags
            if not str(t).startswith(("argus_instance_id:", "argus_semantic_class:"))]
    mesh_actor.tags = tags + [f"argus_instance_id:{actor['instance_id']}",
                              f"argus_semantic_class:{actor['semantic_class']}"]


def spawn_actor(rec):
    g = rec["geometry"]
    mesh = None
    if rec["kind"] == "asset": mesh = import_mesh(g["asset_id"])
    elif rec["kind"] == "primitive" and g["shape"] in ("box", "cylinder"):
        mesh = EAL.load_asset("/Engine/BasicShapes/Cube" if g["shape"] == "box" else "/Engine/BasicShapes/Cylinder")
    if mesh:
        actor = EAA.spawn_actor_from_class(unreal.StaticMeshActor, vec(rec["position_ue_cm"]), rot(rec["rotation_ue_wxyz"]))
        actor.static_mesh_component.set_static_mesh(mesh)
        s = rec["scale_ir"]
        if rec["kind"] == "primitive":
            dims = g["size"] if g["shape"] == "box" else (2 * g["radius"], 2 * g["radius"], g["height"])
            actor.set_actor_scale3d(unreal.Vector(dims[0] * s[0], dims[1] * s[1], dims[2] * s[2]))
        else: actor.set_actor_scale3d(unreal.Vector(*s))
        apply_truth(rec, actor)
        return actor
    # Heightfields/prisms retain full IR in ue_manifest. M4b's GeometryScript
    # tessellator consumes these records without any coordinate reconversion.
    unreal.log_warning(f"Argus: deferred procedural geometry {rec['id']} ({rec['kind']})")
    return None


def custom_stencil_material():
    path = "/Game/Argus/Materials/M_ArgusSemantic"
    if EAL.does_asset_exist(path): return EAL.load_asset(path)
    asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset("M_ArgusSemantic", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew())
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_POST_PROCESS)
    scene = unreal.MaterialEditingLibrary.create_material_expression(asset, unreal.MaterialExpressionSceneTexture)
    scene.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_CUSTOM_STENCIL)
    custom = unreal.MaterialEditingLibrary.create_material_expression(asset, unreal.MaterialExpressionCustom)
    custom.inputs = [unreal.CustomInput(input_name="stencil")]
    lines = ["float3 c=float3(1.0,0.0,1.0);", "if(stencil<0.5) return float3(0,0,0);"]
    for c in M["strategy"]["semantic"]["classes"]:
        rgb = [v / 255.0 for v in c["color"]]
        lines.append(f"if(abs(stencil-{c['stencil']})<0.5) return float3({rgb[0]:.6f},{rgb[1]:.6f},{rgb[2]:.6f});")
    lines.append("return c;")
    custom.code = "\n".join(lines); custom.output_type = unreal.CustomOutputType.CMOT_FLOAT3
    unreal.MaterialEditingLibrary.connect_material_expressions(scene, "Color", custom, "stencil")
    unreal.MaterialEditingLibrary.connect_material_expression_to_material_property(custom, "Output", asset, unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    unreal.MaterialEditingLibrary.recompile_material(asset); EAL.save_loaded_asset(asset)
    return asset


def main():
    for rec in M["actors"]: spawn_actor(rec)
    custom_stencil_material()
    unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True)
    unreal.log(f"Argus: submitted {len(M['actors'])} records; wait for World Partition warm-up before capture")
if __name__ == "__main__": main()
