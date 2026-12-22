"""Tests for composable Terrain Patch DAG (grid & track layouts), 3D task height,
obstacle clearance, and local MuJoCo mj_ray probe."""
import numpy as np
import pytest

from argus.adapters import get_adapter
from argus.generators.terrain import attach_tasks, generate
from argus.ir.io import save_world
from argus.oracles import Oracles


def test_terrain_grid_patch_dag_varies_by_seed(tmp_path):
    w1, a1, p1 = generate({"layout": "grid", "level": 3, "size": (32.0, 32.0)}, 11, "g1")
    w2, a2, p2 = generate({"layout": "grid", "level": 3, "size": (32.0, 32.0)}, 29, "g2")
    dag1 = w1.extensions["terrain_field"]["patch_dag"]
    dag2 = w2.extensions["terrain_field"]["patch_dag"]
    assert w1.extensions["terrain_field"]["layout"] == "grid"
    assert len(dag1) >= 7 and len(dag2) >= 7
    # Different seeds produce genuinely different patch centers (not fixed coordinates).
    centers1 = {d["kind"]: tuple(d["center"]) for d in dag1}
    centers2 = {d["kind"]: tuple(d["center"]) for d in dag2}
    assert centers1 != centers2


def test_terrain_track_curriculum_monotonic_and_3d_tasks(tmp_path):
    w, att, prov = generate({"layout": "track", "level": 4, "size": (40.0, 24.0)}, 17, "trk")
    wd = tmp_path / "trk"
    save_world(w, wd, att, prov)
    w = attach_tasks(w, wd, n_tasks=3, seed=17)
    save_world(w, wd, att, prov)

    tf = w.extensions["terrain_field"]
    assert tf["layout"] == "track"
    dag = tf["patch_dag"]
    # Track patches are ordered along +X with non-decreasing curriculum difficulty.
    xs = [d["center"][0] for d in dag]
    levels = [d["local_level"] for d in dag]
    assert xs == sorted(xs)
    assert levels == sorted(levels) and levels[0] <= levels[-1]

    # Discrete obstacles carry semantic class "obstacle" so ClearanceOracle sees them.
    obs_nodes = [n for n in w.nodes if n.semantic and n.semantic.cls == "obstacle"]
    assert len(obs_nodes) >= 10

    oracles = Oracles(w, wd)
    tasks = tf["tasks"]
    assert len(tasks) == 3
    for t in tasks:
        # Every task point carries true ground height z == height_at(x, y) (not hardcoded 0.0).
        for pt in [t["start"], t["goal"]] + t["path"]:
            expected_z = oracles.height.height_at(pt[0], pt[1])
            assert abs(pt[2] - expected_z) < 1e-6
        # Start and goal respect obstacle clearance >= 0.35 m.
        for pt in (t["start"], t["goal"]):
            assert oracles.clearance.distance_to(pt[0], pt[1], pt[2] + 0.5) >= 0.35 - 1e-6


@pytest.mark.parametrize("layout", ["grid", "track"])
def test_terrain_dag_mujoco_ray_probe_and_usd(tmp_path, layout):
    mujoco = pytest.importorskip("mujoco")
    w, att, prov = generate({"layout": layout, "level": 3, "size": (32.0, 28.0)}, 23, f"t_{layout}")
    wd = tmp_path / layout
    save_world(w, wd, att, prov)
    get_adapter("mujoco").compile(w, wd, tmp_path / f"b_{layout}")
    get_adapter("isaacsim").compile(w, wd, tmp_path / f"b_{layout}")

    model = mujoco.MjModel.from_xml_path(str(tmp_path / f"b_{layout}" / "mujoco" / "world.xml"))
    data = mujoco.MjData(model)
    for _ in range(100):
        mujoco.mj_step(model, data)
    assert np.isfinite(data.qpos).all()

    oracles = Oracles(w, wd)
    zmax = float(oracles.height.h.max()) + 5.0
    terrain_gid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "terrain")
    gid = np.zeros(1, np.int32)
    kept, worst = 0, 0.0
    for x in (-13.0, -7.0, 0.0, 7.0, 13.0):
        for y in (-11.0, 0.0, 11.0):
            dist = mujoco.mj_ray(model, data, np.array([x, y, zmax]), np.array([0.0, 0.0, -1.0]),
                                 np.ones(6, np.uint8), 1, -1, gid)
            if dist < 0 or gid[0] != terrain_gid:
                continue
            kept += 1
            worst = max(worst, abs((zmax - dist) - oracles.height.height_at(x, y)))
    assert kept >= 5
    assert worst < 0.01

    usda = (tmp_path / f"b_{layout}" / "isaacsim" / "world.usda").read_text("utf-8")
    assert 'def Mesh "terrain"' in usda and "PhysicsMaterialAPI" in usda
