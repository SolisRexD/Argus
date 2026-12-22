import json
import py_compile
import numpy as np
from argus.adapters.ue5 import UE5Adapter
from argus.adapters.ue5.strategy import choose_strategy
from argus.ir.core import AssetRef, Environment, Light
from argus.ir.transforms import position, rotation


def test_ue5_offline_compile_coordinates_and_templates(world_pkg, tmp_path):
    w, wd = world_pkg
    ad = UE5Adapter()
    ad.compile(w, wd, tmp_path)
    kit = tmp_path / "ue5"
    for name in ("ue_manifest.json", "build_ue_scene.py", "capture_ue_episode.py", "RUN_UE5.md", "world_spec.json"):
        assert (kit / name).is_file()
    for name in ("build_ue_scene.py", "capture_ue_episode.py"):
        py_compile.compile(str(kit / name), doraise=True)
    m = json.loads((kit / "ue_manifest.json").read_text("utf8"))
    rec = next(a for a in m["actors"] if a["id"] == "ego")
    n = w.node("ego")
    t, q = w.world_pose(n)
    assert np.allclose(rec["position_ue_cm"], position("ue5", t))
    assert np.allclose(rec["rotation_ue_wxyz"], rotation("ue5", q))
    assert rec["position_ue_cm"][0] == 100 * t[0] and rec["position_ue_cm"][1] == -100 * t[1]
    assert m["strategy"]["semantic"]["unknown"] == 250
    assert m["strategy"]["instance"]["encoding"] == "primitive_data_rgb24"
    assert m["strategy"]["depth"]["format"] == "exr_float32"

    # Procedural heightfield & prism geometries are exported to baked LH-cm OBJ meshes (zero deferred geometry).
    hf_actors = [a for a in m["actors"] if a["kind"] == "heightfield"]
    prism_actors = [a for a in m["actors"] if a["kind"] == "primitive" and a["geometry"]["shape"] == "prism"]
    assert hf_actors and prism_actors
    for a in hf_actors + prism_actors:
        assert a.get("mesh_file") and a.get("mesh_baked_world") is True
        obj_path = kit / a["mesh_file"]
        assert obj_path.is_file() and a["mesh_stats"]["triangles"] > 0
        txt = obj_path.read_text("utf8")
        assert "\nvn " in txt and "\nf " in txt

    build_src = (kit / "build_ue_scene.py").read_text("utf8")
    capture_src = (kit / "capture_ue_episode.py").read_text("utf8")
    assert "unreal.get_editor_subsystem(unreal.EditorActorSubsystem)" in build_src
    assert "unreal.get_editor_subsystem(unreal.EditorActorSubsystem)" in capture_src
    assert 'comp.set_editor_property("argus_' not in build_src
    assert "mesh_actor.tags = tags" in build_src
    assert "unreal.MaterialDomain.MD_POST_PROCESS" in build_src
    assert "CustomMaterialOutputType" in build_src
    assert "connect_material_property" in build_src
    assert "flip_green_channel" in build_src
    assert "build_semantic_pp_material" in build_src
    assert "build_instance_material" in build_src
    assert "build_depth_pp_material" in build_src
    assert "import_obj_mesh" in build_src
    assert "import_gltf_meshes" in build_src
    assert "Rotator(roll=0.0, pitch=-el, yaw=az)" in build_src
    assert "deferred procedural geometry" not in build_src
    assert "pp=sem_pp" in capture_src and "SCS_SCENE_DEPTH" in capture_src
    assert "SCS_SCENE_COLOR_HDR" in capture_src
    assert "export_render_target" in capture_src and "_capture_twice" in capture_src
    assert 'os.replace(tmp, ep / "raw_frames.json")' in capture_src


def test_ue5_prism_and_heightfield_obj_normals_and_coords(world_pkg, tmp_path):
    w, wd = world_pkg
    UE5Adapter().compile(w, wd, tmp_path)
    kit = tmp_path / "ue5"
    m = json.loads((kit / "ue_manifest.json").read_text("utf8"))
    hf = next(a for a in m["actors"] if a["kind"] == "heightfield")
    lines = (kit / hf["mesh_file"]).read_text("utf8").splitlines()
    vns = [tuple(map(float, l.split()[1:])) for l in lines if l.startswith("vn ")]
    vs = [tuple(map(float, l.split()[1:])) for l in lines if l.startswith("v ")]
    assert len(vs) == hf["mesh_stats"]["vertices"]
    # Every heightfield vertex normal must point upward (+Z > 0) after Y-mirror.
    assert all(nz > 0.0 for _, _, nz in vns)
    # Coordinates are in centimetres (extent >> 1000 cm for a ~100 m road world).
    xs = [x for x, _, _ in vs]
    assert max(xs) - min(xs) > 5000.0


