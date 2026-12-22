import json
import py_compile
from argus.adapters.blender import BlenderAdapter
from argus.ir.core import AssetRef, Environment


def test_blender_bundles_pbr_hdri_and_template_support(world_pkg, tmp_path, monkeypatch):
    w, wd = world_pkg
    w = w.model_copy(deep=True)
    root = tmp_path / "art"
    for aid, filename in (("pbr", "asphalt_diffuse_1k.jpg"), ("sky", "sky_1k.hdr")):
        d = root / aid; d.mkdir(parents=True); (d / filename).write_bytes(b"fake")
    w.assets = [AssetRef(asset_id="pbr", root_var="ARTLIBRARY_ROOT", rel_path="pbr"),
                AssetRef(asset_id="sky", root_var="ARTLIBRARY_ROOT", rel_path="sky")]
    w.materials[0].pbr_asset_id = "pbr"; w.environment = Environment(hdri_asset_id="sky")
    monkeypatch.setenv("ARTLIBRARY_ROOT", str(root))
    BlenderAdapter().compile(w, wd, tmp_path / "build", bundle_assets=True)
    kit = tmp_path / "build" / "blender"
    assert (kit / "assets" / "pbr" / "asphalt_diffuse_1k.jpg").is_file()
    assert (kit / "assets" / "sky" / "sky_1k.hdr").is_file()
    source = (kit / "build_blender.py").read_text("utf8")
    assert "ShaderNodeTexEnvironment" in source and "ShaderNodeNormalMap" in source and "pbr_asset_id" in source
    py_compile.compile(str(kit / "build_blender.py"), doraise=True)
    w.environment = None
    BlenderAdapter().compile(w, wd, tmp_path / "build", bundle_assets=True)
    assert not (kit / "assets" / "sky").exists()  # stale bundles are pruned on recompile
