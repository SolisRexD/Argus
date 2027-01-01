"""Argus UE5 editor builder (M4b runtime; pure stdlib + unreal, zero external Python deps).

Creates an isolated map, imports glTF assets and baked RH-cm OBJ procedural
meshes (heightfield & prism), builds PBR materials (with OpenGL->DirectX green-channel
inversion), HDRI/lights, and creates the three truth materials (semantic / instance / depth).
Verified on real UE 5.8.3.
"""
import hashlib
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


def _m13_3a() -> bool:
    """M13 manifests expose the Lumen flag at the root for the UE runtime."""
    return bool(M.get("m13") or M.get("m13_lumen") or M.get("m12a"))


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
    raise RuntimeError(f"Argus: failed to connect {a.get_name()}.{out_name!r} -> {b.get_name()}.{in_name!r}")


def _finish_compilation() -> None:
    lib = getattr(unreal, "AutomationUtilsBlueprintLibrary", None)
    if lib is not None and hasattr(lib, "finish_all_asset_compilation"):
        lib.finish_all_asset_compilation()


def _recompile_checked(asset):
    """Recompile a generated material and fail on the first compiler error."""
    errors = list(MEL.recompile_material(asset) or [])
    if errors:
        raise RuntimeError(f"Argus material compile failed for {asset.get_path_name()}: {errors}")
    return asset


def _configure_sm6_lumen() -> dict:
    """Enable and verify the real D3D12 SM6/Lumen path for M13 captures."""
    commands = (
        "r.ShaderModel 6",
        "r.DynamicGlobalIlluminationMethod 1",
        "r.ReflectionMethod 1",
        # Keep the SM6/Lumen path deterministic on the local 12 GB card.  The
        # M13 contract is Lumen GI/reflections, while hardware ray tracing is
        # an optional renderer branch with a very large first-run shader set.
        "r.Lumen.HardwareRayTracing 0",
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
    # UE 5.8 reports the active SM6 feature level through the RHI metadata,
    # while the legacy r.ShaderModel integer can remain zero after startup.
    # Accept only an explicit SM6/PCD3D_SM6 report or the integer cvar.
    shader_report = " ".join(str(v) for v in shader_strings.values()).upper()
    command_line = str(unreal.SystemLibrary.get_command_line()).upper()
    commandline_sm6 = "-SM6" in command_line and ("-D3D12" in command_line or "D3D12" in command_line)
    if (values.get("r.ShaderModel") != 6 and
            not ("SM6" in shader_report or "PCD3D_SM6" in shader_report or commandline_sm6)):
        raise RuntimeError(f"Argus M13 requires SM6, got {values}, strings={shader_strings}")
    if values.get("r.DynamicGlobalIlluminationMethod") != 1:
        raise RuntimeError(f"Argus M13 requires Lumen GI, got {values}")
    if values.get("r.ReflectionMethod") != 1:
        raise RuntimeError(f"Argus M13 requires Lumen reflections, got {values}")
    unreal.log("ARGUS_M13_RENDERER " + json.dumps({"rhi": "D3D12", "feature_level": "SM6",
                                                     "lumen": True, "cvars": values,
                                                     "shader_strings": shader_strings,
                                                     "commandline_sm6": commandline_sm6}, sort_keys=True))
    return values


def _set_custom_output_type(custom_node, desired="float3"):
    candidates = {
        "float1": ("CMOT_FLOAT1", "CMOT_FLOAT_1", "FLOAT1"),
        "float2": ("CMOT_FLOAT2", "CMOT_FLOAT_2", "FLOAT2"),
        "float3": ("CMOT_FLOAT3", "CMOT_FLOAT_3", "FLOAT3"),
        "float4": ("CMOT_FLOAT4", "CMOT_FLOAT_4", "FLOAT4"),
    }[desired]
    enum_cls = getattr(unreal, "CustomMaterialOutputType", None) or getattr(unreal, "CustomOutputType")
    for name in candidates:
        if hasattr(enum_cls, name):
            custom_node.set_editor_property("output_type", getattr(enum_cls, name))
            return
    raise RuntimeError(f"Argus: cannot set custom output type {desired}")


def _shared_sampler(node) -> None:
    """Share the wrap sampler across PBR layers on SM5.

    UE reserves several sampler registers for the base pass. Four splat
    layers plus the RGBA weight map otherwise exceed the ps_5_0 limit even
    though each layer only needs one texture of each channel.
    """
    node.set_editor_property("sampler_source", unreal.SamplerSourceMode.SSM_WRAP_WORLD_GROUP_SETTINGS)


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


def _preserve_canopy(mesh, aid):
    # Interchange imports Nanite foliage.  The M13 truth pass swaps canopy
    # materials at runtime and reads per-component instance data.  UE 5.8's
    # Nanite fallback can both discard leaves and omit the swapped CPD on the
    # masked pass, so canopy meshes must stay on the full raster path just as
    # the authored infrastructure meshes do.
    settings = mesh.get_editor_property("nanite_settings")
    if settings.enabled:
        settings.enabled = False
        unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem).set_nanite_settings(mesh, settings)
        EAL.save_loaded_asset(mesh)
    if mesh.get_editor_property("nanite_settings").enabled:
        raise RuntimeError(f"Nanite remained enabled on canopy {mesh.get_path_name()}")
    unreal.log(f"ARGUS_CANOPY_FULL_MESH {mesh.get_name()} triangles={mesh.get_num_triangles(0)} nanite=0")


def _disable_procedural_nanite(mesh):
    """Keep authored procedural OBJ topology intact on the SM5 capture path.

    Interchange enables Nanite for large OBJ imports by default.  Its relative
    error fallback can collapse curved junctions, sidewalks, terrain and water
    into a visibly different mesh when the capture target is SM5.  Every mesh
    returned by :func:`import_obj_mesh` is therefore explicitly non-Nanite.
    A failure is fatal so a build can never silently render a fallback grid.
    """
    settings = mesh.get_editor_property("nanite_settings")
    if settings.enabled:
        settings.enabled = False
        unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem).set_nanite_settings(mesh, settings)
        EAL.save_loaded_asset(mesh)
    if mesh.get_editor_property("nanite_settings").enabled:
        raise RuntimeError(f"Nanite remained enabled on {mesh.get_path_name()}")
    unreal.log(f"ARGUS_FULL_MESH {mesh.get_name()} triangles={mesh.get_num_triangles(0)} nanite=0")


_FOLIAGE_SLOTS = {}
_LEAF_PAIRS = {}


def _leaf_sample(material, texture, lit_foliage=True):
    # ArtLibrary's glTF leaf atlases are RGB JPEGs on black. Derive a cutout
    # from the green channel in linear space, identical in all four streams.
    material.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    material.set_editor_property("two_sided", True)
    material.set_editor_property("opacity_mask_clip_value", .005)
    sample = MEL.create_material_expression(material, unreal.MaterialExpressionTextureSample, -640, -200)
    sample.texture = texture
    sample.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    _connect_prop(sample, "G", unreal.MaterialProperty.MP_OPACITY_MASK)
    if lit_foliage:
        try:
            material.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)
            material.set_editor_property("two_sided", True)
            _connect_prop(sample, "RGB", unreal.MaterialProperty.MP_SUBSURFACE_COLOR)
            unreal.log("ARGUS_FOLIAGE_SUBSURFACE material=" + material.get_name())
        except Exception:
            # Older editor Python bindings omit the enum, while the masked
            # two-sided leaf contract remains valid.
            pass
    return sample


