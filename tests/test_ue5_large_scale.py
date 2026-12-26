import json

from argus.adapters.ue5 import UE5Adapter
from argus.adapters.ue5.mesh_export import _merge_obj_text, normalized_obj_sha256


def test_ue5_manifest_v12_mesh_contract(world_pkg, tmp_path):
    world, world_dir = world_pkg
    UE5Adapter().compile(world, world_dir, tmp_path)
    kit = tmp_path / "ue5"
    manifest = json.loads((kit / "ue_manifest.json").read_text("utf-8"))
    assert manifest["schema_version"] == "ue5_build_manifest/1.1"
    assert manifest["strategy"]["schema_version"] == "ue5_capture_strategy/1.0"
    for rec in manifest["actors"]:
        if rec.get("mesh_file"):
            obj = kit / rec["mesh_file"]
            assert obj.is_file()
            text = obj.read_text("utf-8")
            assert "\nvt " in text and "\nf " in text


def test_normalized_obj_hash_and_merge_preserve_planar_uv(tmp_path):
    a = tmp_path / "a.obj"
    b = tmp_path / "b.obj"
    a.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\nvn 0 0 1\nf 1/1/1 2/2/1 3/3/1\n", encoding="utf-8")
    b.write_text("# second\nv 2 0 0\nv 3 0 0\nv 2 1 0\nvt 0 0\nvt 1 0\nvt 0 1\nvn 0 0 1\nf 1/1/1 2/2/1 3/3/1\n", encoding="utf-8")
    out = tmp_path / "merged.obj"
    stats = _merge_obj_text([a, b], out)
    text = out.read_text("utf-8")
    assert stats == {"vertices": 6, "triangles": 2, "members": 2}
    assert text.count("\nv ") == 6
    assert text.count("\nvt ") == 6
    assert text.count("\nf ") == 2
    assert "f 4/4/2 5/5/2 6/6/2" in text
    assert normalized_obj_sha256(a) == normalized_obj_sha256(tmp_path / "a.obj")
