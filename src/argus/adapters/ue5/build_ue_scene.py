"""Argus UE5 editor builder (M4b runtime; pure stdlib + unreal, zero external Python deps).

Creates /Game/Argus/Maps/ArgusWorld, imports glTF assets and baked LH-cm OBJ procedural
meshes (heightfield & prism), builds PBR materials (with OpenGL->DirectX green-channel
inversion), HDRI/lights, and creates the three truth materials (semantic / instance / depth).
Verified on real UE 5.8.3.
"""
import json
import os
from pathlib import Path
import unreal

ROOT = Path(__file__).resolve().parent
M = json.loads((ROOT / "ue_manifest.json").read_text("utf-8"))
EAL = unreal.EditorAssetLibrary
EAA = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
LES = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
MEL = unreal.MaterialEditingLibrary
def _map_path() -> str:
    """Keep M7 maps isolated while retaining the M4b fallback name."""
    world_id = str(M.get("world_id") or "ArgusWorld")
    safe = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in world_id)
    return f"/Game/Argus/Maps/{safe or 'ArgusWorld'}"


MAP_PATH = _map_path()


def vec(a):
    return unreal.Vector(float(a[0]), float(a[1]), float(a[2]))


def rot(q):
    return unreal.Quat(x=float(q[1]), y=float(q[2]), z=float(q[3]), w=float(q[0])).rotator()


def _connect_prop(node, out_name: str, prop) -> None:
    if MEL.connect_material_property(node, out_name, prop):
        return
    if out_name and MEL.connect_material_property(node, "", prop):
        return
    raise RuntimeError(f"Argus: failed to connect {node.get_name()}.{out_name!r} -> {prop}")


def _connect_expr(a, out_name: str, b, in_name: str) -> None:
    if MEL.connect_material_expressions(a, out_name, b, in_name):
        return
    if out_name and MEL.connect_material_expressions(a, "", b, in_name):
        return
    raise RuntimeError(f"Argus: failed to connect {a.get_name()}.{out_name!r} -> {b.get_name()}.{in_name!r}")


def _finish_compilation() -> None:
    lib = getattr(unreal, "AutomationUtilsBlueprintLibrary", None)
    if lib is not None and hasattr(lib, "finish_all_asset_compilation"):
        lib.finish_all_asset_compilation()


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
    for loc_name in ("BL_SCENE_COLOR_AFTER_TONEMAPPING", "BL_REPLACING_TONEMAPPER"):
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


def _all_assets_of(dest_dir: str, cls):
    if not EAL.does_directory_exist(dest_dir):
        return []
    out = []
    for path in sorted(EAL.list_assets(dest_dir, recursive=True, include_folder=False)):
        asset = EAL.load_asset(path)
        if isinstance(asset, cls):
            out.append(asset)
    return out


def _first_asset_of(dest_dir: str, cls):
    hits = _all_assets_of(dest_dir, cls)
    return hits[0] if hits else None


VEGETATION_ASSET_HINTS = ("fir_sapling", "pine_sapling", "tree_small", "shrub_", "grass_")


def _enable_foliage_two_sided(meshes: list) -> None:
    """Enable two-sided leaf materials when UE exposes editable interfaces."""
    changed = 0
    for mesh in meshes:
        try:
            static_materials = mesh.get_editor_property("static_materials")
        except Exception:
            static_materials = []
        for slot in static_materials or []:
            try:
                mat = slot.get_editor_property("material_interface")
                if mat is None:
                    continue
                mat.set_editor_property("two_sided", True)
                EAL.save_loaded_asset(mat)
                changed += 1
            except Exception:
                continue
    if changed:
        unreal.log(f"Argus: foliage two-sided materials enabled={changed}")


def import_gltf_meshes(aid: str, cache: dict):
    if aid in cache:
        return cache[aid]
    dest = f"/Game/Argus/Assets/{aid}"
    existing = _all_assets_of(dest, unreal.StaticMesh)
    if existing:
        if any(hint in aid.lower() for hint in VEGETATION_ASSET_HINTS):
            _enable_foliage_two_sided(existing)
        cache[aid] = existing
        return existing
    strategy = next((a for a in M["strategy"]["assets"] if a["asset_id"] == aid), None)
    rel = (strategy or {}).get("mesh_rel_path")
    if not rel:
        cache[aid] = []
        return []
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
    meshes = _all_assets_of(dest, unreal.StaticMesh)
    if any(hint in aid.lower() for hint in VEGETATION_ASSET_HINTS):
        _enable_foliage_two_sided(meshes)
    cache[aid] = meshes
    return meshes