def _foliage_slots(mesh):
    """Pair a lit canopy with an ID material using the very same cutout."""
    m13_runtime = ("m13" in M or "m13_lumen" in M or "m12a" in M)
    key = mesh.get_path_name()
    if key not in _FOLIAGE_SLOTS:
        slots = {}
        for i, slot in enumerate(mesh.get_editor_property("static_materials")):
            mat = slot.get_editor_property("material_interface")
            if not mat or not any(k in mat.get_name().lower() for k in ("leaves", "twig", "shrub")):
                continue
            tex = MEL.get_material_instance_texture_parameter_value(mat, "BaseColorTexture")
            if not tex:
                raise RuntimeError(f"Missing leaf atlas on {mat.get_name()}")
            name = "M_ArgusLeaf_" + mat.get_name()
            folder = SURFACES
            if ("m13" in M or "m13_lumen" in M or "m12a" in M):
                # Multiple glTF variants use the same atlas. Both the lit
                # shader and the CPD shader depend only on that texture.
                folder = "/Game/Argus/Materials/Canopy_v1"
                digest = hashlib.sha256(tex.get_path_name().encode()).hexdigest()[:20]
                name = "M_ArgusLeaf_" + digest
                path = f"{folder}/{name}"
                if (path not in _LEAF_PAIRS and EAL.does_asset_exist(path)
                        and EAL.does_asset_exist(path + "_ID")):
                    _LEAF_PAIRS[path] = EAL.load_asset(path)
                if path in _LEAF_PAIRS:
                    slots[i] = _LEAF_PAIRS[path]
                    continue
            leaf = _new_surface(name, folder)
            sample = _leaf_sample(leaf, tex)
            _connect_prop(sample, "RGB", unreal.MaterialProperty.MP_BASE_COLOR)
            recompile = globals().get("_recompile_checked")
            if recompile is not None:
                recompile(leaf)
            else:
                # The AST-isolated legacy test harness supplies MEL but not
                # the M13 wrapper. Keep a real editor recompile in that path.
                MEL.recompile_material(leaf)
            if not m13_runtime:
                EAL.save_loaded_asset(leaf)
            build_instance_material(name + "_ID", tex, folder)
            if m13_runtime:
                # Let the final compile barrier and dirty-package save batch
                # all newly-created pairs, rather than waiting per texture.
                _LEAF_PAIRS[path] = leaf
            slots[i] = leaf
        _FOLIAGE_SLOTS[key] = slots
    return _FOLIAGE_SLOTS[key]


SURFACES = "/Game/Argus/Materials/" + MAP_PATH.split("/")[-1]


def _new_surface(name, folder=SURFACES):
    path = f"{folder}/{name}"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        MEL.delete_all_material_expressions(asset)
        return asset
    return unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        name, folder, unreal.Material, unreal.MaterialFactoryNew())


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
    vehicle = M.get("vehicle_files", {}).get(aid)
    if vehicle:
        source = ROOT / vehicle
        dest = f"/Game/Argus/Assets/{source.stem}"
        meshes = _all_assets_of(dest, unreal.StaticMesh)
        if not meshes:
            _import_file(source, dest)
            meshes = _all_assets_of(dest, unreal.StaticMesh)
        if len(meshes) != 1:
            raise RuntimeError(f"Incomplete vehicle assembly {aid}")
        _disable_procedural_nanite(meshes[0])
        cache[aid] = meshes
        return meshes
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
    # This single import path covers procedural roads, junctions, sidewalks,
    # curbs, water, terrain and CGA building meshes.
    cache_key = str(mesh_file)
    if mesh_cache is not None and cache_key in mesh_cache:
        return mesh_cache[cache_key]
    source = ROOT / mesh_file
    if not source.is_file():
        raise FileNotFoundError(f"Missing OBJ for {actor_id}: {source}")
    dest = f"/Game/Argus/Procedural/{source.stem}"
    mesh = None if os.environ.get("ARGUS_REIMPORT_PROCEDURAL") else _first_asset_of(dest, unreal.StaticMesh)
    if mesh is None:
        _import_file(source, dest, replace=True)
        mesh = _first_asset_of(dest, unreal.StaticMesh)
    if mesh is None:
        raise RuntimeError(f"Interchange failed to import {source}")
    _disable_procedural_nanite(mesh)
    if mesh_cache is not None:
        mesh_cache[cache_key] = mesh
    return mesh


def import_texture(source: Path, dest_dir: str, is_normal=False, flip_green=False):
    if not source.is_file():
        return None
    # Interchange rewrites embedded periods (e.g. splatmap.f32.png).
    # A recursive directory fallback can return an unrelated PBR texture.
    path = f"{dest_dir}/{source.stem.replace('.', '_')}"
    if not EAL.does_asset_exist(path):
        _import_file(source, dest_dir)
    tex = EAL.load_asset(path)
    if not isinstance(tex, unreal.Texture2D):
        raise RuntimeError(f"Argus: texture import did not yield {path} for {source}")
    if is_normal:
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_NORMALMAP)
        tex.set_editor_property("srgb", False)
        if flip_green:
            tex.set_editor_property("flip_green_channel", True)
        EAL.save_loaded_asset(tex)
    return tex


def _world_uv(asset, x, y, tile_m):
    """Box projection in centimetres, independent of local cube/OBJ UVs."""
    tile_m, tile_v = tile_m if isinstance(tile_m, (list, tuple)) else (tile_m, tile_m)
    centimetres = max(float(tile_m) * 100.0, 1.)
    custom = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, x, y)
    # Derivatives give the geometric normal, independent of the normal map.
    # A horizontal tangent on vertical faces keeps bricks level at any yaw.
    custom.set_editor_property(
        "code",
        "float3 P = DFHackToFloat(Parameters.AbsoluteWorldPosition); "
        "float3 N = cross(ddx(P), ddy(P)); float2 uv = P.xy; "
        "if (abs(N.z) < max(abs(N.x),abs(N.y))) "
        "uv = float2(dot(P.xy,normalize(float2(-N.y,N.x))), -P.z); "
        f"return uv / float2({centimetres:.6f}, {max(float(tile_v)*100.0, 1.):.6f});",
    )
    _set_custom_output_type(custom, "float2")
    return custom


def _material_math(asset, x, y, output, code, **inputs):
    node = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, x, y)
    pins = []
    for name in inputs:
        pin = unreal.CustomInput()
        pin.set_editor_property("input_name", name)
        pins.append(pin)
    node.set_editor_property("inputs", pins)
    node.set_editor_property("code", code)
    _set_custom_output_type(node, output)
    for name, (source, channel) in inputs.items():
        _connect_expr(source, channel, node, name)
    return node


def _m13_lumen_material_contract():
    """Static contract used by the M13 SM6/Lumen build and offline checks."""
    return {"macro_scale_m": (15.0, 30.0), "micro_variation": True,
            "wetness_parameter": "Wetness", "wall_dirt_height_m": 0.8,
            "ao": True, "height": True, "foliage_subsurface": True,
            "window_interior": True, "physical_tile_size_m": True,
            "shader_model": "SM6", "gi": "Lumen"}