def test_ue5_environment_lights_and_materials_manifest(world_pkg, tmp_path):
    w, wd = world_pkg
    w2 = w.model_copy(deep=True)
    w2.environment = Environment(
        sky=(0.5, 0.7, 0.9),
        sun_azimuth_deg=120.0,
        sun_elevation_deg=45.0,
        lights=[Light(id="key_sun", kind="directional", t=(1.0, 2.0, 10.0), energy=6.0)],
    )
    UE5Adapter().compile(w2, wd, tmp_path)
    m = json.loads((tmp_path / "ue5" / "ue_manifest.json").read_text("utf8"))
    assert len(m["materials"]) == len(w2.materials)
    assert m["environment"]["sky"]["sun_azimuth_deg"] == 120.0
    assert len(m["environment"]["lights"]) == 1
    li = m["environment"]["lights"][0]
    assert np.allclose(li["position_ue_cm"], position("ue5", [1.0, 2.0, 10.0]))


def test_ue5_capture_plan_uses_locked_transforms(world_pkg, tmp_path):
    w, wd = world_pkg
    plan = {"poses": [{"sensor_id": "cam_front", "t": [1, 2, 3], "r_quat": [0.9238795, 0, 0, 0.3826834], "meta": {}}]}
    UE5Adapter().compile_capture(w, wd, tmp_path, plan)
    p = json.loads((tmp_path / "ue5" / "capture_plan.json").read_text("utf8"))
    pose = p["poses"][0]
    assert np.allclose(pose["t"], position("ue5", [1, 2, 3]))
    assert np.allclose(pose["r_quat"], rotation("ue5", [0.9238795, 0, 0, 0.3826834]), atol=1e-6)
    assert pose["t_ir"] == [1, 2, 3]
    assert p["episode_meta"]["depth"]["semantics"] == "z_buffer_meters"
    assert "publish_photographic_ortho" in p["episode_meta"]["orthophoto_interface"]


def test_normal_green_channel_strategy(world_pkg):
    w, _ = world_pkg
    records = {
        "gl": {"mesh_rel_path": "a.gltf", "files": [{"path": "a_nor_gl_1k.jpg"}], "license_tier": "cc0"},
        "dx": {"files": [{"path": "a_normal_dx_1k.jpg"}], "license_tier": "cc0"},
    }
    w = w.model_copy(deep=True)
    w.assets = [AssetRef(asset_id="gl", mesh_rel_path="a.gltf"), AssetRef(asset_id="dx")]
    s = choose_strategy(w, {"asset_records": records})
    flips = {a["asset_id"]: a["normal_green_flip"] for a in s["assets"]}
    assert flips == {"gl": True, "dx": False}


def _write_zip_exr_rgba32f(path, channels_dict: dict[str, np.ndarray]):
    """Write a UE5-compatible ZIP (compression=3, 16-line blocks) OpenEXR float32 file."""
    import struct, zlib
    names = sorted(channels_dict.keys())
    h, w = next(iter(channels_dict.values())).shape

    def attr(name: str, typ: str, data: bytes) -> bytes:
        return name.encode() + b"\0" + typ.encode() + b"\0" + struct.pack("<I", len(data)) + data

    chlist = b"".join(n.encode() + b"\0" + struct.pack("<iB3xii", 2, 0, 1, 1) for n in names) + b"\0"
    header = struct.pack("<II", 20000630, 2)
    header += attr("channels", "chlist", chlist)
    header += attr("compression", "compression", bytes([3]))  # ZIP (16 scanlines)
    header += attr("dataWindow", "box2i", struct.pack("<4i", 0, 0, w - 1, h - 1))
    header += attr("lineOrder", "lineOrder", b"\0") + b"\0"

    nblocks = (h + 15) // 16
    table_pos = len(header) + nblocks * 8
    offsets, chunks, pos = [], [], table_pos
    for by in range(0, h, 16):
        y1 = min(h, by + 16)
        raw_parts = []
        for y in range(by, y1):
            for n in names:
                raw_parts.append(channels_dict[n][y].astype("<f4").tobytes())
        raw = np.frombuffer(b"".join(raw_parts), dtype=np.uint8)
        # Forward EXR ZIP de-interleave -> predictor encoding
        half = (len(raw) + 1) // 2
        inter = np.empty_like(raw)
        inter[:half] = raw[0::2]
        inter[half:] = raw[1::2]
        pred = inter.astype(np.int32)
        pred[1:] = (pred[1:] - pred[:-1] + 128) & 0xFF
        comp = zlib.compress(pred.astype(np.uint8).tobytes())
        offsets.append(pos)
        chunks.append(struct.pack("<iI", by, len(comp)) + comp)
        pos += 8 + len(comp)
    path.write_bytes(header + struct.pack(f"<{nblocks}Q", *offsets) + b"".join(chunks))


