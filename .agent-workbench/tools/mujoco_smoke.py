"""Real MuJoCo physics smoke + mj_ray hard probe vs HeightFieldOracle (M2 loop B).

Usage: uv run python .agent-workbench/tools/mujoco_smoke.py <world_dir> <build_dir>
Asserts: model loads, 200 steps stable, and mj_ray collision height at known
(x, y) equals oracle.height_at(x, y) (catches hfield Y-flip / scale / half-cell).
"""
import sys
from pathlib import Path

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from argus.ir.io import load_world
from argus.oracles import Oracles

world_dir, build_dir = Path(sys.argv[1]), Path(sys.argv[2])
world = load_world(world_dir)
oracles = Oracles(world, world_dir)
model = mujoco.MjModel.from_xml_path(str(build_dir / "mujoco" / "world.xml"))
data = mujoco.MjData(model)
for _ in range(200):
    mujoco.mj_step(model, data)
assert np.isfinite(data.qpos).all(), "physics diverged"
zmax = float(oracles.height.h.max()) + 5.0
probes = [(0.0, -14.0), (-8.0, 2.0), (12.0, 4.0), (-16.0, 15.0), (15.0, -14.0),
          (-4.0, -16.0), (10.0, 14.0), (-12.0, -4.0), (2.0, -16.0), (-18.0, 0.0)]
terrain_gid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "terrain")
worst = 0.0
kept = 0
for x, y in probes:
    geomid = np.zeros(1, dtype=np.int32)
    dist = mujoco.mj_ray(model, data, np.array([x, y, zmax]), np.array([0.0, 0.0, -1.0]),
                         np.ones(6, np.uint8), 1, -1, geomid)
    assert dist > 0, f"no hit at {x},{y}"
    if geomid[0] != terrain_gid:
        continue  # overlay/feature geom: legitimate physics, not a hfield probe
    hit_z = zmax - dist
    truth = oracles.height.height_at(x, y)
    worst = max(worst, abs(hit_z - truth))
    kept += 1
    print(f"probe ({x:6.1f},{y:6.1f}) mj_ray z={hit_z:.4f} oracle={truth:.4f} err={abs(hit_z-truth):.4f}")
assert kept >= 4, f"only {kept} hfield probes"
assert worst < 0.01, f"hfield mismatch {worst} m (Y-flip/scale/half-cell?)"
print(f"MUJOCO SMOKE PASS: 200 steps stable, {kept} hfield probes, max err {worst:.5f} m")