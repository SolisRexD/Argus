"""M2 loop B tests: terrain generator, MuJoCo MJCF + real mj_ray probe, Isaac usda."""
import numpy as np
import pytest

from argus.adapters import get_adapter
from argus.generators.terrain import attach_tasks, generate
from argus.ir.io import save_world
from argus.oracles import Oracles


@pytest.fixture(scope="module")
def terrain_pkg(tmp_path_factory):
    d = tmp_path_factory.mktemp("terrain")
    w, a, p = generate({"level": 2, "size": (24.0, 24.0)}, 7, "t2")
    save_world(w, d / "world", a, p)
    w = attach_tasks(w, d / "world", 3, 7)
    save_world(w, d / "world", a, p)
    return w, d / "world", d


def test_terrain_features_and_tasks(terrain_pkg):
    w, wd, d = terrain_pkg
    tf = w.extensions["terrain_field"]
    kinds = {f["kind"] for f in tf["features"]}
    assert {"slope", "stairs", "stepping_stones", "gap", "rubble", "undulation"} <= kinds
    assert len(tf["friction_zones"]) == 2
    assert len(tf["tasks"]) == 3
    for t in tf["tasks"]:
        assert t["path_len_m"] > 0 and len(t["path"]) >= 2


def test_mujoco_compile_and_ray_probe(terrain_pkg):
    mujoco = pytest.importorskip("mujoco")
    w, wd, d = terrain_pkg
    get_adapter("mujoco").compile(w, wd, d / "build")
    model = mujoco.MjModel.from_xml_path(str(d / "build" / "mujoco" / "world.xml"))
    data = mujoco.MjData(model)
    for _ in range(100):
        mujoco.mj_step(model, data)
    assert np.isfinite(data.qpos).all()
    oracles = Oracles(w, wd)
    zmax = float(oracles.height.h.max()) + 5
    gid = np.zeros(1, np.int32)
    terrain_gid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "terrain")
    kept, worst = 0, 0.0
    for x, y in [(0, -10), (-6, 1), (9, 3), (-10, -3), (3, -10), (-3, 8)]:
        dist = mujoco.mj_ray(model, data, np.array([x, y, zmax]), np.array([0, 0, -1.0]),
                             np.ones(6, np.uint8), 1, -1, gid)
        if dist < 0 or gid[0] != terrain_gid:
            continue
        kept += 1
        worst = max(worst, abs((zmax - dist) - oracles.height.height_at(x, y)))
    assert kept >= 3
    assert worst < 0.01, f"hfield orientation/scale mismatch {worst}"


def test_isaac_usda_structure(terrain_pkg):
    w, wd, d = terrain_pkg
    get_adapter("isaacsim").compile(w, wd, d / "build")
    usda = (d / "build" / "isaacsim" / "world.usda").read_text("utf-8")
    assert 'upAxis = "Z"' in usda and "metersPerUnit = 1" in usda
    assert 'def Mesh "terrain"' in usda
    assert usda.count("semantics:semanticData") >= 10
    assert usda.count("SemanticsLabelsAPI:argus") >= 10
    assert "PhysicsMaterialAPI" in usda and "physics:staticFriction" in usda
    assert "faceVertexCounts" in usda and "faceVertexIndices" in usda


def test_capture_kit_compiles(world_pkg, tmp_path):
    import py_compile
    from argus.adapters.blender import BlenderAdapter
    from argus.observers import ObserverSampler, StreetViewSpec
    from argus.pcg.seeds import SeedTree
    w, wd = world_pkg
    s = ObserverSampler(w, Oracles(w, wd))
    r = s.sample(StreetViewSpec(), SeedTree(42).stream("observer").derive("street"), 2)
    plan = {"spec": StreetViewSpec().model_dump(), "poses": [p.model_dump() for p in r.poses], "stats": r.stats}
    out = BlenderAdapter().compile_capture(w, wd, tmp_path, plan)
    kit = tmp_path / "blender_capture"
    for f in ("capture.py", "build_blender.py", "plan.json", "world_spec.json"):
        assert (kit / f).is_file()
    py_compile.compile(str(kit / "capture.py"), doraise=True)
    meta_plan = __import__("json").loads((kit / "plan.json").read_text("utf-8"))
    assert meta_plan["episode_meta"]["depth"]["semantics"] == "z_buffer_meters"


