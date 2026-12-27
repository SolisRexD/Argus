from copy import deepcopy
from pathlib import Path

import numpy as np

from argus.adapters.ue5 import UE5Adapter
from argus.ir.geometry import write_obj_mesh


def _records(mesh_dir: Path):
    verts = np.array([[0, 0, 0], [2, 0, 0], [0, 2, 0]], dtype=float) * 100.0
    faces = np.array([[0, 1, 2]], dtype=np.int32)
    records = []
    for i in range(2):
        name = f"road_{i}.obj"
        write_obj = write_obj_mesh(verts, faces)
        (mesh_dir / name).write_text(write_obj, encoding="utf-8")
        records.append({
            "id": f"road_{i}", "kind": "mesh", "mesh_file": f"meshes/{name}",
            "mesh_baked_world": True, "mesh_stats": {"vertices": 3, "triangles": 1},
            "geometry": {}, "semantic_class": "road", "material": "asphalt",
            "tags": [],
        })
    name = "building.obj"
    (mesh_dir / name).write_text(write_obj_mesh(verts, faces), encoding="utf-8")
    records.append({
        "id": "building_0", "kind": "mesh", "mesh_file": f"meshes/{name}",
        "mesh_baked_world": True, "mesh_stats": {"vertices": 3, "triangles": 1},
        "geometry": {}, "semantic_class": "building", "material": "wall_0",
        "tags": [],
    })
    return records


def test_m9_process_mesh_and_infra_names_are_world_content_addressed(tmp_path):
    adapter = UE5Adapter()
    left = tmp_path / "left" / "meshes"
    right = tmp_path / "right" / "meshes"
    left.mkdir(parents=True)
    right.mkdir(parents=True)
    _, left_batches = adapter._optimize_meshes(_records(left), left, "world_left_abc123")
    _, right_batches = adapter._optimize_meshes(_records(right), right, "world_right_def456")
    left_paths = {p.name for p in left.glob("*.obj")}
    right_paths = {p.name for p in right.glob("*.obj")}
    assert left_paths.isdisjoint(right_paths)
    assert left_batches and right_batches
    assert all("world_left_abc123" in b["batch_id"] for b in left_batches)
    assert all("world_right_def456" in b["batch_id"] for b in right_batches)


def test_m9_decal_path_is_present_in_runtime_script():
    text = Path("src/argus/adapters/ue5/build_ue_scene.py").read_text("utf-8")
    assert "DecalActor" in text
    assert "argus_decal:true" in text
