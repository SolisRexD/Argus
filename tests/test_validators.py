"""Validators: all network kinds pass; negative cases trip the right gates."""
import copy

import numpy as np
import pytest

from argus.generators.road import generate
from argus.ir.io import save_world
from argus.validators import has_errors, validate_world


@pytest.mark.parametrize("kind", ["straight", "tee", "cross", "roundabout"])
def test_all_kinds_pass(kind, tmp_path):
    w, a, p = generate({"kind": kind}, 42, "w")
    save_world(w, tmp_path / "w", a, p)
    findings = validate_world(w, tmp_path / "w")
    assert not has_errors(findings), [f.message for f in findings if f.severity == "error"]
    codes = {f.code for f in findings}
    assert {"gate1.dtm", "gate2.clearance", "gate3.centerline", "gate4.topology"} <= codes


def test_gate2_obstacle_in_lane(world_pkg, tmp_path):
    w, wd = world_pkg
    w2 = w.model_copy(deep=True)
    # teleport a building onto the east approach lane
    bld = next(n for n in w2.nodes if n.semantic and n.semantic.cls == "building")
    bld.transform.t = (25.0, -1.75, bld.transform.t[2])
    findings = validate_world(w2, wd)
    assert any(f.code == "gate2.clearance" and f.severity == "error" for f in findings)


def test_gate1_terrain_penetration(world_pkg, tmp_path):
    w, wd = world_pkg
    d2 = tmp_path / "tampered"
    att = {"attachments/terrain.f32.npy": np.load(wd / "attachments/terrain.f32.npy").copy()}
    att["attachments/terrain.f32.npy"][:] = 0.5  # terrain above road top everywhere
    save_world(w, d2, att, {})
    findings = validate_world(w, d2)
    assert any(f.code == "gate1.dtm" and f.severity == "error" for f in findings)


def test_gate4_broken_successor(world_pkg):
    w, wd = world_pkg
    w2 = w.model_copy(deep=True)
    rn = w2.extensions["road_network"]
    rn["lanes"][0]["successors"] = []
    findings = validate_world(w2, wd)
    assert any(f.code == "gate4.topology" and f.severity == "error" for f in findings)


def test_gate3_elevation_fault(world_pkg):
    w, wd = world_pkg
    w2 = w.model_copy(deep=True)
    rn = w2.extensions["road_network"]
    cl = rn["lanes"][0]["centerline"]
    cl[len(cl) // 2][2] = 1.0  # 1 m step
    findings = validate_world(w2, wd)
    assert any(f.code == "gate3.centerline" and f.severity == "error" for f in findings)


def test_carve_margin(world_pkg):
    """Terrain under every paved surface is 5-10 cm below its top (generator invariant)."""
    w, wd = world_pkg
    from argus.ir.geometry import heightfield_grid, node_footprint, node_z_range
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    hf = next(n for n in w.nodes if n.geometry.kind == "heightfield")
    h, xmin, ymin, dx, dy = heightfield_grid(w, hf, wd)
    rows, cols = h.shape
    tf = from_origin(xmin, ymin + (rows - 1) * dy, dx, dy)
    checked = 0
    for n in w.nodes:
        if n.semantic is None or n.semantic.cls not in ("road", "sidewalk", "curb_border"):
            continue
        fp, zr = node_footprint(w, n), node_z_range(w, n)
        mask = rasterize([(fp, 1)], out_shape=(rows, cols), transform=tf, fill=0, dtype=np.uint8)[::-1].astype(bool)
        if mask.any():
            margin = float(np.min(zr[1] - h[mask]))
            assert margin >= 0.049, f"{n.id}: carve margin {margin}"
            checked += 1
    assert checked > 10
