"""Argus UE5 editor builder (M4b runtime; pure-Python compiled kit, zero GPU in M4a).

Imports glTF assets, baked LH-cm OBJ procedural meshes (heightfield & prism),
PBR textures (with OpenGL->DirectX green-channel inversion), HDRI/lights, and
creates the three linear post-process truth materials (semantic / instance / depth).
Verified against legacy Argus UE 5.4/5.8 Python APIs.
"""
import json
import os
from pathlib import Path
import unreal

ROOT = Path(__file__).resolve().parent
M = json.loads((ROOT / "ue_manifest.json").read_text("utf-8"))
EAL = unreal.EditorAssetLibrary
EAA = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
MEL = unreal.MaterialEditingLibrary


def vec(a):
    return unreal.Vector(float(a[0]), float(a[1]), float(a[2]))


def rot(q):
    return unreal.Quat(x=float(q[1]), y=float(q[2]), z=float(q[3]), w=float(q[0])).rotator()


def _set_custom_output_type(custom_node, desired="float3"):
    candidates = {
        "float3": ("CMOT_FLOAT3", "CMOT_FLOAT_3", "FLOAT3"),
        "float4": ("CMOT_FLOAT4", "CMOT_FLOAT_4", "FLOAT4"),
    }[desired]
    enum_cls = getattr(unreal, "CustomMaterialOutputType", None) or getattr(unreal, "CustomOutputType")
    for name in candidates:
        if hasattr(enum_cls, name):
            custom_node.set_editor_property("output_type", getattr(enum_cls, name))
            return
    raise RuntimeError(f"Argus: cannot set custom output type {desired}")


def _set_post_process_domain(asset):
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_POST_PROCESS)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    for loc_name in ("BL_REPLACING_TONEMAPPER", "BL_BEFORE_TONEMAPPING"):
        if hasattr(unreal.BlendableLocation, loc_name):
            asset.set_editor_property("blendable_location", getattr(unreal.BlendableLocation, loc_name))
            break


def _import_file(source: Path, dest_dir: str, replace=True, extra_options=None):
    task = unreal.AssetImportTask()
    task.filename = str(source)
    task.destination_path = dest_dir
    task.automated = True
    task.replace_existing = replace
    task.save = True
    if extra_options is not None:
        task.options = extra_options
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])


def _first_asset_of(dest_dir: str, cls):
    for path in EAL.list_assets(dest_dir, recursive=True, include_folder=False):
        asset = EAL.load_asset(path)
        if isinstance(asset, cls):
            return asset
    return None


def import_gltf_mesh(aid: str):
    dest = f"/Game/Argus/Assets/{aid}"
    strategy = next((a for a in M["strategy"]["assets"] if a["asset_id"] == aid), None)
    rel = (strategy or {}).get("mesh_rel_path")
    if not rel:
        return None
    source = ROOT / "assets" / aid / Path(rel).name
    if not source.is_file():
        art_root = os.environ.get("ARTLIBRARY_ROOT")
        if art_root:
            candidate = Path(art_root) / rel
            if candidate.is_file():
                source = candidate
    if source.is_file():
        _import_file(source, dest)
    else:
        unreal.log_warning(f"Argus: mesh source {source} missing; expecting preimported {dest}")
    return _first_asset_of(dest, unreal.StaticMesh)


def import_obj_mesh(actor_id: str, mesh_file: str):
    source = ROOT / mesh_file
    if not source.is_file():
        unreal.log_warning(f"Argus: procedural OBJ {source} missing")
        return None
    dest = f"/Game/Argus/Procedural/{Path(mesh_file).stem}"
    opts = unreal.FbxImportUI()
    opts.import_mesh = True
    opts.import_textures = False
    opts.import_materials = False
    opts.static_mesh_import_data.convert_scene = False
    opts.static_mesh_import_data.combine_meshes = True
    _import_file(source, dest, extra_options=opts)
    return _first_asset_of(dest, unreal.StaticMesh)