def test_ue5_finalize_episode_and_zip_exr_decoding(tmp_path):
    from PIL import Image
    from argus.adapters.ue5.finalize import finalize_ue5_episode
    from argus.datasets.exr import read_exr_float32

    raw_ep = tmp_path / "raw_ep"
    (raw_ep / "raw").mkdir(parents=True)
    h, w = 20, 16  # > 16 rows exercises multi-block ZIP EXR decoding

    rgb = np.full((h, w, 4), [120, 140, 160, 255], dtype=np.uint8)
    Image.fromarray(rgb).save(raw_ep / "raw" / "rgb_0000.png")

    sem = np.full((h, w, 4), [5, 5, 5, 255], dtype=np.uint8)
    sem[0, :] = [0, 0, 0, 255]
    Image.fromarray(sem).save(raw_ep / "raw" / "sem_0000.png")

    # Test exact round-trip of IDs including those that previously suffered GBuffer sRGB ±1 collisions.
    test_ids = [0, 1, 369, 375, 378, 381, 389, 391, 65534]
    id_grid = np.zeros((h, w), dtype=np.uint32)
    for k, iid in enumerate(test_ids):
        id_grid[1 + k, :] = iid
    r_ch = ((id_grid & 255).astype(np.float32)) / 255.0
    g_ch = (((id_grid >> 8) & 255).astype(np.float32)) / 255.0
    b_ch = (((id_grid >> 16) & 255).astype(np.float32)) / 255.0
    _write_zip_exr_rgba32f(raw_ep / "raw" / "inst_0000.exr", {"R": r_ch, "G": g_ch, "B": b_ch, "A": np.ones((h, w), np.float32)})

    d_cm = np.full((h, w), 4800.0, dtype=np.float32)
    d_cm[0, :] = 500000.0  # sky -> NaN
    d_cm[1, :] = 250.0     # 2.5 m
    _write_zip_exr_rgba32f(raw_ep / "raw" / "depth_0000.exr", {"R": d_cm})

    manifest = {
        "episode_meta": {
            "schema_version": "argus_episode/1.0",
            "world_hash": "deadbeef",
            "world_id": "test_world",
            "seed": 1,
            "sensors": {},
            "depth": {"format": "exr_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan"},
            "streams": ["rgb", "semantic", "instance", "depth"],
        },
        "frames": [{
            "frame_idx": 0,
            "t": [0.0, 0.0, 2.0],
            "r_quat": [1.0, 0.0, 0.0, 0.0],
            "sensor_id": "cam",
            "meta": {},
            "raw_files": {
                "rgb": "raw/rgb_0000.png",
                "semantic": "raw/sem_0000.png",
                "instance": "raw/inst_0000.exr",
                "depth": "raw/depth_0000.exr",
            },
        }],
    }
    (raw_ep / "raw_frames.json").write_text(json.dumps(manifest), encoding="utf-8")

    out = finalize_ue5_episode(raw_ep, tmp_path / "final_ep")
    assert (out / "meta.json").is_file() and (out / "frames.jsonl").is_file()
    out_rgb = np.array(Image.open(out / "rgb" / "frame_0000.png"))
    assert out_rgb.shape == (h, w, 3) and out_rgb.dtype == np.uint8
    out_sem = np.array(Image.open(out / "semantic" / "frame_0000.png"))
    assert out_sem.shape == (h, w) and out_sem[0, 0] == 0 and out_sem[2, 0] == 5
    out_inst = np.array(Image.open(out / "instance" / "frame_0000.png"))
    assert out_inst.shape == (h, w) and out_inst.dtype == np.int32 or out_inst.dtype == np.uint16
    for k, iid in enumerate(test_ids):
        assert int(out_inst[1 + k, 0]) == iid
    out_d = read_exr_float32(out / "depth" / "frame_0000.exr")
    assert np.all(np.isnan(out_d[0, :]))
    assert np.allclose(out_d[1, :], 2.5, atol=1e-4)
    assert np.allclose(out_d[2:, :], 48.0, atol=1e-4)