def import_gltf_mesh(aid: str, cache: dict):
    meshes = import_gltf_meshes(aid, cache)
    return meshes[0] if meshes else None


def import_obj_mesh(actor_id: str, mesh_file: str, mesh_cache=None):
    # M7 may point many actors at one normalized OBJ. Cache by file path so UE
    # imports the shared StaticMesh exactly once while each actor keeps its ID.
    cache_key = str(mesh_file)
    if mesh_cache is not None and cache_key in mesh_cache:
        return mesh_cache[cache_key]
    source = ROOT / mesh_file
    if not source.is_file():
        unreal.log_warning(f"Argus: procedural OBJ {source} missing")
        return None
    dest = f"/Game/Argus/Procedural/{Path(mesh_file).stem}"
    if not os.environ.get("ARGUS_REIMPORT_PROCEDURAL"):
        existing = _first_asset_of(dest, unreal.StaticMesh)
        if existing is not None:
            if mesh_cache is not None:
                mesh_cache[cache_key] = existing
            return existing
    _import_file(source, dest, replace=True)
    mesh = _first_asset_of(dest, unreal.StaticMesh)
    if mesh_cache is not None:
        mesh_cache[cache_key] = mesh
    return mesh


def import_texture(source: Path, dest_dir: str, is_normal=False, flip_green=False):
    if not source.is_file():
        return None
    existing = EAL.load_asset(f"{dest_dir}/{source.stem}") if EAL.does_asset_exist(f"{dest_dir}/{source.stem}") else None
    if existing is None:
        _import_file(source, dest_dir)
    tex = existing or (EAL.load_asset(f"{dest_dir}/{source.stem}") if EAL.does_asset_exist(f"{dest_dir}/{source.stem}") else _first_asset_of(dest_dir, unreal.Texture2D))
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
            asset = EAL.load_asset(path)
            MEL.delete_all_material_expressions(asset)
        else:
            asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                f"M_{mid}", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
            )
        try:
            asset.set_editor_property("two_sided", True)
        except Exception:
            pass
        pbr_id = mat_rec.get("pbr_asset_id")
        channels = mat_rec.get("pbr_channels") or {}
        tex_root = ROOT / "assets" / pbr_id if pbr_id else None
        tex_dest = f"/Game/Argus/Textures/{pbr_id}" if pbr_id else ""
        uv_scale = mat_rec.get("uv_scale_m", [1.0, 1.0])
        # OBJ ``vt`` coordinates are authored in IR metres.  UE imports the
        # mesh as centimetres, while texture tiling is a world/material
        # concern.  Do not convert the manifest's metre tile size a second
        # time here.  The previous ``* 100`` made a 2 m tile effectively
        # 200 m and rendered PBR surfaces as a flat colour.
        uv_u = 1.0 / max(float(uv_scale[0] if uv_scale else 1.0), 1e-6)
        uv_v = 1.0 / max(float(uv_scale[1] if uv_scale else 1.0), 1e-6)

        def _coords(x, y):
            tc = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureCoordinate, x, y)
            # UE 5.8 exposes TextureCoordinate's tiling fields inconsistently
            # through Python.  Scale the UV explicitly in the graph so the
            # material remains portable and the manifest's metre tile size is
            # still honored.
            scale = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, x + 120, y)
            scale.set_editor_property("r", float((uv_u + uv_v) * 0.5))
            mul = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, x + 240, y)
            _connect_expr(tc, "", mul, "A")
            _connect_expr(scale, "", mul, "B")
            return mul

        def _linear_sampler(node):
            value = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR
            node.set_editor_property("sampler_type", value)
            # UE 5.8 exposes this property through both the reflected setter
            # and the Python attribute.  Set both so the serialized node and
            # the in-memory compiler agree.
            node.sampler_type = value

        def _find_tex(fname):
            if not (tex_root and fname and tex_root.is_dir()):
                return None
            hits = list(tex_root.rglob(fname))
            return hits[0] if hits else None

        bc_path = _find_tex(channels.get("base_color"))
        if bc_path:
            tex = import_texture(bc_path, tex_dest)
            if tex:
                base_node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, -180)
                base_node.texture = tex
                _connect_expr(_coords(-600, -180), "", base_node, "UVs")
                tint = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, -160, -260)
                c = mat_rec.get("base_color", [1.0, 1.0, 1.0])
                tint.set_editor_property("constant", unreal.LinearColor(float(c[0]), float(c[1]), float(c[2]), 1.0))
                mix = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 80, -180)
                _connect_expr(base_node, "RGB", mix, "A")
                _connect_expr(tint, "", mix, "B")
                _connect_prop(mix, "", unreal.MaterialProperty.MP_BASE_COLOR)
                base_node = mix
        else:
            c = mat_rec.get("base_color", [0.5, 0.5, 0.5])
            base_node = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, -380, -180)
            base_node.set_editor_property("constant", unreal.LinearColor(float(c[0]), float(c[1]), float(c[2]), 1.0))
            _connect_prop(base_node, "", unreal.MaterialProperty.MP_BASE_COLOR)

        r_path = _find_tex(channels.get("roughness"))
        if r_path:
            tex = import_texture(r_path, tex_dest)
            if tex:
                tex.set_editor_property("srgb", False)
                EAL.save_loaded_asset(tex)
                node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, 40)
                node.texture = tex
                _linear_sampler(node)
                _connect_expr(_coords(-600, 40), "", node, "UVs")
                _connect_prop(node, "R", unreal.MaterialProperty.MP_ROUGHNESS)
        else:
            rnode = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -380, 40)
            rnode.set_editor_property("r", float(mat_rec.get("roughness", 0.9)))
            _connect_prop(rnode, "", unreal.MaterialProperty.MP_ROUGHNESS)

        n_path = _find_tex(channels.get("normal"))
        if n_path:
            tex = import_texture(n_path, tex_dest, is_normal=True, flip_green=bool(mat_rec.get("normal_green_flip")))
            if tex:
                node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, 260)
                node.texture = tex
                node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
                _connect_expr(_coords(-600, 260), "", node, "UVs")
                _connect_prop(node, "RGB", unreal.MaterialProperty.MP_NORMAL)

        MEL.recompile_material(asset)
        EAL.save_loaded_asset(asset)
        built[mid] = asset
    return built