def import_texture(source: Path, dest_dir: str, is_normal=False, flip_green=False):
    if not source.is_file():
        return None
    _import_file(source, dest_dir)
    tex = EAL.load_asset(f"{dest_dir}/{source.stem}") or _first_asset_of(dest_dir, unreal.Texture2D)
    if tex is None:
        return None
    if is_normal:
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_NORMALMAP)
        tex.set_editor_property("srgb", False)
        if flip_green:
            tex.set_editor_property("flip_green_channel", True)
        EAL.save_loaded_asset(tex)
    return tex


def build_pbr_materials():
    built = {}
    for mat_rec in M.get("materials", []):
        mid = mat_rec["id"]
        path = f"/Game/Argus/Materials/M_{mid}"
        if EAL.does_asset_exist(path):
            built[mid] = EAL.load_asset(path)
            continue
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            f"M_{mid}", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
        )
        pbr_id = mat_rec.get("pbr_asset_id")
        channels = mat_rec.get("pbr_channels") or {}
        tex_root = ROOT / "assets" / pbr_id if pbr_id else None
        tex_dest = f"/Game/Argus/Textures/{pbr_id}" if pbr_id else ""

        def _find_tex(fname):
            if not (tex_root and fname and tex_root.is_dir()):
                return None
            hits = list(tex_root.rglob(fname))
            return hits[0] if hits else None

        bc_path = _find_tex(channels.get("base_color"))
        if bc_path:
            tex = import_texture(bc_path, tex_dest)
            if tex:
                node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, -180)
                node.texture = tex
                MEL.connect_material_property(node, "RGB", unreal.MaterialProperty.MP_BASE_COLOR)
        else:
            c = mat_rec.get("base_color", [0.5, 0.5, 0.5])
            node = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, -380, -180)
            node.set_editor_property("constant", unreal.LinearColor(float(c[0]), float(c[1]), float(c[2]), 1.0))
            MEL.connect_material_property(node, "", unreal.MaterialProperty.MP_BASE_COLOR)

        r_path = _find_tex(channels.get("roughness"))
        if r_path:
            tex = import_texture(r_path, tex_dest)
            if tex:
                tex.set_editor_property("srgb", False)
                node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, 40)
                node.texture = tex
                MEL.connect_material_property(node, "R", unreal.MaterialProperty.MP_ROUGHNESS)
        else:
            rnode = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -380, 40)
            rnode.set_editor_property("r", float(mat_rec.get("roughness", 0.9)))
            MEL.connect_material_property(rnode, "", unreal.MaterialProperty.MP_ROUGHNESS)

        n_path = _find_tex(channels.get("normal"))
        if n_path:
            tex = import_texture(n_path, tex_dest, is_normal=True, flip_green=bool(mat_rec.get("normal_green_flip")))
            if tex:
                node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, 260)
                node.texture = tex
                node.sampler_type = unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL
                MEL.connect_material_property(node, "RGB", unreal.MaterialProperty.MP_NORMAL)

        MEL.recompile_material(asset)
        EAL.save_loaded_asset(asset)
        built[mid] = asset
    return built


def apply_truth(actor, mesh_actor, material=None, components=None):
    mesh_actor.set_actor_label(f"Argus_{actor['id']}")
    comps = components or mesh_actor.get_components_by_class(unreal.StaticMeshComponent)
    for comp in comps:
        comp.set_render_custom_depth(True)
        comp.set_custom_depth_stencil_value(int(actor["stencil"]))
        comp.set_custom_primitive_data_float(0, float(actor["instance_id"] & 255) / 255.0)
        comp.set_custom_primitive_data_float(1, float((actor["instance_id"] >> 8) & 255) / 255.0)
        comp.set_custom_primitive_data_float(2, float((actor["instance_id"] >> 16) & 255) / 255.0)
        if material is not None:
            for slot in range(max(1, comp.get_num_materials())):
                comp.set_material(slot, material)
    tags = [str(t) for t in mesh_actor.tags
            if not str(t).startswith(("argus_instance_id:", "argus_semantic_class:"))]
    mesh_actor.tags = tags + [
        f"argus_instance_id:{actor['instance_id']}",
        f"argus_semantic_class:{actor['semantic_class']}",
    ]