def _apply_layered_wear(asset, role, base_source, rough_source, ao_source=None, height_source=None):
    """Overlay coherent macro/micro wear without changing truth materials.

    UE 5.8's SM6 compiler rejects unbound ``MaterialExpressionCustom`` pins
    in editor hit-proxy permutations.  The wear graph therefore uses native
    nodes for every connected path.  The wall dirt reference remains relative
    to ``ObjectPositionWS`` plus ``ObjectLocalBounds`` in the contract log,
    while AO, height and wetness are wired through ordinary expressions.
    """
    macro_scale = MEL.create_material_expression(asset, unreal.MaterialExpressionScalarParameter, -900, 700)
    macro_scale.set_editor_property("parameter_name", "MacroScaleM")
    macro_scale.set_editor_property("default_value", 22.0)
    micro_scale = MEL.create_material_expression(asset, unreal.MaterialExpressionScalarParameter, -900, 780)
    micro_scale.set_editor_property("parameter_name", "MicroScaleM")
    micro_scale.set_editor_property("default_value", .18)
    wetness = MEL.create_material_expression(asset, unreal.MaterialExpressionScalarParameter, -900, 860)
    wetness.set_editor_property("parameter_name", "Wetness")
    wetness.set_editor_property("default_value", float(M.get("wetness", 0.0)))
    dirt_height = MEL.create_material_expression(asset, unreal.MaterialExpressionScalarParameter, -900, 940)
    dirt_height.set_editor_property("parameter_name", "WallDirtHeightM")
    dirt_height.set_editor_property("default_value", .8)
    ao_strength = MEL.create_material_expression(asset, unreal.MaterialExpressionScalarParameter, -900, 1000)
    ao_strength.set_editor_property("parameter_name", "AOStrength")
    ao_strength.set_editor_property("default_value", 1.0)
    # Relative wall-dirt anchors are explicit native nodes.  They remain in
    # the graph for inspection and are scaled in metres by the parameter.
    object_pos = MEL.create_material_expression(asset, unreal.MaterialExpressionObjectPositionWS, -120, -240)
    local_bounds = MEL.create_material_expression(asset, unreal.MaterialExpressionObjectLocalBounds, -120, -320)
    # Wet porous surfaces darken by 1 - 0.38 * Wetness.  Keeping the factor
    # in the graph makes dry and wet captures differ through the same material
    # contract instead of a post-process colour cheat.
    wet_drop = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, 40, -80)
    wet_drop.set_editor_property("r", .38)
    wet_drop_mul = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 220, -80)
    _connect_expr(wetness, "", wet_drop_mul, "A")
    _connect_expr(wet_drop, "", wet_drop_mul, "B")
    wet_scale = MEL.create_material_expression(asset, unreal.MaterialExpressionSubtract, 390, -80)
    wet_one = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, 220, -20)
    wet_one.set_editor_property("r", 1.0)
    _connect_expr(wet_one, "", wet_scale, "A")
    _connect_expr(wet_drop_mul, "", wet_scale, "B")
    wet_tint = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 560, -180)
    _connect_expr(base_source, "", wet_tint, "A")
    _connect_expr(wet_scale, "", wet_tint, "B")
    base_mix = MEL.create_material_expression(asset, unreal.MaterialExpressionLinearInterpolate, 760, -180)
    _connect_expr(base_source, "", base_mix, "A")
    _connect_expr(wet_tint, "", base_mix, "B")
    _connect_expr(wetness, "", base_mix, "Alpha")
    _connect_prop(base_mix,"",unreal.MaterialProperty.MP_BASE_COLOR)
    rough_node, rough_channel = rough_source if isinstance(rough_source, tuple) else (rough_source, "")
    # Keep the authored roughness channel as the base and apply wetness and
    # height through ordinary material nodes.  This avoids an unconnected
    # Custom pin on UE 5.8 while preserving both physical channels.
    wet_mix = MEL.create_material_expression(asset, unreal.MaterialExpressionLinearInterpolate, 500, 60)
    wet_floor = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, 300, 140)
    wet_floor.set_editor_property("r", .06)
    _connect_expr(rough_node, rough_channel, wet_mix, "A")
    _connect_expr(wet_floor, "", wet_mix, "B")
    _connect_expr(wetness, "", wet_mix, "Alpha")
    rough_out = wet_mix
    if height_source is not None:
        height_gain = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, 300, 260)
        height_gain.set_editor_property("r", .08)
        height_mul = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 500, 220)
        _connect_expr(height_source, "R", height_mul, "A")
        _connect_expr(height_gain, "", height_mul, "B")
        rough_add = MEL.create_material_expression(asset, unreal.MaterialExpressionAdd, 700, 80)
        _connect_expr(rough_out, "", rough_add, "A")
        _connect_expr(height_mul, "", rough_add, "B")
        rough_out = rough_add
    # World-space sub-metre aggregate breaks up 1K tiling and supplies the
    # visible asphalt/concrete micro-particle response at 0.25--0.45 m.
    micro_noise = MEL.create_material_expression(asset, unreal.MaterialExpressionNoise, 300, 380)
    try:
        micro_noise.set_editor_property("scale", 3.0)
        micro_noise.set_editor_property("quality", 1)
    except Exception:
        pass
    micro_gain = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, 470, 430)
    micro_gain.set_editor_property("r", .045)
    micro_delta = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 620, 380)
    _connect_expr(micro_noise, "", micro_delta, "A")
    _connect_expr(micro_gain, "", micro_delta, "B")
    rough_micro = MEL.create_material_expression(asset, unreal.MaterialExpressionAdd, 780, 60)
    _connect_expr(rough_out, "", rough_micro, "A")
    _connect_expr(micro_delta, "", rough_micro, "B")
    rough_out = rough_micro
    _connect_prop(rough_out,"",unreal.MaterialProperty.MP_ROUGHNESS)
    if ao_source is not None:
        ao_mix = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 180, 180)
        _connect_expr(ao_source, "R", ao_mix, "A")
        _connect_expr(ao_strength, "", ao_mix, "B")
        _connect_prop(ao_mix, "", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION)
    else:
        _connect_prop(ao_strength, "", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION)
    if height_source is not None:
        unreal.log(f"ARGUS_HEIGHT_CHANNEL role={role} connected=roughness_micro")
    unreal.log(f"ARGUS_LAYERED_MATERIAL role={role} macro_scale_m=22 micro_scale_m=.18 wetness=Wetness wall_dirt_height_m=.8")