def build_water_material():
    """Build the M7 low-roughness water material from manifest parameters."""
    cfg = M.get("water_material") or {}
    path = "/Game/Argus/Materials/M_ArgusWater"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        MEL.delete_all_material_expressions(asset)
    else:
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            "M_ArgusWater", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
        )
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    base = cfg.get("base_color", [0.03, 0.18, 0.24])
    c = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, -420, -120)
    c.set_editor_property("constant", unreal.LinearColor(float(base[0]), float(base[1]), float(base[2]), 1.0))
    _connect_prop(c, "", unreal.MaterialProperty.MP_BASE_COLOR)
    rough = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -420, 40)
    rough.set_editor_property("r", float(cfg.get("roughness", 0.06)))
    _connect_prop(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    spec = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -420, 200)
    spec.set_editor_property("r", float(cfg.get("specular", 0.90)))
    _connect_prop(spec, "", unreal.MaterialProperty.MP_SPECULAR)
    # A tightly tiled CC0 normal map provides small-scale ripples without
    # turning the river into a flat plastic sheet.  The source is bundled by
    # the normal PBR catalog path, so this remains deterministic and local.
    normal_candidates = sorted(
        p for p in ROOT.joinpath("assets").glob("*/*")
        if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".tga", ".exr"}
        and any(k in p.name.lower() for k in ("normal", "nor_gl", "nor_dx"))
    )
    if normal_candidates:
        ntex = import_texture(normal_candidates[0], "/Game/Argus/Textures/Water", is_normal=True)
        if ntex:
            nnode = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -420, 300)
            nnode.texture = ntex
            nnode.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
            tc = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureCoordinate, -620, 300)
            scale = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -500, 300)
            scale.set_editor_property("r", 8.0)
            uv_mul = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, -360, 300)
            _connect_expr(tc, "", uv_mul, "A")
            _connect_expr(scale, "", uv_mul, "B")
            _connect_expr(uv_mul, "", nnode, "UVs")
            _connect_prop(nnode, "RGB", unreal.MaterialProperty.MP_NORMAL)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def build_terrain_splat_material():
    """Build the four-channel terrain blend from the exported M10 weight map."""
    cfg = M.get("terrain_splatmap") or {}
    rel = cfg.get("file")
    if not rel:
        return None
    source = ROOT / rel
    if not source.is_file():
        raise RuntimeError(f"Argus: terrain splatmap missing: {source}")
    path = "/Game/Argus/Materials/M_ArgusTerrainSplat"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        MEL.delete_all_material_expressions(asset)
    else:
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            "M_ArgusTerrainSplat", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
        )
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    tex = import_texture(source, "/Game/Argus/Textures/Terrain", is_normal=False)
    if tex is None:
        raise RuntimeError(f"Argus: failed to import terrain splatmap: {source}")
    try:
        tex.set_editor_property("srgb", False)
        EAL.save_loaded_asset(tex)
    except Exception:
        pass
    tc = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureCoordinate, -900, 60)
    # Procedural OBJ exporters use metric planar UVs.  The terrain spans
    # roughly 800 m, so normalize those coordinates into the splat texture's
    # [0, 1] domain instead of repeating a 1 m map hundreds of times.
    terrain = next((a for a in M.get("actors", []) if a.get("kind") == "heightfield"), {})
    extent = terrain.get("geometry", {}).get("size", [800.0, 800.0])
    uv_extent = max(float(extent[0]), float(extent[1]), 1.0)
    uv_mul = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, -820, 60)
    uv_factor = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -1020, 180)
    uv_factor.set_editor_property("r", 1.0 / uv_extent)
    uv_add = MEL.create_material_expression(asset, unreal.MaterialExpressionAdd, -650, 60)
    uv_offset = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -820, 220)
    uv_offset.set_editor_property("r", 0.5)
    _connect_expr(tc, "", uv_mul, "A")
    _connect_expr(uv_factor, "", uv_mul, "B")
    _connect_expr(uv_mul, "", uv_add, "A")
    _connect_expr(uv_offset, "", uv_add, "B")
    sample = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -680, 60)
    sample.texture = tex
    _linear = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR
    sample.set_editor_property("sampler_type", _linear)
    sample.sampler_type = _linear
    _connect_expr(uv_add, "", sample, "UVs")

    def color(x, y, rgb):
        n = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, x, y)
        n.set_editor_property("constant", unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0))
        return n

    def lerp(a, b, alpha, x, y):
        n = MEL.create_material_expression(asset, unreal.MaterialExpressionLinearInterpolate, x, y)
        _connect_expr(a, "", n, "A")
        _connect_expr(b, "", n, "B")
        _connect_expr(sample, alpha, n, "Alpha")
        return n

    meadow = color(-420, -220, (0.34, 0.54, 0.22))
    forest = color(-420, -80, (0.16, 0.30, 0.18))
    wet = color(-420, 60, (0.24, 0.30, 0.24))
    rock = color(-420, 200, (0.42, 0.38, 0.34))
    a = lerp(meadow, forest, "G", -140, -150)
    b = lerp(a, wet, "B", 80, -40)
    c = lerp(b, rock, "A", 300, 80)
    _connect_prop(c, "", unreal.MaterialProperty.MP_BASE_COLOR)
    rough = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, 300, 260)
    rough.set_editor_property("r", 0.78)
    _connect_prop(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def apply_truth(actor, mesh_actor, material=None, components=None):
    mesh_actor.set_actor_label(f"Argus_{actor['id']}")
    comps = components or mesh_actor.get_components_by_class(unreal.StaticMeshComponent)
    iid = int(actor["instance_id"])
    rgb_vec = unreal.Vector(
        float(iid & 255) / 255.0,
        float((iid >> 8) & 255) / 255.0,
        float((iid >> 16) & 255) / 255.0,
    )
    for comp in comps:
        comp.set_render_custom_depth(True)
        comp.set_custom_depth_stencil_value(int(actor["stencil"]))
        comp.set_default_custom_primitive_data_vector3(0, rgb_vec)
        comp.set_custom_primitive_data_vector3(0, rgb_vec)
        if material is not None:
            for slot in range(max(1, comp.get_num_materials())):
                comp.set_material(slot, material)
    tags = [str(t) for t in mesh_actor.tags
            if not str(t).startswith(("argus_instance_id:", "argus_semantic_class:"))]
    mesh_actor.tags = tags + [
        f"argus_instance_id:{iid}",
        f"argus_semantic_class:{actor['semantic_class']}",
    ]


def spawn_decal(rec, materials):
    """Spawn an IR decal node as a UE DecalActor without requiring a mesh.

    The IR keeps decal geometry engine independent.  Catalog-backed decal
    materials are regular Material assets with decal domain configured by the
    scene builder.  Older manifests simply omit the node and take the normal
    StaticMeshActor path.
    """
    decal_cls = getattr(unreal, "DecalActor", None)
    decal_component_cls = getattr(unreal, "DecalComponent", None)
    if decal_cls is None or decal_component_cls is None:
        unreal.log_warning(f"Argus: UE5 DecalActor unavailable for {rec.get('id')}")
        return None
    loc = vec(rec.get("position_ue_cm", [0.0, 0.0, 0.0]))
    orientation = rot(rec.get("rotation_ue_wxyz", [1.0, 0.0, 0.0, 0.0]))
    actor = EAA.spawn_actor_from_class(decal_cls, loc, orientation)
    actor.set_actor_label(f"Argus_{rec['id']}")
    comp = actor.get_component_by_class(decal_component_cls)
    geom = rec.get("geometry") or {}
    size = geom.get("size") or geom.get("dimensions") or rec.get("scale_ir") or [1.0, 1.0, 0.05]
    try:
        comp.set_editor_property("decal_size", unreal.Vector(float(size[0]) * 100.0,
                                                               float(size[1]) * 100.0,
                                                               float(size[2]) * 100.0))
    except Exception:
        actor.set_actor_scale3d(unreal.Vector(float(size[0]), float(size[1]), float(size[2])))
    mat = materials.get(rec.get("material"))
    if mat is not None:
        try:
            comp.set_editor_property("decal_material", mat)
        except Exception:
            pass
    try:
        comp.set_editor_property("sort_order", int(geom.get("sort_order", 0)))
    except Exception:
        pass
    iid = int(rec.get("instance_id", 0))
    actor.tags = list(actor.tags) + [
        f"argus_instance_id:{iid}",
        f"argus_semantic_class:{rec.get('semantic_class', 'prop')}",
        "argus_decal:true",
    ]
    return actor


def spawn_actor(rec, materials, mesh_cache, dedup_cache=None, hidden=False):
    if rec.get("kind") == "decal" or "decal" in rec.get("tags", []):
        return spawn_decal(rec, materials)
    g = rec["geometry"]
    meshes = []
    baked = bool(rec.get("mesh_baked_world"))
    is_asset = rec["kind"] == "asset"
    if rec.get("mesh_file"):
        m = import_obj_mesh(rec["id"], rec["mesh_file"], dedup_cache)
        if m:
            meshes = [m]
    elif is_asset:
        meshes = import_gltf_meshes(g["asset_id"], mesh_cache)
        if not meshes:
            m = EAL.load_asset("/Engine/BasicShapes/Cube")
            meshes = [m] if m else []
            is_asset = False
    elif rec["kind"] == "primitive" and g["shape"] in ("box", "cylinder"):
        m = EAL.load_asset("/Engine/BasicShapes/Cube" if g["shape"] == "box" else "/Engine/BasicShapes/Cylinder")
        if m:
            meshes = [m]
    if not meshes:
        unreal.log_warning(f"Argus: could not load mesh for {rec['id']} ({rec['kind']})")
        return None
    loc = unreal.Vector(0.0, 0.0, 0.0) if baked else vec(rec["position_ue_cm"])
    orientation = unreal.Rotator(0.0, 0.0, 0.0) if baked else rot(rec["rotation_ue_wxyz"])
    scale_vec = unreal.Vector(1.0, 1.0, 1.0)
    if not baked:
        s = rec["scale_ir"]
        if rec["kind"] == "primitive":
            dims = g["size"] if g["shape"] == "box" else (2 * g["radius"], 2 * g["radius"], g["height"])
            scale_vec = unreal.Vector(dims[0] * s[0], dims[1] * s[1], dims[2] * s[2])
        elif is_asset:
            scale_vec = unreal.Vector(float(s[0]), float(s[1]), float(s[2]))
            # Align combined imported glTF bounding-box center to IR centered node position.
            try:
                boxes = [m.get_bounding_box() for m in meshes]
                min_x = min(b.min.x for b in boxes)
                max_x = max(b.max.x for b in boxes)
                min_y = min(b.min.y for b in boxes)
                max_y = max(b.max.y for b in boxes)
                min_z = min(b.min.z for b in boxes)
                max_z = max(b.max.z for b in boxes)
                bc = unreal.Vector(
                    (min_x + max_x) * 0.5 * float(s[0]),
                    (min_y + max_y) * 0.5 * float(s[1]),
                    (min_z + max_z) * 0.5 * float(s[2]),
                )
                q = rec["rotation_ue_wxyz"]
                uq = unreal.Quat(x=float(q[1]), y=float(q[2]), z=float(q[3]), w=float(q[0]))
                loc = loc - uq.rotate_vector(bc)
            except Exception:
                pass
        else:
            scale_vec = unreal.Vector(float(s[0]), float(s[1]), float(s[2]))

    mat = None if is_asset else materials.get(rec.get("material"))
    if mat is None and ("water" in rec.get("tags", []) or rec.get("semantic_class") == "water"):
        mat = materials.get("__water__")
    root_actor = None
    for idx, mesh in enumerate(meshes):
        actor = EAA.spawn_actor_from_class(unreal.StaticMeshActor, loc, orientation)
        actor.static_mesh_component.set_static_mesh(mesh)
        if not baked:
            actor.set_actor_scale3d(scale_vec)
        apply_truth(rec, actor, material=mat)
        if hidden:
            try:
                actor.set_actor_hidden_in_game(True)
                actor.set_is_temporarily_hidden_in_editor(True)
            except Exception:
                pass
        if idx == 0:
            root_actor = actor
        else:
            actor.set_actor_label(f"Argus_{rec['id']}_part{idx}")
    return root_actor


def spawn_environment():
    env = M.get("environment") or {}
    sky = env.get("sky") or {}
    hdri_id = sky.get("hdri_asset_id")
    hdri_file = sky.get("hdri_file")
    if hasattr(unreal, "SkyAtmosphere"):
        atmo = EAA.spawn_actor_from_class(unreal.SkyAtmosphere, unreal.Vector(0, 0, 0), unreal.Rotator())
        atmo.set_actor_label("Argus_SkyAtmosphere")
    if hasattr(unreal, "ExponentialHeightFog"):
        fog_actor = EAA.spawn_actor_from_class(unreal.ExponentialHeightFog, unreal.Vector(0, 0, 0), unreal.Rotator())
        fog_actor.set_actor_label("Argus_DistantHaze")
        try:
            fog_actor.component.set_editor_property("fog_density", 0.00015)
            fog_actor.component.set_editor_property("fog_height_falloff", 0.2)
        except Exception:
            pass
    sky_actor = EAA.spawn_actor_from_class(unreal.SkyLight, unreal.Vector(0, 0, 500), unreal.Rotator())
    sky_actor.set_actor_label("Argus_SkyLight")
    sky_comp = sky_actor.light_component
    try:
        sky_comp.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
    except Exception:
        pass
    for prop, value in (
        ("real_time_capture", True),
        ("lower_hemisphere_is_black", False),
        ("lower_hemisphere_color", unreal.LinearColor(0.32, 0.34, 0.30, 1.0)),
    ):
        try:
            sky_comp.set_editor_property(prop, value)
        except Exception as exc:
            unreal.log_warning(f"Argus: SkyLight property {prop} unavailable: {exc}")
    sky_comp.set_editor_property("intensity", 2.2)
    if hdri_id and hdri_file:
        hits = list((ROOT / "assets" / hdri_id).rglob(hdri_file)) if (ROOT / "assets" / hdri_id).is_dir() else []
        if hits:
            _import_file(hits[0], f"/Game/Argus/HDRI/{hdri_id}")
            cube = _first_asset_of(f"/Game/Argus/HDRI/{hdri_id}", unreal.TextureCube)
            if cube:
                unreal.log(f"Argus: imported HDRI cubemap {cube.get_path_name()} for captured-scene sky")
    # UE5.8's specified-cubemap and realtime-capture modes conflict. Use the
    # captured scene path with SkyAtmosphere so the movable skylight receives
    # a valid hemispherical irradiance cache after the compile barrier.
    try:
        sky_comp.set_editor_property("source_type", unreal.SkyLightSourceType.SLS_CAPTURED_SCENE)
        sky_comp.set_editor_property("real_time_capture", True)
    except Exception as exc:
        raise RuntimeError(f"Argus: cannot configure captured-scene SkyLight: {exc}") from exc
    def _spawn_fill(label: str, azimuth: float, pitch: float, color: tuple[int, int, int], intensity: float):
        actor = EAA.spawn_actor_from_class(
            unreal.DirectionalLight, unreal.Vector(0, 0, 1000),
            unreal.Rotator(roll=0.0, pitch=-float(pitch), yaw=float(azimuth) % 360.0),
        )
        actor.set_actor_label(label)
        comp = actor.light_component
        comp.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
        comp.set_editor_property("cast_shadows", False)
        comp.set_editor_property("intensity", float(intensity))
        comp.set_editor_property("light_color", unreal.Color(*color, 255))
        return actor

    azimuth = float(sky.get("sun_azimuth_deg", 140.0))
    _spawn_fill("Argus_SkyFill_Cool", azimuth + 180.0, 50.0, (184, 214, 255), 1.6)
    _spawn_fill("Argus_GroundBounce_Warm", azimuth + 90.0, 25.0, (220, 208, 185), 0.75)

    lights = env.get("lights") or []
    if not lights:
        az = float(sky.get("sun_azimuth_deg", 140.0))
        el = float(sky.get("sun_elevation_deg", 45.0))
        # UE Python Rotator signature is (roll, pitch, yaw); negative pitch aims downward.
        sun = EAA.spawn_actor_from_class(
            unreal.DirectionalLight,
            unreal.Vector(0, 0, 1000),
            unreal.Rotator(roll=0.0, pitch=-el, yaw=az),
        )
        sun.set_actor_label("Argus_DefaultSun")
        try:
            sun.light_component.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
            sun.light_component.set_editor_property("atmosphere_sun_light", True)
        except Exception:
            pass
        sun.light_component.set_editor_property("intensity", 5.0)
        return sky_actor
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
    return sky_actor


def build_semantic_pp_material():
    """Post-process: CustomStencil -> exact uint8 stencil ID (0=bg, 1..249=class, 250=unknown)."""
    path = "/Game/Argus/Materials/M_ArgusSemantic"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        MEL.delete_all_material_expressions(asset)
    else:
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            "M_ArgusSemantic", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
        )
    _set_post_process_domain(asset)
    scene = MEL.create_material_expression(asset, unreal.MaterialExpressionSceneTexture, -420, 0)
    scene.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_CUSTOM_STENCIL)
    custom = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, -160, 0)
    cin = unreal.CustomInput()
    cin.set_editor_property("input_name", "Stencil")
    custom.set_editor_property("inputs", [cin])
    cases = "\n".join(
        f"    case {int(c['stencil'])}: v = {int(c['stencil']) / 255.0:.6f}; break;"
        for c in M["strategy"]["semantic"]["classes"]
    )
    custom.set_editor_property(
        "code",
        "int s = (int)(Stencil.r + 0.5);\n"
        "float v = 250.0 / 255.0;\n"
        "switch (s)\n"
        "{\n"
        "    case 0: v = 0.0; break;\n"
        f"{cases}\n"
        "    default: break;\n"
        "}\n"
        "return float3(v, v, v);",
    )
    _set_custom_output_type(custom, "float3")
    _connect_expr(scene, "", custom, "Stencil")
    _connect_prop(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def build_instance_material():
    """Unlit emissive material writing CustomPrimitiveData[0..2] -> linear HDR SceneColor.

    Captured via SCS_SCENE_COLOR_HDR on RTF_RGBA32F EXR (bypasses 8-bit sRGB GBuffer
    quantization, lighting, exposure, and tonemapping so all 24-bit instance IDs are bit-exact).
    """
    path = "/Game/Argus/Materials/M_ArgusInstance"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        MEL.delete_all_material_expressions(asset)
    else:
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            "M_ArgusInstance", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
        )
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    channels = []
    for idx, suffix in enumerate(("R", "G", "B")):
        p = MEL.create_material_expression(asset, unreal.MaterialExpressionScalarParameter, -520, idx * 120)
        p.set_editor_property("parameter_name", f"ArgusInstance{suffix}")
        p.set_editor_property("default_value", 0.0)
        p.set_editor_property("use_custom_primitive_data", True)
        p.set_editor_property("primitive_data_index", idx)
        channels.append(p)
    rg = MEL.create_material_expression(asset, unreal.MaterialExpressionAppendVector, -240, 40)
    _connect_expr(channels[0], "", rg, "A")
    _connect_expr(channels[1], "", rg, "B")
    rgb = MEL.create_material_expression(asset, unreal.MaterialExpressionAppendVector, 0, 40)
    _connect_expr(rg, "", rgb, "A")
    _connect_expr(channels[2], "", rgb, "B")
    _connect_prop(rgb, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def build_depth_pp_material():
    """Post-process: PPI_SCENE_DEPTH (cm) / 100.0 -> z_buffer_meters; sky (>=2000 m) -> -1.0 sentinel."""
    path = "/Game/Argus/Materials/M_ArgusDepth"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        MEL.delete_all_material_expressions(asset)
    else:
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            "M_ArgusDepth", "/Game/Argus/Materials", unreal.Material, unreal.MaterialFactoryNew()
        )
    _set_post_process_domain(asset)
    scene = MEL.create_material_expression(asset, unreal.MaterialExpressionSceneTexture, -420, 0)
    scene.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_SCENE_DEPTH)
    custom = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, -160, 0)
    cin = unreal.CustomInput()
    cin.set_editor_property("input_name", "DepthCm")
    custom.set_editor_property("inputs", [cin])
    custom.set_editor_property(
        "code",
        "float z_m = DepthCm.r * 0.01;\n"
        "if (z_m <= 0.0 || z_m >= 2000.0) return float3(-1.0, -1.0, -1.0);\n"
        "return float3(z_m, z_m, z_m);",
    )
    _set_custom_output_type(custom, "float3")
    _connect_expr(scene, "", custom, "DepthCm")
    _connect_prop(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(asset)
    EAL.save_loaded_asset(asset)
    return asset


def _prepare_clean_level():
    """Ensure MAP_PATH is loaded and empty (idempotent across reruns)."""
    if EAL.does_asset_exist(MAP_PATH):
        LES.load_level(MAP_PATH)
        cleanup_types = [
            unreal.StaticMeshActor,
            unreal.Light,
            unreal.SkyLight,
            unreal.SceneCapture2D,
        ]
        # Decals are regular level actors and otherwise survive a same-world
        # rebuild, leaving stale road markings or stains in the next capture.
        decal_cls = getattr(unreal, "DecalActor", None)
        if decal_cls is not None:
            cleanup_types.append(decal_cls)
        cleanup_tuple = tuple(cleanup_types)
        for actor in list(EAA.get_all_level_actors()):
            if isinstance(actor, cleanup_tuple):
                EAA.destroy_actor(actor)
    else:
        LES.new_level(MAP_PATH)


def main():
    _prepare_clean_level()
    materials = build_pbr_materials()
    terrain_mat = build_terrain_splat_material()
    if terrain_mat is not None:
        materials["grass"] = terrain_mat
    materials["__water__"] = build_water_material()
    mesh_cache = {}
    dedup_cache = {}
    # Batches provide a single OBJ for static infrastructure. Actors still
    # iterate independently, preserving stencil and instance truth.
    batch_by_instance = {}
    for batch in M.get("infra_batches", []):
        mesh_file = batch.get("mesh_file") or batch.get("mesh_path") or batch.get("path")
        if not mesh_file:
            continue
        for iid in batch.get("instance_ids", batch.get("source_node_ids", [])):
            batch_by_instance[str(iid)] = mesh_file
    spawned = 0
    for rec in M["actors"]:
        rec = dict(rec)
        batch_mesh = batch_by_instance.get(str(rec.get("id")))
        if batch_mesh:
            # The representative is visible. Members remain real tagged UE
            # actors for instance/stencil bookkeeping but are hidden so the
            # merged world mesh is not rendered once per source node.
            if rec.get("infra_batch_member") or not rec.get("mesh_file"):
                rec["mesh_file"] = batch_mesh
                rec["mesh_baked_world"] = True
        if not rec.get("mesh_file") and batch_mesh:
            rec["mesh_file"] = batch_by_instance[str(rec["id"])]
            rec["mesh_baked_world"] = True
        if spawn_actor(rec, materials, mesh_cache, dedup_cache,
                       hidden=bool(rec.get("infra_batch_member"))) is not None:
            spawned += 1
    sky_actor = spawn_environment()
    build_semantic_pp_material()
    build_instance_material()
    build_depth_pp_material()
    _finish_compilation()
    # Cubemap and material compilation must complete before the movable sky
    # captures its irradiance.  Capturing earlier produces the all-black
    # indirect-light cache seen in the M7 review frames.
    try:
        sky_actor.light_component.recapture_sky()
    except Exception as exc:
        raise RuntimeError(f"Argus: SkyLight recapture failed after compilation: {exc}") from exc
    _finish_compilation()
    LES.save_current_level()
    unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True)
    unreal.log(f"ARGUS_UE5_BUILD_DONE spawned={spawned}/{len(M['actors'])} map={MAP_PATH}")


if __name__ == "__main__":
    main()