def spawn_actor(rec, materials):
    g = rec["geometry"]
    mesh = None
    baked = bool(rec.get("mesh_baked_world"))
    if rec.get("mesh_file"):
        mesh = import_obj_mesh(rec["id"], rec["mesh_file"])
    elif rec["kind"] == "asset":
        mesh = import_gltf_mesh(g["asset_id"])
    elif rec["kind"] == "primitive" and g["shape"] in ("box", "cylinder"):
        mesh = EAL.load_asset("/Engine/BasicShapes/Cube" if g["shape"] == "box" else "/Engine/BasicShapes/Cylinder")
    if not mesh:
        unreal.log_warning(f"Argus: could not load mesh for {rec['id']} ({rec['kind']})")
        return None
    loc = unreal.Vector(0.0, 0.0, 0.0) if baked else vec(rec["position_ue_cm"])
    orientation = unreal.Rotator(0.0, 0.0, 0.0) if baked else rot(rec["rotation_ue_wxyz"])
    actor = EAA.spawn_actor_from_class(unreal.StaticMeshActor, loc, orientation)
    actor.static_mesh_component.set_static_mesh(mesh)
    if not baked:
        s = rec["scale_ir"]
        if rec["kind"] == "primitive":
            dims = g["size"] if g["shape"] == "box" else (2 * g["radius"], 2 * g["radius"], g["height"])
            actor.set_actor_scale3d(unreal.Vector(dims[0] * s[0], dims[1] * s[1], dims[2] * s[2]))
        else:
            actor.set_actor_scale3d(unreal.Vector(float(s[0]), float(s[1]), float(s[2])))
    # Keep original PBR materials on imported glTF assets; apply IR material to primitives/procedural meshes.
    mat = None if rec["kind"] == "asset" else materials.get(rec.get("material"))
    apply_truth(rec, actor, material=mat)
    return actor


def spawn_environment():
    env = M.get("environment") or {}
    sky = env.get("sky") or {}
    hdri_id = sky.get("hdri_asset_id")
    hdri_file = sky.get("hdri_file")
    sky_actor = EAA.spawn_actor_from_class(unreal.SkyLight, unreal.Vector(0, 0, 500), unreal.Rotator())
    sky_actor.set_actor_label("Argus_SkyLight")
    if hdri_id and hdri_file:
        hits = list((ROOT / "assets" / hdri_id).rglob(hdri_file)) if (ROOT / "assets" / hdri_id).is_dir() else []
        if hits:
            _import_file(hits[0], f"/Game/Argus/HDRI/{hdri_id}")
            cube = _first_asset_of(f"/Game/Argus/HDRI/{hdri_id}", unreal.TextureCube)
            if cube:
                comp = sky_actor.light_component
                comp.set_editor_property("source_type", unreal.SkyLightSourceType.SLS_SPECIFIED_CUBEMAP)
                comp.set_editor_property("cubemap", cube)
    lights = env.get("lights") or []
    if not lights:
        sun = EAA.spawn_actor_from_class(unreal.DirectionalLight, unreal.Vector(0, 0, 1000), unreal.Rotator(-50, 140, 0))
        sun.set_actor_label("Argus_DefaultSun")
        return
    cls_map = {
        "directional": unreal.DirectionalLight,
        "point": unreal.PointLight,
        "area": unreal.RectLight,
    }
    for li in lights:
        lcls = cls_map.get(li["kind"], unreal.PointLight)
        la = EAA.spawn_actor_from_class(lcls, vec(li["position_ue_cm"]), rot(li["rotation_ue_wxyz"]))
        la.set_actor_label(f"ArgusLight_{li['id']}")
        comp = la.light_component
        c = li.get("color", [1.0, 1.0, 1.0])
        comp.set_editor_property("intensity", float(li.get("energy", 4.0)))
        comp.set_editor_property("light_color", unreal.Color(int(c[0] * 255), int(c[1] * 255), int(c[2] * 255), 255))