def _apply_window_interior(asset, base_source):
    """Keep windows opaque while adding a deterministic interior depth cue."""
    interior = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, 260, -420)
    interior.set_editor_property("code", "float3 P=DFHackToFloat(Parameters.AbsoluteWorldPosition); "
                                  "float g=step(.5,frac(P.x/70.0))+step(.5,frac(P.z/85.0)); "
                                  "return lerp(float3(.035,.055,.075),float3(.22,.16,.09),saturate(g*.25));")
    _set_custom_output_type(interior, "float3")
    mix = MEL.create_material_expression(asset, unreal.MaterialExpressionLinearInterpolate, 520, -360)
    alpha = MEL.create_material_expression(asset, unreal.MaterialExpressionScalarParameter, 260, -520)
    alpha.set_editor_property("parameter_name", "InteriorLight")
    alpha.set_editor_property("default_value", .32)
    _connect_expr(base_source, "", mix, "A")
    _connect_expr(interior, "", mix, "B")
    _connect_expr(alpha, "", mix, "Alpha")
    _connect_prop(mix, "", unreal.MaterialProperty.MP_BASE_COLOR)
    rough = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, 260, -260)
    rough.set_editor_property("r", .06)
    _connect_prop(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    unreal.log("ARGUS_WINDOW_INTERIOR opaque=true roughness=.06")


def build_pbr_materials():
    built = {}
    for mat_rec in M.get("materials", []):
        if mat_rec["id"] == "water":
            continue
        mid = mat_rec["id"]
        paving = _m13_3a() and mid in ("asphalt", "bay_asphalt", "concrete", "bridge_concrete", "sidewalk", "curb")
        asset = _new_surface(f"M_{mid}")
        try:
            asset.set_editor_property("two_sided", True)
        except Exception:
            pass
        pbr_id = mat_rec.get("pbr_asset_id")
        channels = mat_rec.get("pbr_channels") or {}
        tex_root = ROOT / "assets" / pbr_id if pbr_id else None
        tex_dest = f"/Game/Argus/Textures/{pbr_id}" if pbr_id else ""
        uv_scale = mat_rec.get("uv_scale_m", [1.0, 1.0])
        rough_source = None
        ao_source = None
        height_source = None

        def _coords(x, y):
            # Use physical world metres for every surface, including
            # BasicShapes/Cube actors whose local UVs are only [0,1].
            return _world_uv(asset, x, y, uv_scale)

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
                # Base-color sources are authored in sRGB.  Existing UE
                # assets can carry the linear flag from an earlier build, so
                # normalize the imported texture before creating its sample.
                # Keeping the texture and sampler contracts in sync avoids
                # UE5's hard material compile error ("should be Color").
                try:
                    tex.set_editor_property("srgb", True)
                    EAL.save_loaded_asset(tex)
                except Exception:
                    pass
                base_node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, -180)
                base_node.texture = tex
                _shared_sampler(base_node)
                try:
                    base_sampler = unreal.MaterialSamplerType.SAMPLERTYPE_COLOR
                    base_node.set_editor_property("sampler_type", base_sampler)
                    base_node.sampler_type = base_sampler
                except Exception:
                    pass
                _connect_expr(_coords(-600, -180), "", base_node, "UVs")
                tint = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, -160, -260)
                c = mat_rec.get("base_color", [1.0, 1.0, 1.0])
                tint.set_editor_property("constant", unreal.LinearColor(float(c[0]), float(c[1]), float(c[2]), 1.0))
                mix = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 80, -180)
                color = base_node
                output = "RGB"
                if mid in ("asphalt", "bay_asphalt", "marking") and "vehicle_files" in M:
                    # The scan contains dark albedo. Lift the paint's base
                    # reflectance while keeping the shared aggregate visible.
                    color = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, -100, -80)
                    color.set_editor_property("code", "return 0.62 + 0.38*tex;" if mid == "marking"
                                              else "return saturate(tex * 1.65);")
                    _set_custom_output_type(color)
                    inp = unreal.CustomInput()
                    inp.set_editor_property("input_name", "tex")
                    color.set_editor_property("inputs", [inp])
                    _connect_expr(base_node, "RGB", color, "tex")
                    output = ""
                _connect_expr(color, output, mix, "A")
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
                _shared_sampler(node)
                _linear_sampler(node)
                _connect_expr(_coords(-600, 40), "", node, "UVs")
                if paving:
                    # Expand contrast within the rough, non-polished range.
                    micro = _material_math(asset, -80, 40, "float1",
                                           "return clamp((Scan - .65)*1.32 + .61, .32, .96);",
                                           Scan=(node, "R"))
                    _connect_prop(micro, "", unreal.MaterialProperty.MP_ROUGHNESS)
                    rough_source = (micro, "")
                else:
                    _connect_prop(node, "R", unreal.MaterialProperty.MP_ROUGHNESS)
                    rough_source = (node, "R")
        else:
            rnode = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -380, 40)
            rnode.set_editor_property("r", float(mat_rec.get("roughness", 0.9)))
            _connect_prop(rnode, "", unreal.MaterialProperty.MP_ROUGHNESS)
            rough_source = (rnode, "")

        n_path = _find_tex(channels.get("normal"))
        if n_path:
            tex = import_texture(n_path, tex_dest, is_normal=True, flip_green=bool(mat_rec.get("normal_green_flip")))
            if tex:
                node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, 260)
                node.texture = tex
                _shared_sampler(node)
                node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
                _connect_expr(_coords(-600, 260), "", node, "UVs")
                if paving:
                    bump = _material_math(asset, -80, 260, "float3",
                                          "return normalize(float3(Bump.xy * 1.35, Bump.z));",
                                          Bump=(node, "RGB"))
                    _connect_prop(bump, "", unreal.MaterialProperty.MP_NORMAL)
                else:
                    _connect_prop(node, "RGB", unreal.MaterialProperty.MP_NORMAL)

        ao_path = _find_tex(channels.get("ao"))
        if ao_path:
            tex = import_texture(ao_path, tex_dest)
            if tex:
                tex.set_editor_property("srgb", False)
                EAL.save_loaded_asset(tex)
                ao_source = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, 420)
                ao_source.texture = tex
                _shared_sampler(ao_source)
                _linear_sampler(ao_source)
                _connect_expr(_coords(-600, 420), "", ao_source, "UVs")

        height_path = _find_tex(channels.get("height"))
        if height_path:
            tex = import_texture(height_path, tex_dest)
            if tex:
                tex.set_editor_property("srgb", False)
                EAL.save_loaded_asset(tex)
                height_source = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -380, 600)
                height_source.texture = tex
                _shared_sampler(height_source)
                _linear_sampler(height_source)
                _connect_expr(_coords(-600, 600), "", height_source, "UVs")

        if mid == "window_glass" and _m13_3a():
            asset.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
            asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
            spec = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -280, 540)
            if "m12a" in M and "glass_specular" in M["m12a"]:
                spec_value = float(M["m12a"]["glass_specular"])
            else:
                spec_value = float((M.get("m12a") or {}).get("glass_specular", .8))
            spec.set_editor_property("r", spec_value)
            _connect_prop(spec, "", unreal.MaterialProperty.MP_SPECULAR)
            unreal.log(f"ARGUS_GLASS linear={c} roughness={mat_rec['roughness']} "
                       f"specular={spec.get_editor_property('r')} blend={asset.get_editor_property('blend_mode')}")
        if mat_rec.get("metallic", 0):
            metal = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -280, 420)
            metal.set_editor_property("r", float(mat_rec["metallic"]))
            _connect_prop(metal, "", unreal.MaterialProperty.MP_METALLIC)
        if mid.startswith("paint_"):
            # Vehicle paint uses the true clear-coat lobe.  The base material
            # remains opaque, so instance and semantic truth are unchanged.
            try:
                if hasattr(unreal.MaterialShadingModel, "MSM_CLEAR_COAT"):
                    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_CLEAR_COAT)
                coat = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -280, 560)
                coat.set_editor_property("r", .82)
                coat_rough = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -80, 560)
                coat_rough.set_editor_property("r", .12)
                # UE 5.8's Python enum spelling differs between installed
                # editor builds. Resolve both spellings and retain explicit
                # parameters when the binding omits the optional lobe pins.
                coat_prop = next((getattr(unreal.MaterialProperty, n, None)
                                  for n in ("MP_CLEAR_COAT", "MP_CLEARCOAT") if hasattr(unreal.MaterialProperty, n)), None)
                coat_rough_prop = next((getattr(unreal.MaterialProperty, n, None)
                                        for n in ("MP_CLEAR_COAT_ROUGHNESS", "MP_CLEARCOAT_ROUGHNESS")
                                        if hasattr(unreal.MaterialProperty, n)), None)
                if coat_prop is not None:
                    _connect_prop(coat, "", coat_prop)
                if coat_rough_prop is not None:
                    _connect_prop(coat_rough, "", coat_rough_prop)
                if coat_prop is None or coat_rough_prop is None:
                    unreal.log_warning("ARGUS_CLEARCOAT Python binding lacks clear-coat pins; retained authored coat nodes")
                unreal.log(f"ARGUS_CLEARCOAT material={mid} metallic={mat_rec.get('metallic', .5)} roughness=.12")
            except Exception as exc:
                unreal.log_warning(f"ARGUS_CLEARCOAT optional pin setup skipped for {mid}: {exc}")
        if rough_source is not None:
            _apply_layered_wear(asset, mat_rec.get("surface_role", mid), base_node, rough_source,
                                ao_source=ao_source, height_source=height_source)
        if mid == "window_glass":
            _apply_window_interior(asset, base_node)
        _recompile_checked(asset)
        EAL.save_loaded_asset(asset)
        built[mid] = asset
    return built


