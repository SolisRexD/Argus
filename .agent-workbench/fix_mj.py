from pathlib import Path
p = Path("E:/Argus/.agent-workbench/tools/mujoco_smoke.py")
t = p.read_text("utf-8")
old = """probes = [(0.0, -14.0), (-8.0, 2.0), (12.0, 4.0), (-16.0, 15.0), (15.0, -14.0)]
worst = 0.0
for x, y in probes:
    geomid = np.zeros(1, dtype=np.int32)
    dist = mujoco.mj_ray(model, data, np.array([x, y, zmax]), np.array([0.0, 0.0, -1.0]),
                         np.ones(6, np.uint8), 1, -1, geomid)
    assert dist > 0, f"no hit at {x},{y}"
    hit_z = zmax - dist
    truth = oracles.height.height_at(x, y)
    worst = max(worst, abs(hit_z - truth))
    print(f"probe ({x:6.1f},{y:6.1f}) mj_ray z={hit_z:.4f} oracle={truth:.4f} err={abs(hit_z-truth):.4f} geom={geomid[0]}")
assert worst < 0.01, f"hfield mismatch {worst} m (Y-flip/scale/half-cell?)"
print(f"MUJOCO SMOKE PASS: 200 steps stable, max probe err {worst:.5f} m")"""
new = """probes = [(0.0, -14.0), (-8.0, 2.0), (12.0, 4.0), (-16.0, 15.0), (15.0, -14.0),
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
print(f"MUJOCO SMOKE PASS: 200 steps stable, {kept} hfield probes, max err {worst:.5f} m")"""
assert old in t
p.write_text(t.replace(old, new), "utf-8")
print("patched")