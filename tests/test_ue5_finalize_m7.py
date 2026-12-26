"""M7 offline contracts for the UE5 runtime scripts and collage finalizer."""
import json
import py_compile

import numpy as np
from PIL import Image


def test_m7_runtime_scripts_keep_pure_unreal_contract():
    from pathlib import Path

    root = Path(__file__).parents[1] / "src/argus/adapters/ue5"
    for name in ("build_ue_scene.py", "capture_ue_episode.py"):
        path = root / name
        py_compile.compile(str(path), doraise=True)
        text = path.read_text("utf8")
        assert "import unreal" in text
        imports = [line.strip() for line in text.splitlines() if line.startswith(("import ", "from "))]
        assert not any("numpy" in line or "PIL" in line for line in imports)
        assert "finish_all_asset_compilation" in text
        assert "world_id" in text and "Maps/" in text

    build = (root / "build_ue_scene.py").read_text("utf8")
    capture = (root / "capture_ue_episode.py").read_text("utf8")
    assert "infra_batches" in build and "mesh_cache" in build
    assert "M_ArgusWater" in build and "roughness" in build
    assert "max_view_distance_override" in capture
    assert "always_persist_rendering_state" in capture
    assert "SCS_SCENE_COLOR_HDR" in capture and "SCS_SCENE_DEPTH" in capture


def test_finalize_writes_m7_inspection_collage(tmp_path):
    from argus.adapters.ue5.finalize import finalize_ue5_episode, write_exr_r32

    raw = tmp_path / "raw"
    (raw / "raw").mkdir(parents=True)
    h, w = 8, 10
    Image.fromarray(np.full((h, w, 4), [120, 140, 160, 255], dtype=np.uint8)).save(raw / "raw/rgb_0000.png")
    Image.fromarray(np.full((h, w, 4), [5, 5, 5, 255], dtype=np.uint8)).save(raw / "raw/sem_0000.png")
    inst = np.zeros((h, w, 3), dtype=np.uint8)
    inst[..., 0] = 17
    Image.fromarray(inst).save(raw / "raw/inst_0000.png")
    write_exr_r32(raw / "raw/depth_0000.exr", np.full((h, w), 300.0, dtype=np.float32))
    (raw / "raw_frames.json").write_text(json.dumps({
        "episode_meta": {"depth": {"format": "exr_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan"}},
        "frames": [{"frame_idx": 0, "t": [0, 0, 2], "r_quat": [1, 0, 0, 0], "sensor_id": "cam",
                    "raw_files": {"rgb": "raw/rgb_0000.png", "semantic": "raw/sem_0000.png",
                                  "instance": "raw/inst_0000.png", "depth": "raw/depth_0000.exr"}}]
    }), encoding="utf8")
    out = finalize_ue5_episode(raw, tmp_path / "episode")
    collage = out / "inspection_collage.png"
    assert collage.is_file()
    assert Image.open(collage).size == (2048, 768)
    meta = json.loads((out / "meta.json").read_text("utf8"))
    assert meta["inspection_collage"].endswith("inspection_collage.png")
