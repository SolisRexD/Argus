import json
import numpy as np

from argus.adapters.ue5 import UE5Adapter
from argus.adapters.ue5.mesh_export import _merge_obj_text, normalized_obj_sha256
from argus.ir.geometry import load_obj_mesh, write_obj_mesh
from argus.ir.transforms import inverse_position
from argus.utils import quat_from_yaw, quat_to_matrix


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


def test_normalized_shared_mesh_roundtrip_stays_in_ir_meters(tmp_path):
    """Shared roof/fence templates must reconstruct their original world AABB."""
    adapter = UE5Adapter()
    mesh_dir = tmp_path / "meshes"
    mesh_dir.mkdir()
    local = np.array([
        [-2, -1, 0], [2, -1, 0], [2, 1, 0], [-2, 1, 0],
        [-2, -1, 3], [2, -1, 3], [2, 1, 3], [-2, 1, 3],
    ], dtype=float)
    faces = np.array([(0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6)], dtype=int)
    records = []
    originals = {}
    for i, (center, yaw) in enumerate([((12.0, -4.0, 1.0), 0.35), ((-8.0, 9.0, 2.0), -0.7)]):
        c, s = np.cos(yaw), np.sin(yaw)
        R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
        world = local @ R.T + np.asarray(center)
        path = mesh_dir / f"roof_{i}.obj"
        path.write_text(write_obj_mesh(world * 100.0, faces), encoding="utf-8")
        originals[f"lot_{i}"] = world
        records.append({
            "id": f"lot_{i}", "kind": "mesh", "geometry": {"footprint": [
                [center[0], center[1]], [center[0] + 4 * c, center[1] + 4 * s],
                [center[0] + 4 * c - 2 * s, center[1] + 4 * s + 2 * c],
            ]}, "mesh_file": f"meshes/roof_{i}.obj", "mesh_baked_world": True,
            "tags": ["roof", "roof_tile"], "semantic_class": "building", "material": "roof_brick",
            "position_ue_cm": [0, 0, 0], "rotation_ue_wxyz": [1, 0, 0, 0], "scale_ir": [1, 1, 1],
        })
    result, _ = adapter._optimize_meshes(records, mesh_dir)
    assert len(result["meshes"]) == 1
    for rec in records:
        unit, _ = load_obj_mesh(mesh_dir / rec["mesh_file"].split("/")[-1])
        center_m = inverse_position("ue5", rec["position_ue_cm"])
        q = rec["rotation_ue_wxyz"]
        # UE record is converted back to IR here, then applied to the metre
        # template exactly as the runtime actor transform does.
        from argus.ir.transforms import inverse_rotation
        R = quat_to_matrix(inverse_rotation("ue5", q))
        rebuilt = (R @ ((unit * 0.01 * np.asarray(rec["scale_ir"])).T)).T + center_m
        a0, a1 = originals[rec["id"]].min(0), originals[rec["id"]].max(0)
        b0, b1 = rebuilt.min(0), rebuilt.max(0)
        assert float(np.max(np.abs(a0 - b0))) < 0.05
        assert float(np.max(np.abs(a1 - b1))) < 0.05