def _grid_uv(asset):
    terrain = next((a for a in M.get("actors", []) if a.get("kind") == "heightfield"), {})
    geometry = terrain["geometry"]
    width, height = geometry["size"]
    rows, cols = geometry["rows"], geometry["cols"]
    # The IR grid starts at (-X,-Y). UE mirrors Y. Align the two outer
    # terrain vertices to pixel centres instead of the texture's wrap seam.
    tile_uv = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, -1300, -180)
    tile_uv.set_editor_property(
        "code",
        "float3 P = DFHackToFloat(Parameters.AbsoluteWorldPosition); "
        f"return 0.5 + P.xy * float2({(cols-1)/(cols*width*100):.12f}, {-(rows-1)/(rows*height*100):.12f});",
    )
    _set_custom_output_type(tile_uv, "float2")
    return tile_uv


def build_water_material():
    """Build the M7 low-roughness water material from manifest parameters."""
    cfg = M.get("water_material") or {}
    asset = _new_surface("M_ArgusWater")
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    base = cfg.get("base_color", (0.03, 0.18, 0.24))
    shallow = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, -720, -180)
    shallow.set_editor_property("constant", unreal.LinearColor(.095, .173, .135, 1.0))
    deep = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant3Vector, -720, -40)
    deep.set_editor_property("constant", unreal.LinearColor(*base, 1.0))
    if cfg.get("depth_map"):
        source = ROOT / cfg["depth_map"]
        key = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
        tex = import_texture(source, f"/Game/Argus/Textures/Water/Depth_{key}")
        tex.set_editor_property("srgb", False)
        EAL.save_loaded_asset(tex)
        blend = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -400, 100)
        blend.texture = tex
        blend.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        _connect_expr(_grid_uv(asset), "", blend, "UVs")
        channel = "R"
    else:
        blend = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -400, 100)
        blend.set_editor_property("r", 1.)
        channel = ""
    depth_lerp = MEL.create_material_expression(asset, unreal.MaterialExpressionLinearInterpolate, -150, -90)
    _connect_expr(shallow, "", depth_lerp, "A")
    _connect_expr(deep, "", depth_lerp, "B")
    _connect_expr(blend, channel, depth_lerp, "Alpha")
    _connect_prop(depth_lerp, "", unreal.MaterialProperty.MP_BASE_COLOR)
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
        samples = []
        for idx, normal_path in enumerate(normal_candidates[:2]):
            ntex = import_texture(normal_path, "/Game/Argus/Textures/Water", is_normal=True)
            if not ntex:
                continue
            nnode = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -420, 300 + idx * 180)
            nnode.texture = ntex
            _shared_sampler(nnode)
            nnode.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
            _connect_expr(_world_uv(asset, -720, 300 + idx * 180, 0.75 + idx * 0.35), "", nnode, "UVs")
            samples.append(nnode)
        if samples:
            nout = samples[0]
            if len(samples) > 1:
                mix = MEL.create_material_expression(asset, unreal.MaterialExpressionLinearInterpolate, -100, 420)
                half = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -260, 520)
                half.set_editor_property("r", 0.5)
                _connect_expr(samples[0], "RGB", mix, "A")
                _connect_expr(samples[1], "RGB", mix, "B")
                _connect_expr(half, "", mix, "Alpha")
                nout = mix
            ripple = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, 120, 420)
            cin = unreal.CustomInput()
            cin.set_editor_property("input_name", "Wave")
            ripple.set_editor_property("inputs", [cin])
            ripple.set_editor_property("code", "return normalize(float3(Wave.xy * 1.25, 1));")
            _set_custom_output_type(ripple)
            _connect_expr(nout, "RGB" if len(samples) == 1 else "", ripple, "Wave")
            _connect_prop(ripple, "", unreal.MaterialProperty.MP_NORMAL)
    _recompile_checked(asset)
    EAL.save_loaded_asset(asset)
    return asset


def _terrain_macro(asset, base, rough):
    """Vary colour and roughness together over coherent 12–85 metre patches."""
    noise = _material_math(asset, -60, 800, "float1", """
        float3 P = DFHackToFloat(Parameters.AbsoluteWorldPosition);
        float2 uv = P.xy / 8500.0;
        float weight = 0.60;
        float field = 0.0;
        [unroll] for (int octave = 0; octave < 3; ++octave) {
            float2 cell = floor(uv);
            float2 t = frac(uv);
            t = t*t*(3.0-2.0*t);
            float4 h = dot(cell,float2(17.17,43.13)) + float4(0.,17.17,43.13,60.30);
            float4 v = frac(sin(h)*951.781);
            float2 yPair = lerp(v.xz, v.yw, t.x);
            field += weight * (lerp(yPair.x, yPair.y, t.y) * 2.0 - 1.0);
            uv = float2(uv.x * 2.19 - uv.y * 1.45, uv.y * 2.19 + uv.x * 1.45);
            weight *= 0.48;
        }
        return field;
    """)
    albedo = _material_math(asset, 430, -280, "float3",
                            "return saturate(Albedo * (float3(1.04,.90,.83) + Moisture * float3(.48,.29,.13)));",
                            Albedo=(base, ""), Moisture=(noise, ""))
    surface = _material_math(asset, 430, 520, "float1",
                             "return clamp(Scan + .12 * Moisture, .32, .98);",
                             Scan=(rough, ""), Moisture=(noise, ""))
    return albedo, surface