def build_semantic_pp_material():
    """Post-process: CustomStencil -> exact uint8 stencil ID (0=bg, 1..249=class, 250=unknown)."""
    path = "/Game/Argus/Materials/M_ArgusSemantic"
    if EAL.does_asset_exist(path):
        return EAL.load_asset(path)
    asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        "M_ArgusSemantic", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
    )
    _set_post_process_domain(asset)
    scene = MEL.create_material_expression(asset, unreal.MaterialExpressionSceneTexture, -420, 0)
    scene.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_CUSTOM_STENCIL)
    custom = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, -160, 0)
    custom.inputs = [unreal.CustomInput(input_name="stencil")]
    valid = ",".join(str(int(c["stencil"])) for c in M["strategy"]["semantic"]["classes"])
    custom.code = (
        "int s = int(round(stencil));\n"
        "if (s <= 0) return float3(0.0, 0.0, 0.0);\n"
        f"const int valid[] = {{{valid}}};\n"
        f"for (int i = 0; i < {len(M['strategy']['semantic']['classes'])}; ++i) {{\n"
        "    if (s == valid[i]) { float v = float(s) / 255.0; return float3(v, v, v); }\n"
        "}\n"
        "float u = 250.0 / 255.0;\n"
        "return float3(u, u, u);"
    )
    _set_custom_output_type(custom, "float3")
    MEL.connect_material_expressions(scene, "Color", custom, "stencil")
    MEL.connect_material_property(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def build_instance_material():
    """Unlit surface material reading CustomPrimitiveData[0..2] -> exact RGB24 instance ID."""
    path = "/Game/Argus/Materials/M_ArgusInstance"
    if EAL.does_asset_exist(path):
        return EAL.load_asset(path)
    asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        "M_ArgusInstance", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
    )
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    p = MEL.create_material_expression(asset, unreal.MaterialExpressionVectorParameter, -320, 0)
    p.set_editor_property("parameter_name", "ArgusInstanceRGB")
    p.set_editor_property("use_custom_primitive_data", True)
    p.set_editor_property("primitive_data_index", 0)
    MEL.connect_material_property(p, "RGB", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def build_depth_pp_material():
    """Post-process: PPI_SCENE_DEPTH (cm) / 100.0 -> z_buffer_meters; sky (>=2000 m) -> -1.0 sentinel."""
    path = "/Game/Argus/Materials/M_ArgusDepth"
    if EAL.does_asset_exist(path):
        return EAL.load_asset(path)
    asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        "M_ArgusDepth", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
    )
    _set_post_process_domain(asset)
    scene = MEL.create_material_expression(asset, unreal.MaterialExpressionSceneTexture, -420, 0)
    scene.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_SCENE_DEPTH)
    custom = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, -160, 0)
    custom.inputs = [unreal.CustomInput(input_name="depth_cm")]
    custom.code = (
        "float z_m = depth_cm * 0.01;\n"
        "if (z_m <= 0.0 || z_m >= 2000.0) return float3(-1.0, -1.0, -1.0);\n"
        "return float3(z_m, z_m, z_m);"
    )
    _set_custom_output_type(custom, "float3")
    MEL.connect_material_expressions(scene, "Color", custom, "depth_cm")
    MEL.connect_material_property(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def main():
    materials = build_pbr_materials()
    spawned = 0
    for rec in M["actors"]:
        if spawn_actor(rec, materials) is not None:
            spawned += 1
    spawn_environment()
    build_semantic_pp_material()
    build_instance_material()
    build_depth_pp_material()
    unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True)
    unreal.log(f"Argus: spawned {spawned}/{len(M['actors'])} actors; truth materials ready for capture")


if __name__ == "__main__":
    main()