def test_episode_qa_visibility_crosscheck_tamper(world_pkg, tmp_path):
    """Oracle claim vs rendered mask: presence required; removing pixels must FAIL."""
    import json
    import numpy as np
    from PIL import Image
    from argus.qa.episode import qa_episode
    w, wd = world_pkg
    ep = tmp_path / "ep"
    (ep / "rgb").mkdir(parents=True)
    (ep / "depth").mkdir()
    (ep / "semantic").mkdir()
    (ep / "instance").mkdir()
    onto = w.ontology.by_id()
    H, W = 90, 160
    sem = np.zeros((H, W), np.uint8)
    sem[:, :100] = onto["building"].stencil   # 12.5% building pixels
    inst = np.zeros((H, W), np.uint8)
    inst[:, :100] = 1
    depth = np.full((H, W), 10.0, np.float32)
    depth[:, 100:] = np.nan  # sky exactly where semantic background
    Image.fromarray(sem).save(ep / "semantic" / "f0.png")
    Image.fromarray(inst).save(ep / "instance" / "f0.png")
    np.save(ep / "depth" / "f0.npy", depth)
    Image.fromarray(np.zeros((H, W, 3), np.uint8)).save(ep / "rgb" / "f0.png")
    frame = {"frame_idx": 0, "t": (20.0, -1.75, 2.0), "r_quat": (1, 0, 0, 0), "sensor_id": "cam_front",
             "meta": {"visibility": {"building": 0.05}},
             "files": {"rgb": "rgb/f0.png", "depth": "depth/f0.npy",
                       "semantic": "semantic/f0.png", "instance": "instance/f0.png"}}
    (ep / "frames.jsonl").write_text(json.dumps(frame) + "\n", "utf-8")
    meta = {"schema_version": "argus_episode/1.0", "frame_count": 1,
            "depth": {"format": "npy_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan"}}
    (ep / "meta.json").write_text(json.dumps(meta), "utf-8")
    rep = qa_episode(wd, ep)
    assert rep["passed"], rep["findings"]
    sem2 = np.zeros((H, W), np.uint8)  # tamper: claimed class absent from render
    Image.fromarray(sem2).save(ep / "semantic" / "f0.png")
    rep2 = qa_episode(wd, ep)
    assert not rep2["passed"]
    assert any(f["code"] == "episode.visibility_crosscheck" and f["severity"] == "error" for f in rep2["findings"])


def test_episode_depth_alignment_flip_must_fail(world_pkg, tmp_path):
    """M2.1 P0 #1: vertically flipped depth must FAIL the pixel-alignment hard check."""
    import json
    import numpy as np
    from PIL import Image
    from argus.qa.episode import qa_episode
    w, wd = world_pkg
    ep = tmp_path / "ep"
    for sub in ("rgb", "depth", "semantic", "instance"):
        (ep / sub).mkdir(parents=True)
    onto = w.ontology.by_id()
    H, W = 90, 160
    sem = np.zeros((H, W), np.uint8)
    sem[30:, :100] = onto["building"].stencil   # sky = top rows + right cols (flip-detectable)
    bid = next(n.semantic.instance_id for n in w.nodes
               if n.semantic is not None and n.semantic.cls == "building")
    inst = np.zeros((H, W), np.uint16)
    inst[30:, :100] = bid
    depth = np.full((H, W), 10.0, np.float32)
    depth[:30, :] = np.nan
    depth[30:, 100:] = np.nan  # sky exactly where semantic background
    Image.fromarray(sem).save(ep / "semantic" / "f0.png")
    Image.fromarray(inst).save(ep / "instance" / "f0.png")
    np.save(ep / "depth" / "f0.npy", depth)
    Image.fromarray(np.zeros((H, W, 3), np.uint8)).save(ep / "rgb" / "f0.png")
    frame = {"frame_idx": 0, "t": (20.0, -1.75, 2.0), "r_quat": (1, 0, 0, 0), "sensor_id": "cam_front",
             "meta": {"visibility": {"building": 0.05}},
             "files": {"rgb": "rgb/f0.png", "depth": "depth/f0.npy",
                       "semantic": "semantic/f0.png", "instance": "instance/f0.png"}}
    (ep / "frames.jsonl").write_text(json.dumps(frame) + "\n", "utf-8")
    (ep / "meta.json").write_text(json.dumps({
        "schema_version": "argus_episode/1.0", "frame_count": 1,
        "depth": {"format": "npy_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan"}}), "utf-8")
    assert Image.open(ep / "instance" / "f0.png").mode in ("I;16", "I")  # lossless 16-bit path
    rep = qa_episode(wd, ep)
    assert rep["passed"], rep["findings"]
    np.save(ep / "depth" / "f0.npy", depth[::-1].copy())  # vertical flip tamper
    rep2 = qa_episode(wd, ep)
    assert not rep2["passed"]
    assert any(f["code"] == "episode.depth_alignment" and f["severity"] == "error" for f in rep2["findings"])