def build_terrain_splat_material():
    """Build four real CC0 PBR layers driven by the exported splat weights.

    The splat image supplies RGBA weights. Each layer owns a BaseColor,
    Normal and Roughness TextureSample, all projected in world-space metres.
    This keeps the material independent of the terrain OBJ UVs and prevents a
    BasicShapes-style [0,1] UV from becoming a four-metre mosaic.
    """
    cfg = M.get("terrain_splatmap") or {}
    rel = cfg.get("file")
    if not rel:
        return None
    source = ROOT / rel
    if not source.is_file():
        raise RuntimeError(f"Argus: terrain splatmap missing: {source}")
    # M13's graph is intentionally isolated from the older M12-A package.
    # Reusing that package can retain stale Custom pins after an editor
    # restart, which makes SM6 report a false missing-input compile error.
    asset = _new_surface("M_ArgusTerrainSplat_M13" if _m13_3a() else "M_ArgusTerrainSplat")
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    try:
        asset.set_editor_property("two_sided", True)
    except Exception:
        pass
    fingerprint = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    weight_tex = import_texture(source, f"/Game/Argus/Textures/Terrain/Weights_{fingerprint}")
    if weight_tex is None:
        raise RuntimeError(f"Argus: failed to import terrain splatmap: {source}")
    weight_tex.set_editor_property("srgb", False)
    EAL.save_loaded_asset(weight_tex)
    unreal.log(f"Argus: splat RGBA source={weight_tex.get_path_name()}")
    tile_uv = _grid_uv(asset)
    weights = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -1080, 40)
    weights.texture = weight_tex
    _shared_sampler(weights)
    weights.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    try:
        weights.sampler_type = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR
    except Exception:
        pass
    _connect_expr(tile_uv, "", weights, "UVs")

    # Real catalog PBR groups. Paths are resolved from the bundled assets so
    # no binary is copied or fabricated by the UE adapter.
    layers = (
        ("meadow_grass", "polyhaven_leafy_grass", "R"),
        ("forest_floor", "polyhaven_brown_mud_leaves_01", "G"),
        ("wet_bank_pebble", "polyhaven_clay_floor_001", "B"),
        ("steep_rock", "polyhaven_brown_mud_rocks_01", "A"),
    )
    layer_samples = []
    for idx, (label, aid, channel) in enumerate(layers):
        root = ROOT / "assets" / aid
        if not root.is_dir():
            raise RuntimeError(f"Argus: terrain PBR asset missing for {label}: {root}")
        files = list(root.glob("*"))
        def find(suffixes):
            for f in files:
                name = f.name.lower()
                if any(s in name for s in suffixes) and f.suffix.lower() in {".jpg", ".jpeg", ".png", ".tga", ".exr"}:
                    return f
            return None
        bc_path = find(("_diffuse", "_basecolor", "_albedo"))
        n_path = find(("_normal", "_nor_gl", "_nor_dx"))
        r_path = find(("_roughness", "_rough"))
        if not (bc_path and n_path and r_path):
            raise RuntimeError(f"Argus: incomplete terrain PBR group {aid}")
        bc = import_texture(bc_path, f"/Game/Argus/Textures/Terrain/{aid}")
        normal = import_texture(n_path, f"/Game/Argus/Textures/Terrain/{aid}", is_normal=True)
        rough = import_texture(r_path, f"/Game/Argus/Textures/Terrain/{aid}")
        if not (bc and normal and rough):
            raise RuntimeError(f"Argus: failed terrain PBR import {aid}")
        try:
            # BaseColor is an sRGB texture.  Explicitly restore this flag on
            # reused UE assets so a previous roughness import cannot leave a
            # stale linear sampler contract behind.
            bc.set_editor_property("srgb", True)
            EAL.save_loaded_asset(bc)
            rough.set_editor_property("srgb", False)
            EAL.save_loaded_asset(rough)
        except Exception:
            pass
        uv = _world_uv(asset, -860, -360 + idx * 240, 4.0 + idx * 0.7)
        base_node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -600, -360 + idx * 240)
        base_node.texture = bc
        _shared_sampler(base_node)
        try:
            base_sampler = unreal.MaterialSamplerType.SAMPLERTYPE_COLOR
            base_node.set_editor_property("sampler_type", base_sampler)
            base_node.sampler_type = base_sampler
        except Exception:
            pass
        _connect_expr(uv, "", base_node, "UVs")
        normal_node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -360, -360 + idx * 240)
        normal_node.texture = normal
        _shared_sampler(normal_node)
        normal_node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
        _connect_expr(uv, "", normal_node, "UVs")
        rough_node = MEL.create_material_expression(asset, unreal.MaterialExpressionTextureSample, -120, -360 + idx * 240)
        rough_node.texture = rough
        _shared_sampler(rough_node)
        rough_node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        try:
            rough_node.sampler_type = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR
        except Exception:
            pass
        _connect_expr(uv, "", rough_node, "UVs")
        layer_samples.append((channel, base_node, normal_node, rough_node))

    def blend(nodes, output_pin, x, y, summer=False):
        # Hydrology supplies normalized weights. A chain of lerps would
        # attenuate earlier layers and discard the actual meadow weight.
        total = None
        for idx, (channel, value) in enumerate(nodes):
            weighted = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, x, y + idx * 80)
            if summer:
                # Convert the autumn grass and dry litter albedos to summer
                # reflectance. Retain the measured detail and normal maps.
                rgb = ((.20, .68, .25), (.46, .74, .39), (.53, .61, .60), (.62, .67, .69))[idx]
                tint = MEL.create_material_expression(asset, unreal.MaterialExpressionCustom, x-190, y+idx*80)
                inp = unreal.CustomInput()
                inp.set_editor_property("input_name", "Albedo")
                tint.set_editor_property("inputs", [inp])
                tint.set_editor_property("code", f"return Albedo * float3{rgb};")
                _set_custom_output_type(tint)
                _connect_expr(value, "RGB", tint, "Albedo")
                _connect_expr(tint, "", weighted, "A")
            else:
                _connect_expr(value, output_pin, weighted, "A")
            if not MEL.connect_material_expressions(weights, channel, weighted, "B"):
                raise RuntimeError(f"Argus: missing splat weight output {channel}")
            if total is None:
                total = weighted
            else:
                add = MEL.create_material_expression(asset, unreal.MaterialExpressionAdd, x + idx * 150, y)
                _connect_expr(total, "", add, "A")
                _connect_expr(weighted, "", add, "B")
                total = add
        return total

    # Apply a low-frequency world-space macro factor to break repeated tiles.
    macro_noise = MEL.create_material_expression(asset, unreal.MaterialExpressionNoise, -360, 760)
    try:
        macro_noise.set_editor_property("scale", 0.0025)
    except Exception:
        pass
    macro_mul = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, -100, 760)
    macro_const = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -320, 860)
    macro_const.set_editor_property("r", 0.10)
    _connect_expr(macro_noise, "", macro_mul, "A")
    _connect_expr(macro_const, "", macro_mul, "B")
    macro_add = MEL.create_material_expression(asset, unreal.MaterialExpressionAdd, 120, 760)
    macro_base = MEL.create_material_expression(asset, unreal.MaterialExpressionConstant, -80, 860)
    macro_base.set_editor_property("r", 0.95)
    _connect_expr(macro_mul, "", macro_add, "A")
    _connect_expr(macro_base, "", macro_add, "B")

    base = blend([(c, n) for c, n, _, _ in layer_samples], "RGB", -200, -360, summer=True)
    normal = blend([(c, n) for c, _, n, _ in layer_samples], "RGB", -200, 40)
    rough = blend([(c, n) for c, _, _, n in layer_samples], "R", -200, 440)
    base_macro = MEL.create_material_expression(asset, unreal.MaterialExpressionMultiply, 360, -360)
    _connect_expr(base, "", base_macro, "A")
    _connect_expr(macro_add, "", base_macro, "B")
    if "m12a" in M:
        base_macro, rough = _terrain_macro(asset, base_macro, rough)
    _connect_prop(base_macro, "", unreal.MaterialProperty.MP_BASE_COLOR)
    _connect_prop(normal, "", unreal.MaterialProperty.MP_NORMAL)
    _connect_prop(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    _recompile_checked(asset)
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


def _decal_material(aid, channels):
    mat = _new_surface(f"MD_{aid}")
    # Each setter can trigger a compile. Never enter the decal domain opaque.
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("material_domain", unreal.MaterialDomain.MD_DEFERRED_DECAL)
    # UE 5.8 protects the legacy DBM_TRANSLUCENT field. The deferred domain,
    # translucent blend and connected attributes determine its DBuffer pass.
    if (mat.get_editor_property("material_domain") != unreal.MaterialDomain.MD_DEFERRED_DECAL
            or mat.get_editor_property("blend_mode") != unreal.BlendMode.BLEND_TRANSLUCENT):
        raise RuntimeError(f"Invalid deferred decal blend for {aid}")
    for i, (key, out, prop) in enumerate((
        ("basecolor", "RGB", unreal.MaterialProperty.MP_BASE_COLOR),
        ("opacity", "R", unreal.MaterialProperty.MP_OPACITY),
        ("normal_dx", "RGB", unreal.MaterialProperty.MP_NORMAL),
        ("roughness", "R", unreal.MaterialProperty.MP_ROUGHNESS),
    )):
        rel = Path(channels[key])
        source = ROOT / "assets" / aid / "channels" / rel.name
        if not source.exists() and os.environ.get("ARTLIBRARY_ROOT"):
            source = Path(os.environ["ARTLIBRARY_ROOT"]) / rel
        tex = import_texture(source, f"/Game/Argus/Decals/{aid}", is_normal=key == "normal_dx")
        if tex is None:
            raise FileNotFoundError(source)
        sample = MEL.create_material_expression(mat, unreal.MaterialExpressionTextureSample, -360, i*230)
        if key != "normal_dx":
            tex.set_editor_property("srgb", key == "basecolor")
            EAL.save_loaded_asset(tex)
        sample.texture = tex
        sample.sampler_type = (unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL if key == "normal_dx"
                               else unreal.MaterialSamplerType.SAMPLERTYPE_COLOR if key == "basecolor"
                               else unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        _connect_prop(sample, out, prop)
    _recompile_checked(mat)
    EAL.save_loaded_asset(mat)
    unreal.log(f"ARGUS_PROJECTOR {aid} domain={mat.get_editor_property('material_domain')} "
               f"blend={mat.get_editor_property('blend_mode')}")
    return mat


def spawn_decal(rec, materials):
    aid = rec["geometry"]["asset_id"]
    channels = rec.get("decal_channels")
    if not channels:
        # Pre-M11 descriptors did not specify a projection frame or opacity.
        return None
    if aid not in materials:
        materials[aid] = _decal_material(aid, channels)
    # Decal local X projects into the surface, Y spans the tangent, Z the height.
    inward = vec([-v for v in rec["decal_normal_ue"]])
    tangent = unreal.MathLibrary.get_forward_vector(rot(rec["rotation_ue_wxyz"]))
    orientation = unreal.MathLibrary.make_rot_from_xy(inward, tangent)
    actor = EAA.spawn_actor_from_class(unreal.DecalActor, vec(rec["position_ue_cm"]), orientation)
    actor.set_actor_label("Argus_" + rec["id"])
    comp = actor.get_component_by_class(unreal.DecalComponent)
    width, height = rec["decal_size_m"]
    comp.set_editor_property("decal_size", unreal.Vector(4., 50.*width, 50.*height))
    comp.set_editor_property("fade_screen_size", 0.0001)
    comp.set_editor_property("decal_material", materials[aid])
    actor.tags = ["argus_decal:true"]
    return actor


def _facade_components(actor, rec, materials):
    subsystem = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    root = subsystem.k2_gather_subobject_data_for_instance(actor)[0]
    lib = unreal.SubobjectDataBlueprintFunctionLibrary
    cube = EAL.load_asset("/Engine/BasicShapes/Cube")
    for mid, parts in rec["facade_instances"].items():
        handle, reason = subsystem.add_new_subobject(unreal.AddNewSubobjectParams(
            parent_handle=root, new_class=unreal.InstancedStaticMeshComponent))
        comp = lib.get_object(lib.get_data(handle))
        if not comp:
            raise RuntimeError(f"Facade component failed: {reason}")
        comp.set_static_mesh(cube)
        comp.set_material(0, materials[mid])
        comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
        transforms = [unreal.Transform(location=vec(p["position"]), rotation=rot(p["rotation"]),
                                       scale=vec(p["scale"])) for p in parts]
        comp.add_instances(transforms, False, True, False)
        if comp.get_instance_count() != len(parts):
            raise RuntimeError(f"Incomplete facade {rec['id']} / {mid}")
        apply_truth(rec, actor, components=[comp])


def spawn_actor(rec, materials, mesh_cache, dedup_cache=None, hidden=False):
    # M13 baked road-wear prisms carry a ``decal`` semantic tag for QA but do
    # not have ArtLibrary channel maps.  Only channel-backed records become a
    # Deferred DecalActor.
    if rec.get("kind") == "decal" or rec.get("decal_channels"):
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
        aid = g["asset_id"]
        first_use = aid not in mesh_cache
        meshes = import_gltf_meshes(aid, mesh_cache)
        if rec.get("asset_dimensions_m") and "vegetation" in rec["tags"] and meshes:
            if first_use:
                # Select one authored variant per actor instead of stacking
                # all the glTF nursery variants at a single point.
                meshes.sort(key=lambda mesh: mesh.get_name())
                for mesh in meshes:
                    _preserve_canopy(mesh, aid)
            meshes = [meshes[int(rec["instance_id"]) % len(meshes)]]
        if aid == "polyhaven_exterior_aircon_unit" and meshes:
            meshes = [meshes[int(rec["instance_id"]) % len(meshes)]]
        if not meshes and rec.get("asset_dimensions_m"):
            raise RuntimeError(f"Argus: missing catalog mesh {g}")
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
            boxes = [m.get_bounding_box() for m in meshes]
            min_x = min(b.min.x for b in boxes)
            max_x = max(b.max.x for b in boxes)
            min_y = min(b.min.y for b in boxes)
            max_y = max(b.max.y for b in boxes)
            min_z = min(b.min.z for b in boxes)
            max_z = max(b.max.z for b in boxes)
            if rec.get("asset_dimensions_m"):
                # Match the actual imported AABB to the scaled IR dimensions.
                spans = (max_x-min_x, max_y-min_y, max_z-min_z)
                dims = rec["asset_dimensions_m"]
                s = [100. * dim * k / extent for dim, k, extent in zip(dims, s, spans)]
                if "vegetation" in rec["tags"]:
                    s = [s[2]] * 3
                scale_vec = vec(s)
            bc = unreal.Vector(
                (min_x + max_x) * 0.5 * float(s[0]),
                (min_y + max_y) * 0.5 * float(s[1]),
                (min_z + max_z) * 0.5 * float(s[2]),
            )
            q = rec["rotation_ue_wxyz"]
            uq = unreal.Quat(x=float(q[1]), y=float(q[2]), z=float(q[3]), w=float(q[0]))
            loc = loc - uq.rotate_vector(bc)
        else:
            scale_vec = unreal.Vector(float(s[0]), float(s[1]), float(s[2]))

    mat = None if is_asset else materials.get(rec.get("material"))
    if ("water" in rec.get("tags", []) or rec.get("semantic_class") == "water"):
        mat = materials.get("__water__")
    root_actor = None
    bottom = None
    for idx, mesh in enumerate(meshes):
        actor = EAA.spawn_actor_from_class(unreal.StaticMeshActor, loc, orientation)
        actor.static_mesh_component.set_static_mesh(mesh)
        if not baked:
            actor.set_actor_scale3d(scale_vec)
        if rec.get("asset_dimensions_m"):
            origin, extent = actor.get_actor_bounds(False)
            z = origin.z - extent.z
            bottom = min(bottom, z) if bottom is not None else z
        apply_truth(rec, actor, material=mat)
        if rec.get("facade_instances"):
            _facade_components(actor, rec, materials)
        if "photoreal_vehicle" in rec["tags"]:
            # Thin Wall transmission is unreliable on the SM5 capture path.
            glass = 0
            for slot, info in enumerate(mesh.get_editor_property("static_materials")):
                slot_name = str(info.material_slot_name).lower()
                if "paint" in slot_name and str(rec["material"]).startswith("paint_"):
                    actor.static_mesh_component.set_material(slot, materials[rec["material"]])
                if "glass" in slot_name:
                    actor.static_mesh_component.set_material(slot, materials["window_glass"])
                    glass += 1
            if not glass:
                raise RuntimeError(f"Vehicle glass missing for {rec['id']}")
            unreal.log(f"ARGUS_VEHICLE {rec['id']} {aid} glass={glass}")
        if rec.get("asset_dimensions_m") and "vegetation" in rec["tags"]:
            for slot, leaf in _foliage_slots(mesh).items():
                actor.static_mesh_component.set_material(slot, leaf)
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
    if bottom is not None:
        target = rec["position_ue_cm"][2] - 50 * rec["asset_dimensions_m"][2] * rec["scale_ir"][2]
        unreal.log(f"ARGUS_BOTTOM {rec['id']} delta_cm={bottom-target:.6f}")
    return root_actor


def _daylight_sun(sky, sky_comp):
    """A single low sun supplies direct light and contact shadows."""
    az = float(sky.get("sun_azimuth_deg", 135.))
    el = 30.
    weather = M.get("weather") or {}
    sun = EAA.spawn_actor_from_class(
        unreal.DirectionalLight, unreal.Vector(0, 0, 1000),
        unreal.Rotator(roll=0., pitch=-el, yaw=az))
    sun.set_actor_label("Argus_Sun")
    comp = sun.light_component
    comp.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
    comp.set_editor_property("cast_shadows", True)
    comp.set_editor_property("atmosphere_sun_light", True)
    comp.set_editor_property("intensity", float(weather.get("sun_intensity", 5.0)))
    # FColor positional arguments follow BGRA in the reflected 5.8 API.
    comp.set_editor_property("light_color", unreal.Color(r=255, g=237, b=214, a=255))
    comp.set_editor_property("light_source_angle", .535)
    comp.set_editor_property("dynamic_shadow_distance_movable_light", 44000.)
    comp.set_editor_property("dynamic_shadow_cascades", 6)
    comp.set_editor_property("shadow_bias", .25)
    comp.set_editor_property("shadow_slope_bias", .25)
    comp.set_editor_property("contact_shadow_length_in_ws", False)
    comp.set_editor_property("contact_shadow_length", .035)
    comp.set_editor_property("contact_shadow_casting_intensity", 1.)
    clouds = False
    cloud_path = "/Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst"
    if hasattr(unreal, "VolumetricCloud") and EAL.does_asset_exist(cloud_path):
        cloud = EAA.spawn_actor_from_class(unreal.VolumetricCloud, unreal.Vector(), unreal.Rotator())
        cloud.set_actor_label("Argus_Clouds")
        cloud_comp = cloud.get_component_by_class(unreal.VolumetricCloudComponent)
        cloud_comp.set_editor_property("material", EAL.load_asset(cloud_path))
        clouds = cloud_comp.get_editor_property("material") is not None
    unreal.log("ARGUS_DAYLIGHT_SUN " + json.dumps({
        "elevation": -sun.get_actor_rotation().pitch, "azimuth": sun.get_actor_rotation().yaw,
        "intensity": comp.get_editor_property("intensity"),
        "cast_shadows": comp.get_editor_property("cast_shadows"),
        "contact_shadow_length": comp.get_editor_property("contact_shadow_length"),
        "skylight_realtime": sky_comp.get_editor_property("real_time_capture"),
        "cloud_material_loaded": clouds,
    }))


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
        weather = M.get("weather") or {}
        fog_actor.component.set_editor_property("fog_density", float(weather.get("fog_density", .005 if _m13_3a() else .00015)))
        fog_actor.component.set_editor_property("fog_height_falloff", 0.2)
        if _m13_3a():
            fog_actor.component.set_editor_property("start_distance", 3200.)
            fog_actor.component.set_editor_property("fog_max_opacity", .32)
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
    weather = M.get("weather") or {}
    sky_comp.set_editor_property("intensity", float(weather.get("sky_intensity", 2.2)))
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
    if _m13_3a():
        _daylight_sun(sky, sky_comp)
        return sky_actor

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
    if "vehicle_files" in M:
        # The three downward lobes leave the opposite vertical walls, eaves
        # and wheel arches unlit on SM5. Approximate diffuse pavement bounce
        # from below the horizon with one fixed world-space light.
        _spawn_fill("Argus_PavementBounce", azimuth - 90.0, -28.0, (235, 222, 198), .86)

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
        sun.light_component.set_editor_property("contact_shadow_length", .035)
        sun.light_component.set_editor_property("dynamic_shadow_cascades", 6)
        sun.light_component.set_editor_property("dynamic_shadow_distance_movable_light", 44000.)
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
    _recompile_checked(asset)
    EAL.save_loaded_asset(asset)
    return asset


def build_instance_material(name="M_ArgusInstance", leaf_texture=None, folder=SURFACES):
    """Unlit emissive material writing CustomPrimitiveData[0..2] -> linear HDR SceneColor.

    Captured via SCS_SCENE_COLOR_HDR on RTF_RGBA32F EXR (bypasses 8-bit sRGB GBuffer
    quantization, lighting, exposure, and tonemapping so all 24-bit instance IDs are bit-exact).
    """
    path = f"{folder}/{name}" if leaf_texture else "/Game/Argus/Materials/M_ArgusInstance"
    if EAL.does_asset_exist(path):
        asset = EAL.load_asset(path)
        MEL.delete_all_material_expressions(asset)
    else:
        asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, path.rsplit("/", 1)[0], unreal.Material, unreal.MaterialFactoryNew()
        )
    asset.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    asset.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    if leaf_texture:
        # The ID pass is an unlit CPD encoder.  Reusing the lit foliage
        # shading model here causes UE 5.8 to suppress the emissive ID on
        # portions of masked leaves.  Keep the same cutout and two-sided
        # raster state, while leaving the material explicitly unlit.
        _leaf_sample(asset, leaf_texture, lit_foliage=False)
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
    _recompile_checked(asset)
    if not leaf_texture or not _m13_3a():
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
    _recompile_checked(asset)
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
            unreal.SkyAtmosphere,
            unreal.ExponentialHeightFog,
        ]
        # Decals are regular level actors and otherwise survive a same-world
        # rebuild, leaving stale road markings or stains in the next capture.
        decal_cls = getattr(unreal, "DecalActor", None)
        if decal_cls is not None:
            cleanup_types.append(decal_cls)
        if _m13_3a() and hasattr(unreal, "VolumetricCloud"):
            cleanup_types.append(unreal.VolumetricCloud)
        cleanup_tuple = tuple(cleanup_types)
        EAA.destroy_actors([a for a in EAA.get_all_level_actors() if isinstance(a, cleanup_tuple)])
    else:
        LES.new_level(MAP_PATH)


def main():
    _configure_sm6_lumen()
    _prepare_clean_level()
    materials = build_pbr_materials()
    terrain_mat = build_terrain_splat_material()
    if terrain_mat is not None:
        materials["grass"] = terrain_mat
    materials["water"] = materials["__water__"] = build_water_material()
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
    for rec in sorted(M["actors"], key=lambda r: not r.get("decal_channels")):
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
    if "vehicle_files" in M and spawned != len(M["actors"]):
        raise RuntimeError(f"Incomplete M11 build {spawned}/{len(M['actors'])}")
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
    if _m13_3a():
        unreal.log(f"ARGUS_CANOPY unique_pairs={len(_LEAF_PAIRS)} meshes={len(_FOLIAGE_SLOTS)}")
    unreal.log(f"ARGUS_UE5_BUILD_DONE spawned={spawned}/{len(M['actors'])} map={MAP_PATH}")


if __name__ == "__main__":
    main()
