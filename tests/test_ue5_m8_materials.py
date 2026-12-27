from pathlib import Path
import numpy as np

from argus.adapters.ue5.mesh_export import write_obj_flat_normals


def test_m8_sky_and_physical_fill_contract():
    text = Path("src/argus/adapters/ue5/build_ue_scene.py").read_text("utf-8")
    assert "SLS_CAPTURED_SCENE" in text
    assert "real_time_capture\", True" in text
    assert "Argus_SkyFill_Cool" in text
    assert "Argus_GroundBounce_Warm" in text
    assert '"cast_shadows", False' in text
    assert "0.06" in text and "0.90" in text
    assert "0.03, 0.18, 0.24" in text


def test_m8_roof_obj_uses_independent_flat_normals():
    vertices = np.array([
        [-1.0, -1.0, 0.0], [1.0, -1.0, 0.0], [1.0, 1.0, 0.0], [-1.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ]) * 100.0
    faces = np.array([[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]], dtype=np.int32)
    text = write_obj_flat_normals(vertices, faces)
    assert text.count("\nv ") == 12
    assert text.count("\nvn ") == 12
    assert text.count("\nf ") == 4
    normals = [line for line in text.splitlines() if line.startswith("vn ")]
    for i in range(0, len(normals), 3):
        assert normals[i] == normals[i + 1] == normals[i + 2]


def test_m8_runtime_scripts_remain_stdlib_unreal_only():
    for name in ("build_ue_scene.py", "capture_ue_episode.py"):
        text = Path("src/argus/adapters/ue5", name).read_text("utf-8")
        imports = [line.strip() for line in text.splitlines() if line.startswith(("import ", "from "))]
        assert not any("numpy" in line or "PIL" in line for line in imports)
        assert "finish_all_asset_compilation" in text
